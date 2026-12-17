import sqlite3

import pytest
from master_support import GOOD_PIN, OTHER_PIN
from pydantic import ValidationError

from vigia_master.audit import AuditLog
from vigia_master.config import MasterConfig, load_config
from vigia_master.db import MIGRATIONS, connect
from vigia_master.security import (
    PinHasher,
    WeakPinError,
    check_pin_strength,
    load_or_create_pepper,
)
from vigia_master.staff import PinLocked, PinRejected, Role
from vigia_master.stations import EnrollmentError

# --- Configuración ------------------------------------------------------------------


def test_example_config_is_valid():
    from pathlib import Path

    example = Path(__file__).parents[1] / "config.example.yaml"
    config = load_config(example, environ={"VIGIA_MQTT_PASSWORD": "x"})
    assert config.rooms and config.unit_id


def test_rejects_repeated_rooms(config):
    data = config.model_dump()
    data["rooms"].append({"id": "sala-1", "name": "Otra"})
    with pytest.raises(ValidationError, match="Salas repetidas"):
        MasterConfig.model_validate(data)


def test_http_beacon_needs_urls(config):
    data = config.model_dump()
    data["beacon"] = {"kind": "http", "on_url": "http://10.0.0.5/relay/0?turn=on"}
    with pytest.raises(ValidationError):
        MasterConfig.model_validate(data)


def test_secrets_come_from_environment(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "hospital_id: h\nunit_id: u\nunit_name: U\nrooms: [{id: s, name: S}]\n"
        "mqtt: {username: maestro, password: '${CLAVE}'}\n"
        "beacon: {kind: http, on_url: 'http://admin:${RELE}@10.0.0.5/on', "
        "off_url: 'http://admin:${RELE}@10.0.0.5/off'}\n",
        encoding="utf-8-sig",
    )
    config = load_config(path, environ={"CLAVE": "c1", "RELE": "r1"})
    assert config.mqtt.password == "c1"
    assert config.beacon.on_url == "http://admin:r1@10.0.0.5/on"


# --- Base de datos --------------------------------------------------------------------


def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "m.db"
    connect(path).close()
    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_refuses_newer_database(tmp_path):
    path = tmp_path / "m.db"
    conn = connect(path)
    conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    conn.close()
    with pytest.raises(RuntimeError, match="más nueva"):
        connect(path)


# --- PIN ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pin", ["12345", "1234567", "12a456", "111111", "123456", "654321", "890123", "121212",
            "123123", "159753"],
)
def test_rejects_weak_pins(pin):
    with pytest.raises(WeakPinError):
        check_pin_strength(pin)


@pytest.mark.parametrize("pin", [GOOD_PIN, OTHER_PIN, "135792", "908172"])
def test_accepts_reasonable_pins(pin):
    check_pin_strength(pin)


def test_pin_hash_verifies_and_depends_on_pepper(hasher):
    stored = hasher.hash(GOOD_PIN)
    assert stored.startswith("scrypt$10$8$1$")
    assert hasher.verify(GOOD_PIN, stored)
    assert not hasher.verify(OTHER_PIN, stored)
    assert not PinHasher(pepper=b"q" * 32, log2_n=10).verify(GOOD_PIN, stored)
    assert hasher.hash(GOOD_PIN) != stored  # sal distinta en cada hash
    assert not hasher.verify(GOOD_PIN, "basura")


def test_needs_rehash_when_cost_changes(hasher):
    stored = hasher.hash(GOOD_PIN)
    assert not hasher.needs_rehash(stored)
    assert PinHasher(pepper=hasher.pepper, log2_n=15).needs_rehash(stored)


def test_pepper_is_created_once(tmp_path):
    path = tmp_path / "secreto" / "pepper.key"
    first = load_or_create_pepper(path)
    assert len(first) == 32
    assert load_or_create_pepper(path) == first


# --- Auditoría ------------------------------------------------------------------------


def test_audit_chain_detects_tampering(conn, audit):
    for i in range(3):
        audit.append("cli:prueba", "prueba", str(i), {"n": i})
    assert audit.verify() is None
    with pytest.raises(sqlite3.IntegrityError, match="solo admite agregar"):
        conn.execute("UPDATE audit SET actor = 'otro' WHERE seq = 2")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM audit WHERE seq = 3")

    # Alguien con acceso al disco quita los triggers y edita una entrada.
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("""UPDATE audit SET detail = '{"n": 99}' WHERE seq = 2""")
    assert audit.verify() == 2


def test_audit_never_contains_pins(staff, conn):
    member = staff.add("Luis Soto", Role.STAFF, GOOD_PIN, actor="cli:prueba")
    with pytest.raises(PinRejected):
        staff.verify_pin(member.id, OTHER_PIN, actor="estacion:x")
    dump = "\n".join(str(tuple(row)) for row in conn.execute("SELECT * FROM audit"))
    assert GOOD_PIN not in dump and OTHER_PIN not in dump


# --- Personal -------------------------------------------------------------------------


def test_add_and_verify(staff, ana):
    assert staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x").display_name == "Ana Pérez"
    assert [m.display_name for m in staff.list()] == ["Ana Pérez"]
    assert staff.find(ana.id[:8]).id == ana.id


def test_wrong_pin_counts_down_then_locks(staff, ana, clock, audit):
    for left in (4, 3, 2, 1):
        with pytest.raises(PinRejected, match=f"Quedan {left}"):
            staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")
    with pytest.raises(PinLocked) as locked:
        staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")
    assert (locked.value.until - clock.now).total_seconds() == 300

    # Bloqueada: ni siquiera el PIN correcto vale.
    with pytest.raises(PinLocked):
        staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x")
    clock.advance(301)
    assert staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x").id == ana.id
    actions = [entry.action for entry in audit.recent()]
    assert actions.count("pin.fallido") == 5 and actions.count("pin.bloqueo") == 1


def test_repeated_lockouts_double(staff, ana, clock):
    for expected in (300, 600, 1200):
        for _ in range(4):
            with pytest.raises(PinRejected):
                staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")
        with pytest.raises(PinLocked) as locked:
            staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")
        assert (locked.value.until - clock.now).total_seconds() == expected
        clock.advance(expected + 1)


def test_coordination_can_unlock(staff, ana):
    for _ in range(5):
        with pytest.raises(PinRejected):
            staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")
    staff.unlock(ana.id, actor="cli:prueba")
    assert staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x")


def test_inactive_staff_cannot_use_pin(staff, ana):
    staff.deactivate(ana.id, actor="cli:prueba")
    assert staff.list() == []
    with pytest.raises(PinRejected, match="no está habilitada"):
        staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x")


def test_change_pin(staff, ana):
    staff.set_pin(ana.id, OTHER_PIN, actor="cli:prueba")
    with pytest.raises(PinRejected):
        staff.verify_pin(ana.id, GOOD_PIN, actor="estacion:x")
    assert staff.verify_pin(ana.id, OTHER_PIN, actor="estacion:x")


def test_add_rejects_weak_pin(staff):
    with pytest.raises(WeakPinError):
        staff.add("Luis", Role.STAFF, "123456", actor="cli:prueba")


# --- Estaciones -----------------------------------------------------------------------


def test_enrollment_is_single_use(stations):
    station, code = stations.create_enrollment("Estación enfermería", actor="cli:prueba")
    assert not station.active
    enrolled, token = stations.enroll(code)
    assert enrolled.active
    assert stations.authenticate(token).id == station.id
    with pytest.raises(EnrollmentError):
        stations.enroll(code)


def test_enrollment_expires(stations, clock):
    _, code = stations.create_enrollment("Estación", actor="cli:prueba")
    clock.advance(901)
    with pytest.raises(EnrollmentError, match="venció"):
        stations.enroll(code)


def test_revoked_station_is_rejected(stations):
    station, code = stations.create_enrollment("Estación", actor="cli:prueba")
    _, token = stations.enroll(code)
    stations.revoke(station.id, actor="cli:prueba")
    assert stations.authenticate(token) is None
    assert not stations.is_active(station.id)


def test_renewal_replaces_old_token(stations):
    station, code = stations.create_enrollment("Estación", actor="cli:prueba")
    _, old_token = stations.enroll(code)
    _, new_token = stations.enroll(stations.renew_enrollment(station.id, actor="cli:prueba"))
    assert stations.authenticate(old_token) is None
    assert stations.authenticate(new_token).id == station.id


def test_unknown_token(stations):
    assert stations.authenticate(None) is None
    assert stations.authenticate("inventado") is None


def test_audit_log_type(audit):
    assert isinstance(audit, AuditLog)
