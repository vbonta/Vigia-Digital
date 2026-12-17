import pytest
from master_support import GOOD_PIN, FakeClock

from vigia_master.audit import AuditLog
from vigia_master.config import MasterConfig
from vigia_master.db import connect
from vigia_master.security import PinHasher
from vigia_master.staff import Role, StaffDirectory
from vigia_master.stations import StationRegistry


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "maestro.db")
    yield connection
    connection.close()


@pytest.fixture
def hasher() -> PinHasher:
    return PinHasher(pepper=b"p" * 32, log2_n=10)  # barato, solo para pruebas


@pytest.fixture
def audit(conn, clock) -> AuditLog:
    return AuditLog(conn, clock)


@pytest.fixture
def staff(conn, hasher, audit, clock) -> StaffDirectory:
    return StaffDirectory(conn, hasher, audit, clock, max_attempts=5, lockout_s=300)


@pytest.fixture
def stations(conn, audit, clock) -> StationRegistry:
    return StationRegistry(conn, audit, clock, enrollment_ttl_s=900)


@pytest.fixture
def ana(staff):
    return staff.add("Ana Pérez", Role.STAFF, GOOD_PIN, actor="cli:prueba")


@pytest.fixture
def config(tmp_path) -> MasterConfig:
    return MasterConfig.model_validate(
        {
            "hospital_id": "hospital-demo",
            "unit_id": "salud-mental",
            "unit_name": "Salud Mental Adultos",
            "database": str(tmp_path / "maestro.db"),
            "security": {"pin_pepper_file": str(tmp_path / "pepper.key")},
            "web": {"public_url": "http://testserver", "cookie_secure": False},
            "rooms": [
                {"id": "sala-1", "name": "Sala 1", "beds": [{"id": "cama-1", "name": "Cama 1"}]},
                {"id": "sala-2", "name": "Sala 2", "beds": [{"id": "cama-2", "name": "Cama 2"}]},
                {"id": "sala-3", "name": "Sala 3"},
            ],
        }
    )
