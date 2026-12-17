import pytest
import yaml
from master_support import GOOD_PIN

from vigia_common import CameraState, CameraStatus, Heartbeat
from vigia_master.cli import main, short_ids
from vigia_master.coverage import CoverageTracker
from vigia_master.db import connect


@pytest.fixture
def config_file(tmp_path, config):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config.model_dump(mode="json")), encoding="utf-8")
    return str(path)


def prompts(*answers):
    replies = iter(answers)
    return lambda _prompt: next(replies)


def run(config_file, *args, pin=None):
    pin_prompt = prompts(pin, pin) if pin else prompts()
    return main(["--config", config_file, *args], pin_prompt=pin_prompt)


def test_add_and_list_staff(config_file, capsys):
    assert run(config_file, "personal", "agregar", "--nombre", "Ana Pérez", pin=GOOD_PIN) == 0
    assert run(config_file, "personal", "listar") == 0
    out = capsys.readouterr().out
    assert "Agregada: Ana Pérez (personal)" in out and "Ana Pérez" in out.splitlines()[-1]


def test_weak_or_mismatched_pin_is_rejected(config_file, capsys):
    assert run(config_file, "personal", "agregar", "--nombre", "Luis", pin="123456") == 1
    assert main(["--config", config_file, "personal", "agregar", "--nombre", "Luis"],
                pin_prompt=prompts(GOOD_PIN, "730264")) == 1
    err = capsys.readouterr().err
    assert "secuencia" in err and "no coinciden" in err


def test_staff_actions_by_id_prefix(config_file, capsys):
    run(config_file, "personal", "agregar", "--nombre", "Ana Pérez", pin=GOOD_PIN)
    staff_id = capsys.readouterr().out.split("id ")[-1].strip()
    assert run(config_file, "personal", "desactivar", staff_id[:6]) == 0
    assert run(config_file, "personal", "listar") == 0
    assert "No hay personal" in capsys.readouterr().out
    assert run(config_file, "personal", "reactivar", staff_id[:6]) == 0
    assert run(config_file, "personal", "desbloquear", "zzz") == 1


def test_register_station_prints_single_use_link(config_file, capsys):
    assert run(config_file, "estacion", "registrar", "--nombre", "Estación enfermería") == 0
    out = capsys.readouterr().out
    assert "http://testserver/estacion/registro?codigo=" in out
    assert run(config_file, "estacion", "listar") == 0
    assert "esperando registro" in capsys.readouterr().out


def test_audit_verify(config_file, capsys):
    run(config_file, "personal", "agregar", "--nombre", "Ana Pérez", pin=GOOD_PIN)
    assert run(config_file, "auditoria", "verificar") == 0
    assert "íntegra: 1 entradas" in capsys.readouterr().out
    assert run(config_file, "auditoria", "ver") == 0
    assert "persona.alta" in capsys.readouterr().out


def test_beacon_test_without_beacon(config_file, capsys):
    assert run(config_file, "baliza", "probar") == 1
    assert "No hay baliza" in capsys.readouterr().err


def test_config_errors_are_readable(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "no-existe.yaml"), "personal", "listar"]) == 2
    bad = tmp_path / "malo.yaml"
    bad.write_text("hospital_id: h\nunit_id: u\nunit_name: U\nrooms: []\n", encoding="utf-8")
    assert main(["--config", str(bad), "personal", "listar"]) == 2
    err = capsys.readouterr().err
    assert "No existe" in err and "rooms" in err


def test_audit_view_uses_short_ids(config_file, config, capsys):
    run(config_file, "personal", "agregar", "--nombre", "Ana Pérez", pin=GOOD_PIN)
    run(config_file, "estacion", "registrar", "--nombre", "Estación")
    capsys.readouterr()
    assert run(config_file, "auditoria", "ver") == 0
    out = capsys.readouterr().out
    assert "HORA LOCAL" in out
    assert not any(len(word) == 36 and word.count("-") == 4 for word in out.split())


def test_short_ids():
    text = ("estacion:96303318-54d4-4e58-8722-5b6c0ff0f84d, "
            "evento=143ecf61-ba37-4f59-839f-577b8ee1199f")
    assert short_ids(text) == "estacion:96303318, evento=143ecf61"


def test_list_and_forget_nodes(config_file, config, capsys):
    conn = connect(config.database)
    CoverageTracker(conn, config.rooms).record_heartbeat(Heartbeat(
        hospital_id="hospital-demo", unit_id="salud-mental", node_id="nodo-sim",
        sent_at="2026-12-17T04:00:00Z", interval_s=5, software_version="simulador", uptime_s=1,
        cameras=(CameraStatus(camera_id="cam-sim-sala-1", room_id="sala-1",
                              state=CameraState.ONLINE, fps=10),),
    ))
    conn.close()
    assert run(config_file, "nodo", "listar") == 0
    assert "nodo-sim" in capsys.readouterr().out
    assert run(config_file, "nodo", "olvidar", "nodo-sim") == 0
    assert run(config_file, "nodo", "listar") == 0
    assert "Ningún nodo" in capsys.readouterr().out
    assert run(config_file, "nodo", "olvidar", "nodo-sim") == 1
