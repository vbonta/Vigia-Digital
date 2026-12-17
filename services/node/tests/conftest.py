import pytest

from vigia_node.config import CameraConfig, CriterionConfig, NodeConfig


@pytest.fixture
def criterion_config() -> CriterionConfig:
    return CriterionConfig(
        min_aspect_ratio=1.0,
        exit_aspect_ratio=0.9,
        min_duration_s=0.5,
        cooldown_s=30,
        track_ttl_s=3,
    )


@pytest.fixture
def node_config(tmp_path) -> NodeConfig:
    return NodeConfig(
        hospital_id="hospital-demo",
        unit_id="salud-mental",
        node_id="nodo-01",
        spool_dir=tmp_path / "spool",
        cameras=[CameraConfig(id="cam-prueba", room_id="sala-prueba", source="video.avi")],
    )
