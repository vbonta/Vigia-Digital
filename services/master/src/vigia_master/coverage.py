"""Cobertura de la unidad: qué salas están realmente vigiladas.

Regla del diseño: nunca se muestra una sala como vigilada cuando no lo está. Por eso el
estado de cada sala se calcula siempre desde los latidos de los nodos:

- Un nodo está vivo si su último latido llegó hace menos de 3 intervalos (mínimo 10 s).
  Se usa la hora de llegada al maestro, no la del nodo, así un reloj desfasado no engaña.
- Una cámara vale lo que informa su nodo, y nada si el nodo no está vivo.
- Una sala está vigilada si todas sus cámaras están en línea; degradada si alguna
  funciona y otra no (o va lenta); sin cobertura si ninguna funciona; y sin cámara si
  ningún nodo ha informado una cámara para ella.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from vigia_common import CameraState, Heartbeat, utcnow
from vigia_master.config import RoomConfig
from vigia_master.db import from_db, to_db, transaction

STALE_FACTOR = 3.0
MIN_STALE_S = 10.0


class RoomState(StrEnum):
    WATCHED = "vigilada"
    DEGRADED = "degradada"
    NO_COVERAGE = "sin_cobertura"
    NO_CAMERA = "sin_camara"


class CameraView(StrEnum):
    ONLINE = "en_linea"
    DEGRADED = "degradada"
    OFFLINE = "sin_senal"
    NODE_DOWN = "nodo_caido"


@dataclass(frozen=True, slots=True)
class CameraInfo:
    id: str
    node_id: str
    room_id: str
    bed_id: str | None
    state: CameraView
    fps: float
    error: str | None


@dataclass(frozen=True, slots=True)
class RoomInfo:
    id: str
    name: str
    state: RoomState
    cameras: tuple[CameraInfo, ...]


@dataclass(frozen=True, slots=True)
class NodeInfo:
    id: str
    alive: bool
    last_heartbeat_at: datetime
    software_version: str
    uptime_s: float
    cpu_percent: float | None


@dataclass(frozen=True, slots=True)
class Coverage:
    rooms: tuple[RoomInfo, ...]
    nodes: tuple[NodeInfo, ...]
    unknown_rooms: tuple[str, ...]
    """Salas que informan los nodos pero que no están en la configuración del maestro."""

    def signature(self) -> tuple:
        """Lo que importa para avisar al panel: estados, no los cuadros por segundo."""
        return (
            tuple((r.id, r.state, tuple((c.id, c.state) for c in r.cameras)) for r in self.rooms),
            tuple((n.id, n.alive) for n in self.nodes),
            self.unknown_rooms,
        )


_FROM_NODE = {
    CameraState.ONLINE: CameraView.ONLINE,
    CameraState.DEGRADED: CameraView.DEGRADED,
    CameraState.OFFLINE: CameraView.OFFLINE,
}


class CoverageTracker:
    def __init__(
        self,
        conn: sqlite3.Connection,
        rooms: list[RoomConfig],
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._conn = conn
        self._rooms = rooms
        self._clock = clock

    def record_heartbeat(self, beat: Heartbeat) -> None:
        now = to_db(self._clock())
        reported = [camera.camera_id for camera in beat.cameras]
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO nodes (id, last_heartbeat_at, interval_s, software_version, "
                "uptime_s, cpu_percent) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                "last_heartbeat_at = excluded.last_heartbeat_at, interval_s = excluded.interval_s, "
                "software_version = excluded.software_version, uptime_s = excluded.uptime_s, "
                "cpu_percent = excluded.cpu_percent",
                (beat.node_id, now, beat.interval_s, beat.software_version, beat.uptime_s,
                 beat.cpu_percent),
            )
            for camera in beat.cameras:
                self._conn.execute(
                    "INSERT INTO cameras (id, node_id, room_id, bed_id, state, fps, last_frame_at, "
                    "error, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO "
                    "UPDATE SET node_id = excluded.node_id, room_id = excluded.room_id, "
                    "bed_id = excluded.bed_id, state = excluded.state, fps = excluded.fps, "
                    "last_frame_at = excluded.last_frame_at, error = excluded.error, "
                    "updated_at = excluded.updated_at",
                    (camera.camera_id, beat.node_id, camera.room_id, camera.bed_id,
                     camera.state.value, camera.fps,
                     to_db(camera.last_frame_at) if camera.last_frame_at else None,
                     camera.error, now),
                )
            # Cámaras que este nodo informaba antes y ya no: sin señal (se quitó o se movió).
            placeholders = ",".join("?" * len(reported)) or "''"
            self._conn.execute(
                f"UPDATE cameras SET state = 'offline', fps = 0, updated_at = ?, "  # noqa: S608 - solo marcadores
                f"error = 'El nodo ya no informa esta cámara' "
                f"WHERE node_id = ? AND id NOT IN ({placeholders}) AND state != 'offline'",
                (now, beat.node_id, *reported),
            )

    def forget_node(self, node_id: str) -> bool:
        """Quita un nodo retirado y sus cámaras. Si vuelve a latir, reaparece solo."""
        with transaction(self._conn):
            self._conn.execute("DELETE FROM cameras WHERE node_id = ?", (node_id,))
            return self._conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,)).rowcount > 0

    def forget_camera(self, camera_id: str) -> bool:
        """Quita una cámara retirada para que su sala deje de contarla."""
        with transaction(self._conn):
            return self._conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,)).rowcount > 0

    def snapshot(self) -> Coverage:
        now = self._clock()
        nodes = {}
        for row in self._conn.execute("SELECT * FROM nodes ORDER BY id"):
            last = from_db(row["last_heartbeat_at"])
            limit = timedelta(seconds=max(MIN_STALE_S, STALE_FACTOR * row["interval_s"]))
            nodes[row["id"]] = NodeInfo(
                id=row["id"],
                alive=now - last <= limit,  # type: ignore[operator]
                last_heartbeat_at=last,  # type: ignore[arg-type]
                software_version=row["software_version"],
                uptime_s=row["uptime_s"],
                cpu_percent=row["cpu_percent"],
            )

        cameras: dict[str, list[CameraInfo]] = {}
        for row in self._conn.execute("SELECT * FROM cameras ORDER BY id"):
            node = nodes.get(row["node_id"])
            alive = node is not None and node.alive
            state = _FROM_NODE[CameraState(row["state"])] if alive else CameraView.NODE_DOWN
            cameras.setdefault(row["room_id"], []).append(
                CameraInfo(
                    id=row["id"],
                    node_id=row["node_id"],
                    room_id=row["room_id"],
                    bed_id=row["bed_id"],
                    state=state,
                    fps=row["fps"] if state is not CameraView.NODE_DOWN else 0.0,
                    error=row["error"],
                )
            )

        rooms = tuple(
            RoomInfo(
                id=room.id,
                name=room.name,
                state=_room_state(cameras.get(room.id, [])),
                cameras=tuple(cameras.get(room.id, [])),
            )
            for room in self._rooms
        )
        configured = {room.id for room in self._rooms}
        unknown = tuple(sorted(set(cameras) - configured))
        return Coverage(rooms=rooms, nodes=tuple(nodes.values()), unknown_rooms=unknown)


def _room_state(cameras: list[CameraInfo]) -> RoomState:
    if not cameras:
        return RoomState.NO_CAMERA
    states = {camera.state for camera in cameras}
    if states == {CameraView.ONLINE}:
        return RoomState.WATCHED
    if states & {CameraView.ONLINE, CameraView.DEGRADED}:
        return RoomState.DEGRADED
    return RoomState.NO_COVERAGE
