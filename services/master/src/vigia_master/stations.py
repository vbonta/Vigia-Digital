"""Estaciones de enfermería: los computadores autorizados a mostrar el panel de alertas.

Registro: Informática crea un enlace de un solo uso desde la línea de comandos y lo abre
en el navegador de la estación. Al confirmarlo, el maestro entrega un token aleatorio en
una cookie HttpOnly (JavaScript no puede leerla) y SameSite=Strict (otro sitio no puede
usarla). Desde ahí, la estación muestra el panel sin que nadie inicie sesión.

Una estación robada o reemplazada se revoca al instante: su token deja de valer en la
próxima petición y su conexión en vivo se cierra.
"""

import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from vigia_common import utcnow
from vigia_master.audit import AuditLog
from vigia_master.db import from_db, like_prefix, to_db, transaction
from vigia_master.security import new_token, token_hash

_AMBIGUOUS = "Varias coinciden; usa más caracteres del identificador"
LAST_SEEN_EVERY = timedelta(minutes=1)
"""Cada cuánto se actualiza `last_seen_at` (no en cada petición, para no escribir siempre)."""


@dataclass(frozen=True, slots=True)
class Station:
    id: str
    name: str
    enrolled_at: datetime | None
    revoked_at: datetime | None
    last_seen_at: datetime | None

    @property
    def active(self) -> bool:
        return self.enrolled_at is not None and self.revoked_at is None


def _station(row: sqlite3.Row) -> Station:
    return Station(
        id=row["id"],
        name=row["name"],
        enrolled_at=from_db(row["enrolled_at"]),
        revoked_at=from_db(row["revoked_at"]),
        last_seen_at=from_db(row["last_seen_at"]),
    )


class EnrollmentError(Exception):
    pass


class StationRegistry:
    def __init__(
        self,
        conn: sqlite3.Connection,
        audit: AuditLog,
        clock: Callable[[], datetime] = utcnow,
        enrollment_ttl_s: int = 900,
    ) -> None:
        self._conn = conn
        self._audit = audit
        self._clock = clock
        self._ttl = timedelta(seconds=enrollment_ttl_s)

    def create_enrollment(self, name: str, actor: str) -> tuple[Station, str]:
        """Crea una estación nueva y devuelve el código de registro de un solo uso."""
        name = " ".join(name.split())
        if not 1 <= len(name) <= 60:
            raise ValueError("El nombre debe tener entre 1 y 60 caracteres")
        station_id = str(uuid.uuid4())
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO stations (id, name, created_at) VALUES (?, ?, ?)",
                (station_id, name, to_db(self._clock())),
            )
            code = self._new_code(station_id)
            self._audit.append(actor, "estacion.alta", station_id, {"nombre": name})
        return self.get(station_id), code

    def renew_enrollment(self, station_id: str, actor: str) -> str:
        """Nuevo código para una estación existente (p. ej., se borraron las cookies).
        Al usarlo, el token anterior deja de valer."""
        station = self.get(station_id)
        if station.revoked_at is not None:
            raise EnrollmentError("La estación está revocada; crea una nueva")
        with transaction(self._conn):
            code = self._new_code(station_id)
            self._audit.append(actor, "estacion.nuevo_codigo", station_id)
        return code

    def _new_code(self, station_id: str) -> str:
        code = new_token()
        self._conn.execute(
            "UPDATE stations SET enrollment_hash = ?, enrollment_expires_at = ? WHERE id = ?",
            (token_hash(code), to_db(self._clock() + self._ttl), station_id),
        )
        return code

    def preview(self, code: str) -> Station:
        """La estación a la que corresponde un código vigente (sin usarlo)."""
        row = self._conn.execute(
            "SELECT * FROM stations WHERE enrollment_hash = ?", (token_hash(code),)
        ).fetchone()
        if (
            row is None
            or row["revoked_at"] is not None
            or from_db(row["enrollment_expires_at"]) <= self._clock()  # type: ignore[operator]
        ):
            raise EnrollmentError("El enlace de registro no es válido o ya venció")
        return _station(row)

    def enroll(self, code: str) -> tuple[Station, str]:
        """Usa el código (una sola vez) y devuelve el token de la estación."""
        station = self.preview(code)
        token = new_token()
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE stations SET token_hash = ?, enrolled_at = ?, enrollment_hash = NULL, "
                "enrollment_expires_at = NULL WHERE id = ? AND enrollment_hash = ?",
                (token_hash(token), to_db(self._clock()), station.id, token_hash(code)),
            )
            if cursor.rowcount != 1:
                raise EnrollmentError("El enlace de registro ya se usó")
            self._audit.append(f"estacion:{station.id}", "estacion.registro", station.id)
        return self.get(station.id), token

    def authenticate(self, token: str | None) -> Station | None:
        if not token:
            return None
        row = self._conn.execute(
            "SELECT * FROM stations WHERE token_hash = ? AND revoked_at IS NULL",
            (token_hash(token),),
        ).fetchone()
        if row is None:
            return None
        station = _station(row)
        now = self._clock()
        if station.last_seen_at is None or now - station.last_seen_at > LAST_SEEN_EVERY:
            self._conn.execute(
                "UPDATE stations SET last_seen_at = ? WHERE id = ?", (to_db(now), station.id)
            )
        return station

    def is_active(self, station_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM stations WHERE id = ? AND revoked_at IS NULL AND token_hash IS NOT NULL",
            (station_id,),
        ).fetchone()
        return row is not None

    def revoke(self, station_id: str, actor: str) -> None:
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE stations SET revoked_at = ?, token_hash = NULL, enrollment_hash = NULL "
                "WHERE id = ? AND revoked_at IS NULL",
                (to_db(self._clock()), station_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"No existe una estación activa {station_id}")
            self._audit.append(actor, "estacion.revocacion", station_id)

    def get(self, station_id: str) -> Station:
        row = self._conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
        if row is None:
            raise KeyError(f"No existe la estación {station_id}")
        return _station(row)

    def find(self, id_prefix: str) -> Station:
        rows = self._conn.execute(
            "SELECT * FROM stations WHERE id LIKE ? ESCAPE '\\'", (like_prefix(id_prefix),)
        ).fetchall()
        if len(rows) != 1:
            raise KeyError(_AMBIGUOUS if rows else "Ninguna estación coincide")
        return _station(rows[0])

    def list(self) -> list[Station]:
        rows = self._conn.execute("SELECT * FROM stations ORDER BY created_at").fetchall()
        return [_station(row) for row in rows]
