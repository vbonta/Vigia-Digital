import json
from pathlib import Path

import pytest
from central_support import FakeConnection, FakeIdentityProvider

from vigia_central import cli
from vigia_central.db import Database
from vigia_central.store import RosterStore

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "config.example.yaml"
DEMO = ROOT / "planilla-demo.yaml"


@pytest.fixture(autouse=True)
def db_password(monkeypatch):
    monkeypatch.setenv("CENTRAL_DB_PASSWORD", "clave-de-prueba")


def run(*argv, store_factory=None, jwks=None):
    idp = FakeIdentityProvider()
    return cli.main(
        ["--config", str(EXAMPLE), *argv],
        store_factory=store_factory or (lambda config: RosterStore(
            Database(lambda: FakeConnection(fail=True)), config.tz)),
        jwks_fetcher=jwks or (lambda url: idp.jwks),
    )


@pytest.fixture
def real_store(database):
    return lambda config: RosterStore(database, config.tz)


def test_sin_config(capsys, monkeypatch):
    monkeypatch.delenv(cli.ENV_CONFIG, raising=False)
    assert cli.main(["comprobar"]) == 2
    assert "Falta --config" in capsys.readouterr().err


def test_config_inexistente(capsys, tmp_path):
    assert cli.main(["--config", str(tmp_path / "no.yaml"), "comprobar"]) == 2
    assert "config.example.yaml" in capsys.readouterr().err


def test_config_con_errores(capsys, tmp_path):
    bad = tmp_path / "config.yaml"
    bad.write_text("hospital_id: Hospital Con Espacios\nhospital_name: x\nunits: []\n"
                   "database: {password: x}\n", encoding="utf-8")
    assert cli.main(["--config", str(bad), "comprobar"]) == 2
    err = capsys.readouterr().err
    assert "hospital_id" in err
    assert "units" in err


def test_falta_la_clave_de_la_base(capsys, monkeypatch):
    monkeypatch.delenv("CENTRAL_DB_PASSWORD")
    assert cli.main(["--config", str(EXAMPLE), "comprobar"]) == 2
    assert "CENTRAL_DB_PASSWORD" in capsys.readouterr().err


def test_configuracion_sin_mostrar_la_clave(capsys):
    assert run("configuracion") == 0
    out = capsys.readouterr().out
    shown = json.loads(out)
    assert shown["oidc"]["audience"] == "vigia-api"
    assert "clave-de-prueba" not in out


def test_comprobar_sin_base(capsys):
    assert run("comprobar") == 1
    captured = capsys.readouterr()
    assert "kid=clave-1" in captured.out
    assert "No se pudo usar la base vigia_central" in captured.err


def test_comprobar_sin_keycloak(capsys, real_store):
    idp = FakeIdentityProvider()
    idp.down = True
    assert run("comprobar", store_factory=real_store, jwks=lambda url: idp.jwks) == 1
    captured = capsys.readouterr()
    assert "docker compose" in captured.err
    assert "Migraciones:       al día" in captured.out


def test_comprobar_todo_en_orden(capsys, real_store):
    assert run("comprobar", store_factory=real_store) == 0
    assert "Todo en orden" in capsys.readouterr().out


def test_comprobar_avisa_si_la_app_no_esta_permitida(capsys, tmp_path, real_store):
    old = tmp_path / "config.yaml"
    text = EXAMPLE.read_text(encoding="utf-8")
    assert "clients: [vigia-panel, vigia-app]" in text
    old.write_text(text.replace("clients: [vigia-panel, vigia-app]", "clients: [vigia-panel]"),
                   encoding="utf-8")
    idp = FakeIdentityProvider()
    assert cli.main(["--config", str(old), "comprobar"], store_factory=real_store,
                    jwks_fetcher=lambda url: idp.jwks) == 0
    out = capsys.readouterr().out
    assert "Aviso: la app del celular (vigia-app) no está en oidc.clients" in out


def test_comprobar_sin_aviso_con_el_ejemplo(capsys, real_store):
    assert run("comprobar", store_factory=real_store) == 0
    assert "Aviso" not in capsys.readouterr().out


def test_migrar_y_estado(capsys, real_store):
    assert run("base", "migrar", store_factory=real_store) == 0
    assert "al día" in capsys.readouterr().out
    assert run("base", "estado", store_factory=real_store) == 0


def test_cargar_planilla_y_consultar(capsys, real_store):
    assert run("planilla", "cargar", str(DEMO), store_factory=real_store) == 0
    out = capsys.readouterr().out
    assert "2 tipos de turno, 1 patrones, 4 equipos, 17 personas" in out
    assert "Nuevas: ana-torres" in out

    assert run("planilla", "turno", "--en", "2026-12-17 20:05", store_factory=real_store) == 0
    out = capsys.readouterr().out
    assert "De turno: Noche (17-12 20:00 a 18-12 08:00) · Equipo D" in out
    assert "En entrega: Largo (17-12 08:00 a 17-12 20:00) · Equipo A" in out
    assert "Marta Vidal [jefatura]" in out
    assert "Próximo cambio: 17-12 20:15" in out

    assert run("planilla", "calendario", "--desde", "2026-12-17", "--dias", "2",
               store_factory=real_store) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 4
    assert "Equipo A" in lines[0]

    assert run("auditoria", "verificar", store_factory=real_store) == 0
    assert "Cadena intacta: 1 entradas" in capsys.readouterr().out
    assert run("auditoria", "ver", store_factory=real_store) == 0
    assert "planilla.cargada" in capsys.readouterr().out


def test_planilla_con_errores(capsys, tmp_path, real_store):
    bad = tmp_path / "planilla.yaml"
    bad.write_text("unidad: salud-mental\nturnos: []\npatrones: []\ncolor: rojo\n",
                   encoding="utf-8")
    assert run("planilla", "cargar", str(bad), store_factory=real_store) == 1
    err = capsys.readouterr().err
    assert "turnos" in err and "color" in err


def test_planilla_de_una_unidad_que_no_esta(capsys, tmp_path, real_store):
    text = DEMO.read_text(encoding="utf-8").replace("unidad: salud-mental", "unidad: urgencia")
    other = tmp_path / "planilla.yaml"
    other.write_text(text, encoding="utf-8")
    assert run("planilla", "cargar", str(other), store_factory=real_store) == 1
    assert "no está en config.yaml" in capsys.readouterr().err


def test_hora_mal_escrita(capsys, real_store):
    assert run("planilla", "turno", "--en", "mañana", store_factory=real_store) == 1
    assert "2026-12-18 03:00" in capsys.readouterr().err


def test_sin_migrar_no_arranca(capsys, tmp_path):
    from vigia_central.db import Database as Db

    class Empty(FakeConnection):
        def execute(self, query, params=None):
            class C:
                def fetchone(self):
                    return {"ok": False}

                def fetchall(self):
                    return []
            return C()

    factory = lambda config: RosterStore(Db(lambda: Empty()), config.tz)  # noqa: E731
    assert run("planilla", "turno", store_factory=factory) == 1
    assert "base migrar" in capsys.readouterr().err
