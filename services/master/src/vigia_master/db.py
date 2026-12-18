"""Base de datos local del nodo maestro (SQLite).

Por qué SQLite y no PostgreSQL en el maestro: es un equipo de borde que debe seguir
funcionando solo. Una base embebida no es un servicio más que pueda caerse, no necesita
administración y aguanta de sobra el volumen de una unidad (unos pocos eventos al día y
el estado de sus cámaras). El servidor central sí usa PostgreSQL.

Reglas:
- Un solo proceso escribe (el servidor del maestro); la línea de comandos también puede
  escribir, y SQLite serializa las escrituras.
- Modo WAL con `synchronous=FULL`: una alerta confirmada no se pierde con un corte de luz.
- Las horas se guardan en UTC, como texto ISO 8601 con milisegundos, así se ordenan bien.
- El esquema se versiona con `PRAGMA user_version` y migraciones que solo se agregan.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

MIGRATIONS: tuple[str, ...] = (
    # 1: esquema inicial de la etapa 1
    """
    CREATE TABLE staff (
        id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('personal', 'jefatura', 'coordinacion')),
        pin_hash TEXT NOT NULL,
        failed_attempts INTEGER NOT NULL DEFAULT 0,
        lockouts INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE stations (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        token_hash TEXT UNIQUE,
        enrollment_hash TEXT UNIQUE,
        enrollment_expires_at TEXT,
        created_at TEXT NOT NULL,
        enrolled_at TEXT,
        revoked_at TEXT,
        last_seen_at TEXT
    );

    CREATE TABLE alerts (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        priority INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('abierta', 'tomada', 'cerrada')),
        room_id TEXT NOT NULL,
        bed_id TEXT,
        camera_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        event_count INTEGER NOT NULL DEFAULT 1,
        confidence REAL NOT NULL,
        occurred_at TEXT NOT NULL,
        opened_at TEXT NOT NULL,
        last_event_at TEXT NOT NULL,
        taken_at TEXT,
        taken_by TEXT REFERENCES staff (id),
        closed_at TEXT,
        closed_by TEXT REFERENCES staff (id),
        outcome TEXT
    );
    CREATE INDEX alerts_not_closed ON alerts (status) WHERE status != 'cerrada';
    CREATE INDEX alerts_closed_at ON alerts (closed_at);

    CREATE TABLE events (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        node_id TEXT NOT NULL,
        camera_id TEXT NOT NULL,
        room_id TEXT NOT NULL,
        bed_id TEXT,
        occurred_at TEXT NOT NULL,
        received_at TEXT NOT NULL,
        confidence REAL NOT NULL,
        payload TEXT NOT NULL,
        alert_id TEXT REFERENCES alerts (id)
    );

    CREATE TABLE alert_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        alert_id TEXT NOT NULL REFERENCES alerts (id),
        action TEXT NOT NULL CHECK (action IN ('tomar', 'cerrar')),
        staff_id TEXT NOT NULL REFERENCES staff (id),
        station_id TEXT REFERENCES stations (id),
        at TEXT NOT NULL,
        detail TEXT
    );

    CREATE TABLE nodes (
        id TEXT PRIMARY KEY,
        last_heartbeat_at TEXT NOT NULL,
        interval_s REAL NOT NULL,
        software_version TEXT NOT NULL,
        uptime_s REAL NOT NULL,
        cpu_percent REAL
    );

    CREATE TABLE cameras (
        id TEXT PRIMARY KEY,
        node_id TEXT NOT NULL,
        room_id TEXT NOT NULL,
        bed_id TEXT,
        state TEXT NOT NULL,
        fps REAL NOT NULL,
        last_frame_at TEXT,
        error TEXT,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE audit (
        seq INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        target TEXT,
        detail TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        hash TEXT NOT NULL
    );
    CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'La auditoría solo admite agregar'); END;
    CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'La auditoría solo admite agregar'); END;
    """,
    # 2: cuenta de Keycloak de cada persona, para actuar desde la app (etapa 3)
    """
    ALTER TABLE staff ADD COLUMN username TEXT;
    CREATE UNIQUE INDEX staff_username_active ON staff (username)
        WHERE username IS NOT NULL AND active = 1;
    """,
)


def connect(path: Path | str) -> sqlite3.Connection:
    """Abre (o crea) la base y la deja al día con las migraciones."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: el servidor usa la conexión desde un solo hilo (el del bucle
    # asyncio), que no siempre es el que la abrió. Nunca se usa desde dos hilos a la vez.
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Aplica las migraciones pendientes, cada una en su propia transacción."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(
            f"La base es de una versión más nueva ({version}) que este programa "
            f"({len(MIGRATIONS)}). Actualiza el nodo maestro."
        )
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
    return len(MIGRATIONS)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Transacción que toma el bloqueo de escritura desde el inicio (sin carreras)."""
    if conn.in_transaction:  # transacción anidada: la maneja la de afuera
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def like_prefix(text: str) -> str:
    """Patrón LIKE que busca `text` al inicio, escapando comodines (usar ESCAPE '\\')."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def to_db(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("La hora debe incluir zona horaria")
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def from_db(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None
