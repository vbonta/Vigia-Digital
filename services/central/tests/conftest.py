"""Base de datos de prueba para el servidor central.

Las pruebas de la base corren contra un PostgreSQL de verdad, cada una en un esquema
propio que se borra al terminar (la base que uses no se toca fuera de ese esquema):

    $env:VIGIA_TEST_DATABASE = "host=127.0.0.1 dbname=vigia_central user=vigia_central password=..."

Sin esa variable, se saltan. VIGIA_TEST_DB_FACTORY="modulo:funcion" permite usar otro
conductor de base en entornos donde psycopg no se puede instalar.
"""

import importlib
import os
import uuid

import pytest

from vigia_central.db import Database, migrate


def _connector(search_path: str):
    factory = os.environ.get("VIGIA_TEST_DB_FACTORY")
    if factory:
        module, _, name = factory.partition(":")
        return getattr(importlib.import_module(module), name)(search_path)
    conninfo = os.environ.get("VIGIA_TEST_DATABASE")
    if not conninfo:
        pytest.skip("Sin base de pruebas: define VIGIA_TEST_DATABASE (ver tests/conftest.py)")
    import psycopg
    from psycopg.rows import dict_row

    return lambda: psycopg.connect(
        conninfo, row_factory=dict_row,
        options=f"-c TimeZone=UTC -c search_path={search_path}",
    )


@pytest.fixture
def database():
    schema = f"prueba_{uuid.uuid4().hex[:12]}"
    db = Database(_connector(f"{schema},public"))
    with db.transaction() as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    try:
        migrate(db)
        yield db
    finally:
        with db.transaction() as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
