"""Auditoría encadenada del servidor central.

Cada cambio en la planilla deja una entrada con quién lo hizo, cuándo y qué cambió. Cada
entrada guarda el hash de la anterior: borrar, editar o reordenar una entrada rompe la
cadena desde ese punto. Además, la base rechaza UPDATE, DELETE y TRUNCATE sobre la tabla.

La entrada se escribe en la MISMA transacción que el cambio: o quedan los dos, o ninguno.
Un candado de transacción ordena a los que escriben a la vez, para que la cadena no se
bifurque. Nunca se registran claves ni tokens.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from vigia_central.db import Connection, Database

GENESIS = "0" * 64
AUDIT_LOCK = 7_243_002


@dataclass(frozen=True, slots=True)
class AuditEntry:
    seq: int
    at: datetime
    actor: str
    action: str
    unit_id: str | None
    target: str | None
    detail: dict[str, Any]


def _canonical_time(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _digest(prev_hash: str, seq: int, at: datetime, actor: str, action: str,
            unit_id: str | None, target: str | None, detail_json: str) -> str:
    body = json.dumps(
        [seq, _canonical_time(at), actor, action, unit_id, target, detail_json],
        ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(f"{prev_hash}{body}".encode()).hexdigest()


def append(conn: Connection, actor: str, action: str, *, unit_id: str | None = None,
           target: str | None = None, detail: dict[str, Any] | None = None,
           clock: Callable[[], datetime] | None = None) -> int:
    """Agrega una entrada dentro de la transacción de `conn`. Devuelve su número."""
    conn.execute("SELECT pg_advisory_xact_lock(%(key)s)", {"key": AUDIT_LOCK})
    last = conn.execute(
        "SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    seq, prev_hash = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
    at = (clock or (lambda: datetime.now(UTC)))().replace(microsecond=0)
    detail_json = json.dumps(detail or {}, ensure_ascii=False, sort_keys=True, default=str)
    conn.execute(
        "INSERT INTO audit_log (seq, at, actor, action, unit_id, target, detail, prev_hash, hash)"
        " VALUES (%(seq)s, %(at)s, %(actor)s, %(action)s, %(unit)s, %(target)s, %(detail)s,"
        " %(prev)s, %(hash)s)",
        {
            "seq": seq, "at": at, "actor": actor, "action": action, "unit": unit_id,
            "target": target, "detail": detail_json, "prev": prev_hash,
            "hash": _digest(prev_hash, seq, at, actor, action, unit_id, target, detail_json),
        },
    )
    return seq


def verify(db: Database) -> tuple[int, int | None]:
    """Recorre la cadena. Devuelve (entradas revisadas, primera entrada alterada o None)."""
    prev_hash, expected = GENESIS, 1
    with db.transaction() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY seq").fetchall()
    for row in rows:
        digest = _digest(prev_hash, row["seq"], row["at"], row["actor"], row["action"],
                         row["unit_id"], row["target"], row["detail"])
        if row["seq"] != expected or row["prev_hash"] != prev_hash or row["hash"] != digest:
            return len(rows), row["seq"]
        prev_hash, expected = row["hash"], expected + 1
    return len(rows), None


def recent(db: Database, limit: int = 50, unit_id: str | None = None) -> list[AuditEntry]:
    with db.transaction() as conn:
        rows = conn.execute(
            "SELECT seq, at, actor, action, unit_id, target, detail FROM audit_log"
            " WHERE %(unit)s::text IS NULL OR unit_id = %(unit)s::text"
            " ORDER BY seq DESC LIMIT %(limit)s",
            {"unit": unit_id, "limit": limit},
        ).fetchall()
    return [
        AuditEntry(row["seq"], row["at"], row["actor"], row["action"], row["unit_id"],
                   row["target"], json.loads(row["detail"]))
        for row in rows
    ]
