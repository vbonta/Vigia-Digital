"""El nodo maestro en marcha: une base de datos, servicios, mensajes de los nodos, baliza y
panel.

Todo el acceso a la base ocurre en el hilo del bucle asyncio, uno a la vez, así que no
hay carreras entre el panel y los mensajes de los nodos. Lo lento se hace en otros hilos
sin tocar la base: el hash de un PIN y la llamada al relé de la baliza.
"""

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from vigia_common import DetectionEvent, EventType, Heartbeat, utcnow
from vigia_master.alerts import (
    OUTCOMES,
    Alert,
    AlertConflict,
    AlertService,
    AlertStatus,
    IngestResult,
)
from vigia_master.audit import AuditLog
from vigia_master.beacon import BeaconController, Relay
from vigia_master.config import MasterConfig
from vigia_master.coverage import CoverageTracker, RoomState
from vigia_master.db import to_db
from vigia_master.hub import Hub
from vigia_master.ingest import MessageRouter
from vigia_master.security import PinHasher
from vigia_master.staff import StaffDirectory, StaffMember
from vigia_master.stations import Station, StationRegistry

if TYPE_CHECKING:
    from vigia_master.central_link import CentralLink

log = logging.getLogger(__name__)

KEEPALIVE_S = 15.0
"""Cada cuánto se reenvía el estado aunque no cambie: la pantalla sabe así que sigue
conectada, y corrige su reloj."""

TYPE_LABELS = {EventType.FALL: "Caída", EventType.IMMINENT_RISK: "Riesgo inminente"}
STATUS_LABELS = {
    AlertStatus.OPEN: "Sin tomar", AlertStatus.TAKEN: "Tomada", AlertStatus.CLOSED: "Cerrada",
}
ROOM_LABELS = {
    RoomState.WATCHED: "Vigilada",
    RoomState.DEGRADED: "Vigilancia parcial",
    RoomState.NO_COVERAGE: "Sin cobertura",
    RoomState.NO_CAMERA: "Sin cámara",
}


class Master:
    def __init__(
        self,
        config: MasterConfig,
        conn: sqlite3.Connection,
        hasher: PinHasher,
        relay: Relay | None = None,
        clock: Callable[[], datetime] = utcnow,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        security = config.security
        self.config = config
        self.conn = conn
        self.audit = AuditLog(conn, clock)
        self.staff = StaffDirectory(
            conn, hasher, self.audit, clock, security.pin_max_attempts, security.pin_lockout_s
        )
        self.stations = StationRegistry(conn, self.audit, clock, security.enrollment_ttl_s)
        self.alerts = AlertService(conn, self.audit, clock,
                                   same_incident_gap_s=config.alerts.same_incident_gap_s)
        self.coverage = CoverageTracker(conn, config.rooms, clock)
        self.router = MessageRouter(config)
        self.beacon = BeaconController(relay, config.beacon.resend_s, monotonic)
        self.hub = Hub()
        self.mqtt_connected: Callable[[], bool] = lambda: False
        self.central_link: CentralLink | None = None
        self._clock = clock
        self._monotonic = monotonic
        self._last_signature: tuple | None = None
        self._last_broadcast = float("-inf")

    def now(self) -> datetime:
        return self._clock()

    # --- Mensajes de los nodos --------------------------------------------------------

    async def handle_message(self, topic: str, payload: bytes) -> None:
        message = self.router.parse(topic, payload)
        if isinstance(message, DetectionEvent):
            result, alert = self.alerts.ingest(message)
            if result is IngestResult.NEW_ALERT and alert is not None:
                log.warning("ALERTA %s en %s (%s)", alert.type.value.upper(),
                            self.config.room_name(alert.room_id), alert.id)
            if result in (IngestResult.NEW_ALERT, IngestResult.REPEAT):
                await self.publish_state()
        elif isinstance(message, Heartbeat):
            self.coverage.record_heartbeat(message)
            await self.tick()

    # --- Acciones desde la estación ---------------------------------------------------

    async def verify_pin(self, staff_id: str, pin: str, station: Station) -> StaffMember:
        stored = self.staff.begin_verification(staff_id)
        ok = await asyncio.to_thread(self.staff.hasher.verify, pin, stored)
        return self.staff.finish_verification(staff_id, ok, actor=f"estacion:{station.id}")

    async def take(self, alert_id: str, staff_id: str, pin: str, station: Station) -> Alert:
        self.alerts.get(alert_id)  # 404 antes de pedir el PIN si la alerta no existe
        member = await self.verify_pin(staff_id, pin, station)
        alert = self.alerts.take(alert_id, member, station.id)
        await self.publish_state()
        return alert

    async def close(self, alert_id: str, staff_id: str, pin: str, outcome: str,
                    station: Station) -> Alert:
        current = self.alerts.get(alert_id)
        if outcome not in OUTCOMES[current.type]:
            raise ValueError("Resultado no válido para esta alerta")
        member = await self.verify_pin(staff_id, pin, station)
        alert = self.alerts.close(alert_id, member, station.id, outcome)
        await self.publish_state()
        return alert

    # --- Acciones desde la app (vía el servidor central) -------------------------------

    async def apply_remote(self, command: dict[str, Any]) -> dict[str, Any]:
        """Aplica una orden que llegó del servidor central. La persona se identifica por su
        cuenta de Keycloak (ya verificada por el servidor central), no por PIN."""
        action = command.get("accion")
        alert_id = str(command.get("alerta", ""))
        username = str(command.get("usuario", ""))
        try:
            member = self.staff.by_username(username)
            if action == "tomar":
                self.alerts.take(alert_id, member, None, origin="app")
            elif action == "cerrar":
                current = self.alerts.get(alert_id)
                outcome = str(command.get("resultado", ""))
                if outcome not in OUTCOMES[current.type]:
                    return {"ok": False, "error": "Resultado no válido para esta alerta"}
                self.alerts.close(alert_id, member, None, outcome, origin="app")
            else:
                return {"ok": False, "error": "Acción desconocida"}
        except KeyError as exc:
            return {"ok": False, "error": str(exc.args[0]) if exc.args else "No existe"}
        except (AlertConflict, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        log.info("Alerta %s: %s desde la app por %s", alert_id, action, member.display_name)
        await self.publish_state()
        return {"ok": True}

    def central_snapshot(self) -> dict[str, Any]:
        """Lo que el servidor central necesita para avisar a los celulares."""
        snapshot = self.snapshot()
        return {
            "unidad": snapshot["unit"]["id"],
            "nombre": snapshot["unit"]["name"],
            "hora": snapshot["server_time"],
            "alertas": snapshot["alerts"],
            "cerradas": snapshot["closed"],
            "avisos": [w for w in snapshot["warnings"] if not w.get("enlace")],
            "salas": [
                {"id": room["id"], "nombre": room["name"], "estado": room["state"],
                 "estado_nombre": room["state_label"], "camaras": len(room["cameras"])}
                for room in snapshot["rooms"]
            ],
        }

    # --- Estado y avisos --------------------------------------------------------------

    async def tick(self) -> None:
        """Se llama cada segundo: detecta cambios de cobertura, mantiene la baliza, corta
        las estaciones revocadas y reenvía el estado de vez en cuando."""
        for station_id in self.hub.station_ids():
            if not self.stations.is_active(station_id):
                log.warning("Estación %s revocada: se corta su conexión", station_id)
                self.hub.disconnect_station(station_id)
        link = self.central_link
        signature = (self.coverage.snapshot().signature(), self.mqtt_connected(),
                     link.connected if link else None)
        due = self._monotonic() - self._last_broadcast >= KEEPALIVE_S
        if signature != self._last_signature or due:
            self._last_signature = signature
            await self.publish_state()
        else:
            await self.update_beacon()

    async def update_beacon(self) -> None:
        await self.beacon.apply(self.alerts.has_open(EventType.FALL))

    async def publish_state(self) -> None:
        await self.update_beacon()
        self.hub.broadcast(json.dumps(self.snapshot(), ensure_ascii=False))
        self._last_broadcast = self._monotonic()
        if self.central_link:
            self.central_link.notify()

    def snapshot(self) -> dict[str, Any]:
        config = self.config
        now = self._clock()
        coverage = self.coverage.snapshot()
        active = self.alerts.active()
        closed = self.alerts.closed_since(now - timedelta(hours=config.alerts.show_closed_hours))
        # Por sala: si hay una alerta sin tomar manda el rojo; si todas están tomadas, la sala
        # queda «en atención» con el nombre de quien va, para que nadie más corra.
        room_alerts: dict[str, dict[str, str | None]] = {}
        for alert in active:
            current = room_alerts.get(alert.room_id)
            if current is None or alert.status is AlertStatus.OPEN:
                room_alerts[alert.room_id] = {"status": alert.status.value,
                                              "attended_by": alert.taken_by_name}
        mqtt = self.mqtt_connected()
        beacon = self.beacon.status()

        warnings: list[dict[str, str]] = []
        if not mqtt:
            warnings.append(_warning("critica", "Sin conexión con el broker MQTT: las alertas de "
                                     "los nodos no están llegando a esta pantalla."))
        if not coverage.nodes:
            warnings.append(_warning("alta", "Ningún nodo de detección ha informado todavía."))
        for node in coverage.nodes:
            if not node.alive:
                warnings.append(_warning("alta", f"El nodo {node.id} no responde: sus salas "
                                         "están sin cobertura."))
        if coverage.unknown_rooms:
            warnings.append(_warning("media", "Hay cámaras en salas que no están configuradas: "
                                     + ", ".join(coverage.unknown_rooms) + "."))
        if beacon.error:
            warnings.append(_warning("alta", "La baliza no responde."))
        if self.central_link and not self.central_link.connected:
            warnings.append({**_warning("media", "Sin conexión con el servidor central: las "
                                        "alertas no llegan a los celulares."), "enlace": True})

        return {
            "type": "state",
            "server_time": to_db(now),
            "unit": {"id": config.unit_id, "name": config.unit_name},
            "settings": {
                "escalate_sound_after_s": config.alerts.escalate_sound_after_s,
                "remind_close_after_min": config.alerts.remind_close_after_min,
                "show_closed_hours": config.alerts.show_closed_hours,
            },
            "alerts": [self._alert_json(alert) for alert in active],
            "closed": [self._alert_json(alert) for alert in closed],
            "rooms": [
                {
                    "id": room.id,
                    "name": room.name,
                    "state": room.state.value,
                    "state_label": ROOM_LABELS[room.state],
                    "has_alert": room.id in room_alerts,
                    "alert_status": room_alerts.get(room.id, {}).get("status"),
                    "attended_by": room_alerts.get(room.id, {}).get("attended_by"),
                    "cameras": [
                        {"id": c.id, "state": c.state.value, "fps": round(c.fps, 1),
                         "error": c.error}
                        for c in room.cameras
                    ],
                }
                for room in coverage.rooms
            ],
            "staff": [{"id": m.id, "name": m.display_name} for m in self.staff.list()],
            "system": {
                "mqtt": mqtt,
                "beacon": {"configured": beacon.configured, "on": beacon.on,
                           "error": beacon.error},
                "nodes": [{"id": n.id, "alive": n.alive, "version": n.software_version}
                          for n in coverage.nodes],
            },
            "warnings": warnings,
        }

    def _alert_json(self, alert: Alert) -> dict[str, Any]:
        outcomes = OUTCOMES[alert.type]
        return {
            "id": alert.id,
            "type": alert.type.value,
            "type_label": TYPE_LABELS[alert.type],
            "priority": alert.priority,
            "status": alert.status.value,
            "status_label": STATUS_LABELS[alert.status],
            "room_id": alert.room_id,
            "room_name": self.config.room_name(alert.room_id),
            "bed_name": self.config.bed_name(alert.bed_id),
            "event_count": alert.event_count,
            "opened_at": to_db(alert.opened_at),
            "taken_at": to_db(alert.taken_at) if alert.taken_at else None,
            "taken_by_name": alert.taken_by_name,
            "closed_at": to_db(alert.closed_at) if alert.closed_at else None,
            "closed_by_name": alert.closed_by_name,
            "outcome": alert.outcome,
            "outcome_label": outcomes.get(alert.outcome) if alert.outcome else None,
            "outcomes": [{"id": key, "label": label} for key, label in outcomes.items()],
        }


def _warning(level: str, text: str) -> dict[str, str]:
    return {"level": level, "text": text}
