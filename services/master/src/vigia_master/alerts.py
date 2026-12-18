"""Alertas de la unidad: se abren con los eventos de los nodos y terminan cerradas con su
resultado.

Ciclo de vida: abierta → tomada → cerrada. La primera persona que presiona «Voy» con su
PIN queda como responsable; cerrar exige un resultado. Cerrar una alerta que nadie tomó
también vale (por ejemplo, una falsa alarma evidente en la pantalla): queda registrada
como tomada y cerrada por la misma persona.

Fatiga de alarmas sin perder una segunda caída: un evento nuevo de la misma cámara y del
mismo tipo se suma a la alerta anterior solo si es el mismo episodio:
- si nadie la ha tomado todavía (ya está sonando), o
- si está tomada y el evento anterior llegó hace menos de `same_incident_gap_s`: la
  persona sigue en el suelo y el detector la vuelve a ver cada tanto.
Pasado ese silencio, un evento nuevo es otra caída (por ejemplo, la persona se levantó y
volvió a caer) y abre una alerta nueva, con sonido, aunque la anterior no se haya cerrado.

Idempotencia: MQTT con QoS 1 puede entregar un mismo evento dos veces; el identificador
del evento evita duplicarlo.
"""

import json
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from vigia_common import DetectionEvent, EventType, utcnow
from vigia_master.audit import AuditLog
from vigia_master.db import from_db, to_db, transaction
from vigia_master.staff import StaffMember


class AlertStatus(StrEnum):
    OPEN = "abierta"
    TAKEN = "tomada"
    CLOSED = "cerrada"


PRIORITY = {EventType.FALL: 1, EventType.IMMINENT_RISK: 2}
"""1 es la más urgente. Las señales de riesgo menores no abren alertas."""

OUTCOMES: dict[EventType, dict[str, str]] = {
    EventType.FALL: {
        "caida_con_lesion": "Caída con lesión",
        "caida_sin_lesion": "Caída sin lesión",
        "falsa_alarma": "Falsa alarma",
    },
    EventType.IMMINENT_RISK: {
        "intervenido": "Intervenido",
        "sin_riesgo": "Sin riesgo",
        "falsa_alarma": "Falsa alarma",
    },
}


class IngestResult(StrEnum):
    NEW_ALERT = "nueva"
    REPEAT = "repetida"
    DUPLICATE = "duplicado"
    STORED_ONLY = "solo_registro"


@dataclass(frozen=True, slots=True)
class Alert:
    id: str
    type: EventType
    priority: int
    status: AlertStatus
    room_id: str
    bed_id: str | None
    camera_id: str
    node_id: str
    event_count: int
    confidence: float
    occurred_at: datetime
    opened_at: datetime
    last_event_at: datetime
    taken_at: datetime | None
    taken_by: str | None
    taken_by_name: str | None
    closed_at: datetime | None
    closed_by: str | None
    closed_by_name: str | None
    outcome: str | None


class AlertConflict(Exception):
    """La acción no corresponde al estado actual (p. ej., otra persona ya la tomó)."""


_SELECT = """
    SELECT a.*, t.display_name AS taken_by_name, c.display_name AS closed_by_name
    FROM alerts a
    LEFT JOIN staff t ON t.id = a.taken_by
    LEFT JOIN staff c ON c.id = a.closed_by
"""


def _alert(row: sqlite3.Row) -> Alert:
    return Alert(
        id=row["id"],
        type=EventType(row["type"]),
        priority=row["priority"],
        status=AlertStatus(row["status"]),
        room_id=row["room_id"],
        bed_id=row["bed_id"],
        camera_id=row["camera_id"],
        node_id=row["node_id"],
        event_count=row["event_count"],
        confidence=row["confidence"],
        occurred_at=from_db(row["occurred_at"]),  # type: ignore[arg-type]
        opened_at=from_db(row["opened_at"]),  # type: ignore[arg-type]
        last_event_at=from_db(row["last_event_at"]),  # type: ignore[arg-type]
        taken_at=from_db(row["taken_at"]),
        taken_by=row["taken_by"],
        taken_by_name=row["taken_by_name"],
        closed_at=from_db(row["closed_at"]),
        closed_by=row["closed_by"],
        closed_by_name=row["closed_by_name"],
        outcome=row["outcome"],
    )


class AlertService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        audit: AuditLog,
        clock: Callable[[], datetime] = utcnow,
        same_incident_gap_s: float = 120.0,
    ) -> None:
        self._conn = conn
        self._audit = audit
        self._clock = clock
        self._same_incident_gap = timedelta(seconds=same_incident_gap_s)

    def ingest(self, event: DetectionEvent) -> tuple[IngestResult, Alert | None]:
        received = self._clock()
        now = to_db(received)
        with transaction(self._conn):
            inserted = self._conn.execute(
                "INSERT OR IGNORE INTO events (id, type, node_id, camera_id, room_id, bed_id, "
                "occurred_at, received_at, confidence, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(event.event_id), event.type.value, event.node_id, event.camera_id,
                 event.room_id, event.bed_id, to_db(event.occurred_at), now, event.confidence,
                 event.model_dump_json()),
            ).rowcount
            if not inserted:
                return IngestResult.DUPLICATE, None
            if event.type not in PRIORITY:
                return IngestResult.STORED_ONLY, None

            existing = self._conn.execute(
                "SELECT id, status, last_event_at FROM alerts WHERE camera_id = ? AND type = ? "
                "AND status != 'cerrada' ORDER BY opened_at DESC LIMIT 1",
                (event.camera_id, event.type.value),
            ).fetchone()
            same_incident = existing is not None and (
                existing["status"] == AlertStatus.OPEN.value
                or received - from_db(existing["last_event_at"]) <= self._same_incident_gap  # type: ignore[operator]
            )
            if same_incident:
                alert_id = existing["id"]
                self._conn.execute(
                    "UPDATE alerts SET event_count = event_count + 1, last_event_at = ?, "
                    "confidence = MAX(confidence, ?) WHERE id = ?",
                    (now, event.confidence, alert_id),
                )
                result = IngestResult.REPEAT
            else:
                alert_id = str(uuid.uuid4())
                self._conn.execute(
                    "INSERT INTO alerts (id, type, priority, status, room_id, bed_id, camera_id, "
                    "node_id, confidence, occurred_at, opened_at, last_event_at) "
                    "VALUES (?, ?, ?, 'abierta', ?, ?, ?, ?, ?, ?, ?, ?)",
                    (alert_id, event.type.value, PRIORITY[event.type], event.room_id,
                     event.bed_id, event.camera_id, event.node_id, event.confidence,
                     to_db(event.occurred_at), now, now),
                )
                self._audit.append(
                    f"nodo:{event.node_id}", "alerta.abierta", alert_id,
                    {"tipo": event.type.value, "sala": event.room_id, "cama": event.bed_id,
                     "camara": event.camera_id, "evento": str(event.event_id)},
                )
                result = IngestResult.NEW_ALERT
            self._conn.execute(
                "UPDATE events SET alert_id = ? WHERE id = ?", (alert_id, str(event.event_id))
            )
        return result, self.get(alert_id)

    def take(self, alert_id: str, member: StaffMember, station_id: str | None,
             origin: str = "estacion") -> Alert:
        now = self._clock()
        with transaction(self._conn):
            alert = self.get(alert_id)
            if alert.status is AlertStatus.TAKEN:
                raise AlertConflict(f"Ya la tomó {alert.taken_by_name}")
            if alert.status is AlertStatus.CLOSED:
                raise AlertConflict("La alerta ya está cerrada")
            self._mark_taken(alert, member, station_id, now, origin)
        return self.get(alert_id)

    def close(
        self, alert_id: str, member: StaffMember, station_id: str | None, outcome: str,
        origin: str = "estacion",
    ) -> Alert:
        now = self._clock()
        with transaction(self._conn):
            alert = self.get(alert_id)
            if alert.status is AlertStatus.CLOSED:
                raise AlertConflict("La alerta ya está cerrada")
            if outcome not in OUTCOMES[alert.type]:
                raise ValueError(f"Resultado no válido para esta alerta: {outcome}")
            if alert.status is AlertStatus.OPEN:
                self._mark_taken(alert, member, station_id, now, origin)
            self._conn.execute(
                "UPDATE alerts SET status = 'cerrada', closed_at = ?, closed_by = ?, outcome = ? "
                "WHERE id = ?",
                (to_db(now), member.id, outcome, alert_id),
            )
            self._action(alert_id, "cerrar", member, station_id, now, {"resultado": outcome})
            self._audit.append(
                f"persona:{member.id}", "alerta.cerrada", alert_id,
                {"resultado": outcome, "estacion": station_id, "origen": origin,
                 "segundos_desde_apertura": round((now - alert.opened_at).total_seconds(), 1)},
            )
        return self.get(alert_id)

    def _mark_taken(self, alert: Alert, member: StaffMember, station_id: str | None,
                    now: datetime, origin: str = "estacion") -> None:
        updated = self._conn.execute(
            "UPDATE alerts SET status = 'tomada', taken_at = ?, taken_by = ? "
            "WHERE id = ? AND status = 'abierta'",
            (to_db(now), member.id, alert.id),
        ).rowcount
        if updated != 1:
            raise AlertConflict("Otra persona la tomó recién")
        self._action(alert.id, "tomar", member, station_id, now, None)
        self._audit.append(
            f"persona:{member.id}", "alerta.tomada", alert.id,
            {"estacion": station_id, "origen": origin,
             "segundos_hasta_tomar": round((now - alert.opened_at).total_seconds(), 1)},
        )

    def _action(self, alert_id: str, action: str, member: StaffMember, station_id: str | None,
                now: datetime, detail: dict | None) -> None:
        self._conn.execute(
            "INSERT INTO alert_actions (alert_id, action, staff_id, station_id, at, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (alert_id, action, member.id, station_id, to_db(now),
             json.dumps(detail, ensure_ascii=False) if detail else None),
        )

    # --- Consultas --------------------------------------------------------------------

    def get(self, alert_id: str) -> Alert:
        row = self._conn.execute(_SELECT + " WHERE a.id = ?", (alert_id,)).fetchone()
        if row is None:
            raise KeyError(f"No existe la alerta {alert_id}")
        return _alert(row)

    def active(self) -> list[Alert]:
        rows = self._conn.execute(
            _SELECT + " WHERE a.status != 'cerrada' ORDER BY a.priority, a.opened_at"
        ).fetchall()
        return [_alert(row) for row in rows]

    def closed_since(self, since: datetime, limit: int = 20) -> list[Alert]:
        rows = self._conn.execute(
            _SELECT + " WHERE a.status = 'cerrada' AND a.closed_at >= ? "
            "ORDER BY a.closed_at DESC LIMIT ?",
            (to_db(since), limit),
        ).fetchall()
        return [_alert(row) for row in rows]

    def has_open(self, alert_type: EventType) -> bool:
        """Si hay alertas de ese tipo que nadie ha tomado (la baliza depende de esto)."""
        row = self._conn.execute(
            "SELECT 1 FROM alerts WHERE type = ? AND status = 'abierta' LIMIT 1",
            (alert_type.value,),
        ).fetchone()
        return row is not None
