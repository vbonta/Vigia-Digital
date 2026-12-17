"""Registro de auditoría encadenado.

Cada entrada guarda el hash de la anterior, así que borrar, editar o reordenar una
entrada rompe la cadena desde ese punto. Además, la base rechaza UPDATE y DELETE sobre la
tabla (ver los triggers en db.py). La cadena no impide que alguien con acceso total al
disco la reescriba entera: para eso, el servidor central guardará copias del último hash
(etapa 2).

Qué se registra: cada acción sobre una alerta, cada intento de PIN fallido y cada bloqueo,
el alta y baja de personas y estaciones, y cada cambio hecho desde la línea de comandos.
Nunca se registran PIN, tokens ni claves.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from vigia_common import utcnow
from vigia_master.db import to_db, transaction

GENESIS = "0" * 64


@dataclass(frozen=True, slots=True)
class AuditEntry:
    seq: int
    at: str
    actor: str
    action: str
    target: str | None
    detail: dict[str, Any]
    prev_hash: str
    hash: str


def _digest(prev_hash: str, seq: int, at: str, actor: str, action: str, target: str | None,
            detail_json: str) -> str:
    body = json.dumps(
        [seq, at, actor, action, target, detail_json], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(f"{prev_hash}{body}".encode()).hexdigest()


class AuditLog:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow) -> None:
        self._conn = conn
        self._clock = clock

    def append(
        self,
        actor: str,
        action: str,
        target: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> int:
        """Agrega una entrada. Dentro de una transacción ya abierta, forma parte de ella."""
        detail_json = json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)
        at = to_db(self._clock())
        with transaction(self._conn):
            last = self._conn.execute(
                "SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq, prev_hash = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
            digest = _digest(prev_hash, seq, at, actor, action, target, detail_json)
            self._conn.execute(
                "INSERT INTO audit (seq, at, actor, action, target, detail, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (seq, at, actor, action, target, detail_json, prev_hash, digest),
            )
        return seq

    def verify(self) -> int | None:
        """Recorre la cadena. Devuelve el número de la primera entrada alterada, o None."""
        prev_hash, expected_seq = GENESIS, 1
        for row in self._conn.execute("SELECT * FROM audit ORDER BY seq"):
            digest = _digest(prev_hash, row["seq"], row["at"], row["actor"], row["action"],
                             row["target"], row["detail"])
            if row["seq"] != expected_seq or row["prev_hash"] != prev_hash or row["hash"] != digest:
                return row["seq"]
            prev_hash, expected_seq = row["hash"], expected_seq + 1
        return None

    def recent(self, limit: int = 50) -> list[AuditEntry]:
        rows = self._conn.execute(
            "SELECT * FROM audit ORDER BY seq DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            AuditEntry(
                seq=row["seq"], at=row["at"], actor=row["actor"], action=row["action"],
                target=row["target"], detail=json.loads(row["detail"]),
                prev_hash=row["prev_hash"], hash=row["hash"],
            )
            for row in rows
        ]
