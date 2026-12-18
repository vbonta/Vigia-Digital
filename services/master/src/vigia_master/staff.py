"""Personal de la unidad y verificación de PIN.

En la etapa 1 las personas se dan de alta en el maestro con la línea de comandos. En la
etapa 2 vendrán del servidor central (Keycloak), que bajará al maestro solo el nombre, el
rol y el hash del PIN.

Bloqueo: tras `max_attempts` PIN equivocados seguidos, la persona queda bloqueada
`lockout_s` segundos; cada bloqueo siguiente dura el doble, hasta una hora. Un PIN
correcto reinicia la cuenta. La coordinación puede desbloquear antes desde la línea de
comandos.
"""

import re
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from vigia_common import utcnow
from vigia_master.audit import AuditLog
from vigia_master.db import from_db, like_prefix, to_db, transaction
from vigia_master.security import PinHasher, check_pin_strength

MAX_LOCKOUT = timedelta(hours=1)
_AMBIGUOUS = "Varias coinciden; usa más caracteres del identificador"


class Role(StrEnum):
    STAFF = "personal"
    SHIFT_LEAD = "jefatura"
    COORDINATION = "coordinacion"


@dataclass(frozen=True, slots=True)
class StaffMember:
    id: str
    display_name: str
    role: Role
    active: bool
    locked_until: datetime | None
    username: str | None = None
    """Su cuenta de Keycloak: con ella actúa desde la app del celular."""

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and self.locked_until > now


class PinRejected(Exception):
    """El PIN no se aceptó. El mensaje se puede mostrar en la estación."""


class PinLocked(PinRejected):
    def __init__(self, until: datetime) -> None:
        super().__init__("Demasiados intentos fallidos. Espera o pide a coordinación desbloquear.")
        self.until = until


def _member(row: sqlite3.Row) -> StaffMember:
    return StaffMember(
        id=row["id"],
        display_name=row["display_name"],
        role=Role(row["role"]),
        active=bool(row["active"]),
        locked_until=from_db(row["locked_until"]),
        username=row["username"],
    )


_USERNAME = re.compile(r"^[A-Za-z0-9._@-]{1,80}$")


def check_username(username: str) -> str:
    username = username.strip()
    if not _USERNAME.match(username):
        raise ValueError("El usuario de Keycloak solo admite letras, números, punto, guion, "
                         "guion bajo y @ (hasta 80)")
    return username


class StaffDirectory:
    def __init__(
        self,
        conn: sqlite3.Connection,
        hasher: PinHasher,
        audit: AuditLog,
        clock: Callable[[], datetime] = utcnow,
        max_attempts: int = 5,
        lockout_s: int = 300,
    ) -> None:
        self._conn = conn
        self._hasher = hasher
        self._audit = audit
        self._clock = clock
        self._max_attempts = max_attempts
        self._lockout = timedelta(seconds=lockout_s)

    # --- Administración (línea de comandos) ----------------------------------------

    def add(self, display_name: str, role: Role, pin: str, actor: str,
            username: str | None = None) -> StaffMember:
        display_name = " ".join(display_name.split())
        if not 1 <= len(display_name) <= 60:
            raise ValueError("El nombre debe tener entre 1 y 60 caracteres")
        check_pin_strength(pin)
        username = check_username(username) if username else None
        staff_id = str(uuid.uuid4())
        now = to_db(self._clock())
        with transaction(self._conn):
            self._ensure_username_free(username, staff_id)
            self._conn.execute(
                "INSERT INTO staff (id, display_name, role, pin_hash, username, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (staff_id, display_name, role.value, self._hasher.hash(pin), username, now, now),
            )
            self._audit.append(actor, "persona.alta", staff_id,
                               {"rol": role.value, "usuario": username})
        return self.get(staff_id)

    def set_username(self, staff_id: str, username: str | None, actor: str) -> None:
        """Vincula (o desvincula, con None) la cuenta de Keycloak de una persona."""
        username = check_username(username) if username else None
        with transaction(self._conn):
            self._ensure_username_free(username, staff_id)
            cursor = self._conn.execute(
                "UPDATE staff SET username = ?, updated_at = ? WHERE id = ?",
                (username, to_db(self._clock()), staff_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"No existe la persona {staff_id}")
            self._audit.append(actor, "persona.usuario", staff_id, {"usuario": username})

    def _ensure_username_free(self, username: str | None, staff_id: str) -> None:
        if username is None:
            return
        row = self._conn.execute(
            "SELECT display_name FROM staff WHERE username = ? AND active = 1 AND id != ?",
            (username, staff_id),
        ).fetchone()
        if row:
            raise ValueError(f"El usuario {username} ya es de {row['display_name']}")

    def by_username(self, username: str) -> StaffMember:
        """La persona activa con esa cuenta de Keycloak."""
        row = self._conn.execute(
            "SELECT * FROM staff WHERE username = ? AND active = 1", (username,)
        ).fetchone()
        if row is None:
            raise KeyError(f"El usuario {username} no está en el personal de esta unidad")
        return _member(row)

    def set_pin(self, staff_id: str, pin: str, actor: str) -> None:
        check_pin_strength(pin)
        self._update(staff_id, actor, "persona.cambio_pin",
                     "pin_hash = ?, failed_attempts = 0", (self._hasher.hash(pin),))

    def deactivate(self, staff_id: str, actor: str) -> None:
        self._update(staff_id, actor, "persona.baja", "active = 0", ())

    def activate(self, staff_id: str, actor: str) -> None:
        self._update(staff_id, actor, "persona.reactivacion", "active = 1", ())

    def unlock(self, staff_id: str, actor: str) -> None:
        self._update(staff_id, actor, "persona.desbloqueo",
                     "failed_attempts = 0, locked_until = NULL", ())

    def _update(self, staff_id: str, actor: str, action: str, assignments: str,
                params: tuple) -> None:
        with transaction(self._conn):
            cursor = self._conn.execute(
                f"UPDATE staff SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608 - columnas fijas
                (*params, to_db(self._clock()), staff_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"No existe la persona {staff_id}")
            self._audit.append(actor, action, staff_id)

    # --- Consulta ---------------------------------------------------------------------

    def get(self, staff_id: str) -> StaffMember:
        row = self._conn.execute("SELECT * FROM staff WHERE id = ?", (staff_id,)).fetchone()
        if row is None:
            raise KeyError(f"No existe la persona {staff_id}")
        return _member(row)

    def find(self, id_prefix: str) -> StaffMember:
        """Busca por el inicio del identificador, como se muestra en la línea de comandos."""
        rows = self._conn.execute(
            "SELECT * FROM staff WHERE id LIKE ? ESCAPE '\\'", (like_prefix(id_prefix),)
        ).fetchall()
        if len(rows) != 1:
            raise KeyError(_AMBIGUOUS if rows else "Ninguna persona coincide")
        return _member(rows[0])

    def list(self, include_inactive: bool = False) -> list[StaffMember]:
        query = "SELECT * FROM staff"
        if not include_inactive:
            query += " WHERE active = 1"
        rows = self._conn.execute(query + " ORDER BY display_name COLLATE NOCASE").fetchall()
        return [_member(row) for row in rows]

    # --- Verificación de PIN ----------------------------------------------------------
    # Se separa en dos pasos para que el servidor calcule el hash (lento, ~0,1 s) fuera
    # del hilo principal, y toque la base solo desde ese hilo.

    def begin_verification(self, staff_id: str) -> str:
        """Comprueba que la persona puede intentar y devuelve el hash guardado."""
        row = self._conn.execute(
            "SELECT * FROM staff WHERE id = ?", (staff_id,)
        ).fetchone()
        if row is None or not row["active"]:
            raise PinRejected("Esa persona no está habilitada en esta unidad")
        member = _member(row)
        if member.is_locked(self._clock()):
            raise PinLocked(member.locked_until)  # type: ignore[arg-type]
        return row["pin_hash"]

    def finish_verification(self, staff_id: str, ok: bool, actor: str) -> StaffMember:
        """Registra el resultado. Si el PIN era incorrecto, lanza PinRejected o PinLocked
        después de guardar el intento (la excepción no debe deshacer el conteo)."""
        if ok:
            self._conn.execute(
                "UPDATE staff SET failed_attempts = 0, lockouts = 0, locked_until = NULL "
                "WHERE id = ?",
                (staff_id,),
            )
            return self.get(staff_id)

        now = self._clock()
        locked_until: datetime | None = None
        with transaction(self._conn):
            row = self._conn.execute(
                "UPDATE staff SET failed_attempts = failed_attempts + 1 WHERE id = ? "
                "RETURNING failed_attempts, lockouts",
                (staff_id,),
            ).fetchone()
            attempts = row["failed_attempts"]
            self._audit.append(actor, "pin.fallido", staff_id, {"intento": attempts})
            if attempts >= self._max_attempts:
                duration = min(self._lockout * 2 ** row["lockouts"], MAX_LOCKOUT)
                locked_until = now + duration
                self._conn.execute(
                    "UPDATE staff SET failed_attempts = 0, lockouts = lockouts + 1, "
                    "locked_until = ? WHERE id = ?",
                    (to_db(locked_until), staff_id),
                )
                self._audit.append(
                    actor, "pin.bloqueo", staff_id,
                    {"hasta": to_db(locked_until), "minutos": duration.total_seconds() / 60},
                )
        if locked_until is not None:
            raise PinLocked(locked_until)
        raise PinRejected(f"PIN incorrecto. Quedan {self._max_attempts - attempts} intento(s).")

    def verify_pin(self, staff_id: str, pin: str, actor: str) -> StaffMember:
        """Verificación completa en un paso (línea de comandos y pruebas)."""
        stored = self.begin_verification(staff_id)
        return self.finish_verification(staff_id, self._hasher.verify(pin, stored), actor)

    @property
    def hasher(self) -> PinHasher:
        return self._hasher
