import pytest
from pydantic import ValidationError

from vigia_node.config import CriterionConfig, expand_env, load_config, redact_url

CONFIG = """
hospital_id: hospital-demo
unit_id: salud-mental
node_id: nodo-01
cameras:
  - id: cam-sala-3
    room_id: sala-3
    source: rtsp://vigia:${CAM_PASS}@192.168.10.21:554/stream
"""


def test_loads_and_expands_secrets(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    config = load_config(path, environ={"CAM_PASS": "s3creta"})
    camera = config.cameras[0]
    assert camera.source == "rtsp://vigia:s3creta@192.168.10.21:554/stream"
    assert camera.is_stream
    assert "s3creta" not in camera.safe_source


def test_missing_secret_fails_with_variable_name(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    with pytest.raises(ValueError, match="CAM_PASS"):
        load_config(path, environ={})


def test_rejects_duplicate_cameras(tmp_path):
    path = tmp_path / "config.yaml"
    duplicated = CONFIG + "  - id: cam-sala-3\n    room_id: sala-4\n    source: video.mp4\n"
    path.write_text(duplicated, encoding="utf-8")
    with pytest.raises(ValidationError, match="repetidas"):
        load_config(path, environ={"CAM_PASS": "x"})


def test_rejects_unknown_keys(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG + "unknown_key: 1\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(path, environ={"CAM_PASS": "x"})


def test_rejects_inverted_hysteresis():
    with pytest.raises(ValidationError):
        CriterionConfig(min_aspect_ratio=1.0, exit_aspect_ratio=1.2)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("rtsp://user:pass@10.0.0.5:554/s", "rtsp://***@10.0.0.5:554/s"),
        ("rtsp://10.0.0.5/s", "rtsp://10.0.0.5/s"),
        ("./videos/prueba.mp4", "./videos/prueba.mp4"),
    ],
)
def test_redact_url(url, expected):
    assert redact_url(url) == expected


def test_expand_env_leaves_plain_text():
    assert expand_env("video.mp4", environ={}) == "video.mp4"


def test_loads_config_saved_with_bom(tmp_path):
    # El Bloc de notas y PowerShell 5 guardan UTF-8 con BOM.
    path = tmp_path / "config.yaml"
    text = "hospital_id: casa\nunit_id: prueba\nnode_id: nodo-01\ncameras:\n"
    text += "  - id: webcam\n    room_id: pieza\n    source: webcam:0\n"
    path.write_text(text, encoding="utf-8-sig")
    assert load_config(path).cameras[0].capture_target == 0


def test_mqtt_password_comes_from_environment(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "hospital_id: casa\nunit_id: prueba\nnode_id: nodo-01\n"
        "mqtt:\n  username: nodo-01\n  password: ${CLAVE_MQTT}\n"
        "cameras:\n  - id: webcam\n    room_id: pieza\n    source: webcam:0\n",
        encoding="utf-8",
    )
    config = load_config(path, environ={"CLAVE_MQTT": "secreta"})
    assert config.mqtt.password == "secreta"
