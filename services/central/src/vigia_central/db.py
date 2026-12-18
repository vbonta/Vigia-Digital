"""Acceso a PostgreSQL y migraciones del esquema.

Cada unidad de trabajo abre su conexión, hace todo dentro de una transacción y la cierra:
confirma si terminó bien y deshace si hubo cualquier error. El servidor central recibe
pocas peticiones por segundo, así que no hace falta un pool de conexiones todavía.

Las migraciones son archivos SQL numerados en `migrations/`. Se aplican en orden, cada
una una sola vez, con un candado para que dos procesos no migren a la vez. El servidor
no arranca si falta alguna: hay que aplicarlas a propósito (`vigia-central base migrar`).
"""

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from vigia_central.config import DatabaseConfig

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
MIGRATION_LOCK = 7_243_001
_MIGRATION_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")

# Códigos de error de PostgreSQL (SQLSTATE) que el servidor traduce a mensajes claros.
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"
CHECK_VIOLATION = "23514"
EXCLUSION_VIOLATION = "23P01"


class Cursor(Protocol):
    def fetchone(self) -> dict[str, Any] | None: ...
    def fetchall(self) -> list[dict[str, Any]]: ...


class Connection(Protocol):
    def execute(self, query: str, params: dict[str, Any] | None = None) -> Cursor: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


def sqlstate(error: BaseException) -> str | None:
    """El código SQLSTATE de un error de la base (psycopg lo expone como .sqlstate)."""
    return getattr(error, "sqlstate", None)


class Database:
    def __init__(self, connect: Callable[[], Connection]) -> None:
        self._connect = connect

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def psycopg_connector(config: DatabaseConfig, search_path: str | None = None
                      ) -> Callable[[], Connection]:
    """Conexiones reales con psycopg 3: filas como diccionarios y horas en UTC."""
    import psycopg
    from psycopg.rows import dict_row

    options = "-c TimeZone=UTC"
    if search_path:
        options += f" -c search_path={search_path}"

    def connect() -> Connection:
        return psycopg.connect(
            host=config.host,
            port=config.port,
            dbname=config.name,
            user=config.user,
            password=config.password,
            connect_timeout=config.connect_timeout_s,
            application_name="vigia-central",
            options=options,
            row_factory=dict_row,
        )

    return connect


# --- Migraciones ----------------------------------------------------------------------


def available_migrations() -> list[tuple[int, str, Path]]:
    found = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        match = _MIGRATION_NAME.match(path.name)
        if match:
            found.append((int(match.group(1)), path.stem, path))
    return found


def _ensure_table(conn: Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version integer PRIMARY KEY,"
        " name text NOT NULL,"
        " applied_at timestamptz NOT NULL DEFAULT now())"
    )


def applied_migrations(db: Database) -> set[int]:
    with db.transaction() as conn:
        exists = conn.execute(
            "SELECT to_regclass('schema_migrations') IS NOT NULL AS ok"
        ).fetchone()
        if not exists or not exists["ok"]:
            return set()
        return {row["version"] for row in conn.execute(
            "SELECT version FROM schema_migrations").fetchall()}


def pending_migrations(db: Database) -> list[str]:
    applied = applied_migrations(db)
    return [name for version, name, _ in available_migrations() if version not in applied]


def migrate(db: Database) -> list[str]:
    """Aplica las migraciones pendientes, todas en una transacción. Devuelve sus nombres."""
    done = []
    with db.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%(key)s)", {"key": MIGRATION_LOCK})
        _ensure_table(conn)
        applied = {row["version"] for row in conn.execute(
            "SELECT version FROM schema_migrations").fetchall()}
        for version, name, path in available_migrations():
            if version in applied:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (%(v)s, %(n)s)",
                {"v": version, "n": name},
            )
            done.append(name)
    return done
