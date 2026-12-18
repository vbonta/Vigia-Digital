import base64
import importlib.util
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.serialization import pkcs12

TOOL = Path(__file__).parents[1] / "crear_firma_android.py"
spec = importlib.util.spec_from_file_location("crear_firma_android", TOOL)
firma = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = firma  # lo necesita @dataclass
spec.loader.exec_module(firma)


def test_crea_la_clave_y_sus_archivos(tmp_path):
    created = firma.create(tmp_path / "clave")
    password = created.password_file.read_text()
    data = created.keystore.read_bytes()
    assert created.base64_file.read_bytes() == base64.b64encode(data)
    loaded = pkcs12.load_pkcs12(data, password.encode())
    assert loaded.key is not None
    assert loaded.key.key_size == 3072
    assert loaded.cert.friendly_name == b"vigia"
    cert = loaded.cert.certificate
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days > 365 * 25
    assert created.fingerprint == firma.fingerprint(cert)
    assert len(password) >= 30


def test_contrasena_equivocada_no_abre(tmp_path):
    created = firma.create(tmp_path)
    with pytest.raises(ValueError):
        pkcs12.load_pkcs12(created.keystore.read_bytes(), b"otra")


def test_no_reemplaza_sin_permiso(tmp_path):
    first = firma.create(tmp_path)
    with pytest.raises(FileExistsError):
        firma.create(tmp_path)
    second = firma.create(tmp_path, replace=True)
    assert second.fingerprint != first.fingerprint


def test_no_deja_la_clave_dentro_del_repositorio():
    with pytest.raises(ValueError, match="dentro del repositorio"):
        firma.create(firma.REPO / "apps" / "android")


def test_main_explica_los_secretos(tmp_path, capsys):
    assert firma.main(["--carpeta", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "ANDROID_FIRMA_BASE64" in out and "ANDROID_FIRMA_CLAVE" in out
    assert "Set-Clipboard" in out
    assert firma.main(["--carpeta", str(tmp_path)]) == 1
