import json
from pathlib import Path

from central_support import FakeIdentityProvider

from vigia_central import cli

EXAMPLE = Path(__file__).parents[1] / "config.example.yaml"


def test_sin_config(capsys, monkeypatch):
    monkeypatch.delenv(cli.ENV_CONFIG, raising=False)
    assert cli.main(["comprobar"]) == 2
    assert "Falta --config" in capsys.readouterr().err


def test_config_inexistente(capsys, tmp_path):
    assert cli.main(["--config", str(tmp_path / "no.yaml"), "comprobar"]) == 2
    assert "config.example.yaml" in capsys.readouterr().err


def test_config_con_errores(capsys, tmp_path):
    bad = tmp_path / "config.yaml"
    bad.write_text("hospital_id: Hospital Con Espacios\nhospital_name: x\nunits: []\n",
                   encoding="utf-8")
    assert cli.main(["--config", str(bad), "comprobar"]) == 2
    err = capsys.readouterr().err
    assert "hospital_id" in err
    assert "units" in err


def test_configuracion_validada(capsys):
    assert cli.main(["--config", str(EXAMPLE), "configuracion"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["oidc"]["audience"] == "vigia-api"


def test_comprobar_con_keycloak(capsys, monkeypatch):
    idp = FakeIdentityProvider()
    monkeypatch.setattr(cli, "fetch_jwks", lambda url: idp.jwks)
    assert cli.main(["--config", str(EXAMPLE), "comprobar"]) == 0
    out = capsys.readouterr().out
    assert "kid=clave-1" in out
    assert "Todo en orden" in out


def test_comprobar_sin_keycloak(capsys, monkeypatch):
    idp = FakeIdentityProvider()
    idp.down = True
    monkeypatch.setattr(cli, "fetch_jwks", lambda url: idp.jwks)
    assert cli.main(["--config", str(EXAMPLE), "comprobar"]) == 1
    assert "docker compose" in capsys.readouterr().err
