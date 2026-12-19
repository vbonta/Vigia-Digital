"""Alertas en vivo: lo que informan los nodos maestros y lo que piden los celulares.

El servidor central no decide nada sobre una alerta: el dueño de cada alerta es el maestro
de su unidad, que sigue funcionando aunque el servidor central se caiga. Aquí solo se
guarda en memoria el último estado que mandó cada maestro, para repartirlo a los
celulares, y se encolan las órdenes de la app (tomar, cerrar) hasta que el maestro las
recoge y responde.

Los tokens de los maestros se guardan como hash en la base (tabla master_link).
"""

import asyncio
import contextlib
import hashlib
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from vigia_central import audit
from vigia_central.db import Database
from vigia_central.store import NotFound

OFFLINE_AFTER_S = 45.0
COMMAND_TIMEOUT_S = 15.0


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- Tokens de los maestros (en la base) ----------------------------------------------


class MasterLinks:
    def __init__(self, db: Database, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 cache_s: float = 30.0, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.db = db
        self._clock = clock
        self._cache: dict[str, tuple[str | None, float]] = {}
        self._cache_s = cache_s
        self._monotonic = monotonic

    def create(self, unit_id: str, actor: str) -> str:
        """Crea (o reemplaza) el token de la unidad y lo devuelve. Solo se muestra una vez."""
        token = "vgm_" + secrets.token_urlsafe(32)
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 AS ok FROM unit WHERE id = %(u)s",
                            {"u": unit_id}).fetchone() is None:
                raise NotFound(f"La unidad {unit_id} no existe")
            replaced = conn.execute(
                "SELECT 1 AS ok FROM master_link WHERE unit_id = %(u)s", {"u": unit_id}
            ).fetchone() is not None
            conn.execute(
                "INSERT INTO master_link (unit_id, token_hash, created_by)"
                " VALUES (%(u)s, %(h)s, %(by)s) ON CONFLICT (unit_id) DO UPDATE"
                " SET token_hash = EXCLUDED.token_hash, created_at = now(),"
                " created_by = EXCLUDED.created_by",
                {"u": unit_id, "h": hash_token(token), "by": actor},
            )
            audit.append(conn, actor, "maestro.enlazado", unit_id=unit_id, clock=self._clock,
                         detail={"reemplaza_token_anterior": replaced})
        self._cache.clear()
        return token

    def unit_for(self, token: str) -> str | None:
        """La unidad dueña del token, o None. Se recuerda unos segundos para no ir a la base
        en cada consulta; un token reemplazado deja de servir en ese plazo."""
        digest = hash_token(token)
        cached = self._cache.get(digest)
        now = self._monotonic()
        if cached and now - cached[1] < self._cache_s:
            return cached[0]
        with self.db.transaction() as conn:
            row = conn.execute("SELECT unit_id FROM master_link WHERE token_hash = %(h)s",
                               {"h": digest}).fetchone()
        unit = row["unit_id"] if row else None
        if len(self._cache) > 1000:
            self._cache.clear()
        self._cache[digest] = (unit, now)
        return unit

    def listing(self) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            return conn.execute(
                "SELECT u.id, u.name, m.created_at, m.created_by FROM unit u"
                " LEFT JOIN master_link m ON m.unit_id = u.id ORDER BY u.id"
            ).fetchall()


# --- Estado en vivo y órdenes (en memoria) ----------------------------------------------


@dataclass
class Command:
    id: str
    unit_id: str
    action: str
    alert_id: str
    username: str
    name: str
    outcome: str | None
    result: asyncio.Future = field(repr=False)

    def as_json(self) -> dict[str, Any]:
        return {"id": self.id, "accion": self.action, "alerta": self.alert_id,
                "usuario": self.username, "nombre": self.name, "resultado": self.outcome}


@dataclass
class UnitLive:
    snapshot: dict[str, Any] | None = None
    received_at: datetime | None = None
    last_seen: float | None = None
    pending: list[Command] = field(default_factory=list)
    in_flight: dict[str, Command] = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    online: bool = False


class Subscriber:
    """Un celular conectado. Solo guarda «hay novedades»: siempre se envía el estado más
    reciente, nunca una cola de estados viejos."""

    def __init__(self, units: list[str]) -> None:
        self.units = set(units)
        self._dirty = asyncio.Event()
        self._dirty.set()  # al conectarse recibe el estado de inmediato

    def mark(self) -> None:
        self._dirty.set()

    async def wait(self) -> None:
        await self._dirty.wait()
        self._dirty.clear()


class LiveHub:
    def __init__(self, monotonic: Callable[[], float] = time.monotonic,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 offline_after_s: float = OFFLINE_AFTER_S) -> None:
        self._monotonic = monotonic
        self._clock = clock
        self._offline_after = offline_after_s
        self._units: dict[str, UnitLive] = {}
        self._subscribers: set[Subscriber] = set()

    def _unit(self, unit_id: str) -> UnitLive:
        return self._units.setdefault(unit_id, UnitLive())

    # --- Lado del maestro -------------------------------------------------------------

    def seen(self, unit_id: str) -> None:
        unit = self._unit(unit_id)
        unit.last_seen = self._monotonic()
        if not unit.online:
            unit.online = True
            self._notify(unit_id)

    def update(self, unit_id: str, snapshot: dict[str, Any]) -> None:
        unit = self._unit(unit_id)
        unit.snapshot = snapshot
        unit.received_at = self._clock()
        self.seen(unit_id)
        self._notify(unit_id)

    async def next_commands(self, unit_id: str, wait_s: float) -> list[Command]:
        """Espera larga: devuelve apenas haya órdenes, o una lista vacía al cumplirse."""
        unit = self._unit(unit_id)
        self.seen(unit_id)
        if not unit.pending:
            unit.wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(unit.wake.wait(), timeout=wait_s)
        self.seen(unit_id)
        commands, unit.pending = unit.pending, []
        for command in commands:
            unit.in_flight[command.id] = command
        return commands

    def resolve(self, unit_id: str, command_id: str, result: dict[str, Any]) -> bool:
        command = self._unit(unit_id).in_flight.pop(command_id, None)
        if command is None:
            return False
        if not command.result.done():
            command.result.set_result(result)
        return True

    def check_offline(self) -> None:
        """Se llama cada pocos segundos: marca como desconectados a los maestros mudos."""
        now = self._monotonic()
        for unit_id, unit in self._units.items():
            silent = unit.last_seen is None or now - unit.last_seen > self._offline_after
            if unit.online and silent:
                unit.online = False
                self._notify(unit_id)

    # --- Lado de la app ---------------------------------------------------------------

    def is_online(self, unit_id: str) -> bool:
        return self._unit(unit_id).online

    def section(self, unit_id: str, key: str) -> list[dict[str, Any]]:
        """Una lista del último estado que mandó el maestro (alertas, cerradas, avisos, salas)."""
        snapshot = self._unit(unit_id).snapshot
        value = snapshot.get(key) if snapshot else None
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    def alerts(self, unit_id: str) -> list[dict[str, Any]]:
        return self.section(unit_id, "alertas")

    def received_at(self, unit_id: str) -> datetime | None:
        return self._unit(unit_id).received_at

    async def submit(self, unit_id: str, action: str, alert_id: str, username: str, name: str,
                     outcome: str | None = None,
                     timeout_s: float = COMMAND_TIMEOUT_S) -> dict[str, Any]:
        unit = self._unit(unit_id)
        if not unit.online:
            return {"ok": False, "error": "La unidad no está conectada al servidor central"}
        command = Command(
            id=str(uuid.uuid4()), unit_id=unit_id, action=action, alert_id=alert_id,
            username=username, name=name, outcome=outcome,
            result=asyncio.get_running_loop().create_future(),
        )
        unit.pending.append(command)
        unit.wake.set()
        try:
            return await asyncio.wait_for(asyncio.shield(command.result), timeout=timeout_s)
        except TimeoutError:
            if command in unit.pending:
                unit.pending.remove(command)
            unit.in_flight.pop(command.id, None)
            return {"ok": False, "error": "La unidad no respondió a tiempo; revisa la estación"}

    def subscribe(self, units: list[str]) -> Subscriber:
        subscriber = Subscriber(units)
        self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    def _notify(self, unit_id: str) -> None:
        for subscriber in self._subscribers:
            if unit_id in subscriber.units:
                subscriber.mark()

    def __len__(self) -> int:
        return len(self._subscribers)
