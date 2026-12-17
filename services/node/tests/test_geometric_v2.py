import pytest

from vigia_node.config import CriterionConfig
from vigia_node.criteria import GeometricFallCriterionV2, build_criterion
from vigia_node.detection import Person


def p(ratio: float, score: float = 0.8, track_id: int | None = 1) -> Person:
    """Persona con una proporción ancho/alto dada."""
    height = 0.3
    bbox = (0.1, 0.1, 0.1 + ratio * height, 0.1 + height)
    return Person(bbox=bbox, score=score, track_id=track_id)


def run(criterion, frames, fps=10.0):
    """Devuelve los instantes en que el criterio alertó."""
    alerts = []
    for i, persons in enumerate(frames):
        t = i / fps
        if criterion.update(persons, t):
            alerts.append(round(t, 2))
    return alerts


@pytest.fixture
def config() -> CriterionConfig:
    return CriterionConfig(name="geometric-v2")


def test_factory_builds_v2(config):
    assert isinstance(build_criterion(config), GeometricFallCriterionV2)


def test_clip_rgb_fall_02_as_seen_by_the_detector(config):
    """Secuencia real medida con diagnostico_clip.py (umbral del detector 0,25)."""
    standing = [[p(0.33)]] * 14
    falling = [[p(r)] for r in (0.34, 0.35, 0.36, 0.37, 0.40, 0.42, 0.46, 0.52, 0.61, 0.69)]
    lost = [[]] * 7
    lying = [[p(3.04, 0.41, 6)], [p(3.05, 0.48, 6)], [p(3.04, 0.51, 6)], [p(3.04, 0.44, 6)]]
    lying += [[p(3.07, 0.32, 6)], []]
    # El v1 no alertaba: solo 0,4 s visible en el suelo y con cortes.
    assert run(GeometricFallCriterionV2(config), standing + falling + lost + lying) == [3.4]


def test_short_detector_gap_does_not_reset_episode(config):
    # Horizontal 0,5-0,6 s, perdido 0,7-0,9 s, de nuevo visible a 1,0 s: un solo episodio.
    frames = [[p(0.3)]] * 5 + [[p(2.0)]] * 2 + [[]] * 3 + [[p(2.0)]] * 3
    assert run(GeometricFallCriterionV2(config), frames) == [1.0]


def test_long_gap_ends_episode(config):
    cfg = config.model_copy(update={"confirm_after_transition_s": 0.5})
    frames = [[p(0.3)]] * 5 + [[p(2.0)]] * 3 + [[]] * 15 + [[p(2.0)]] * 3
    assert run(GeometricFallCriterionV2(cfg), frames) == []


def test_lying_without_transition_needs_more_time(config):
    # Alguien que ya estaba acostado al empezar (p. ej., en una cama): 1,5 s.
    assert run(GeometricFallCriterionV2(config), [[p(2.5)]] * 20) == [1.5]


def test_brief_lying_without_transition_does_not_alert(config):
    frames = [[p(2.5)]] * 10 + [[p(0.3)]] * 20
    assert run(GeometricFallCriterionV2(config), frames) == []


def test_slow_lying_down_through_sitting_is_not_a_transition(config):
    # De pie, sentado 3 s (proporción 0,8) y luego acostado 1 s: sin alerta.
    frames = [[p(0.3)]] * 5 + [[p(0.8)]] * 30 + [[p(2.5)]] * 10
    assert run(GeometricFallCriterionV2(config), frames) == []


def test_standing_staff_does_not_cancel_episode(config):
    staff = p(0.3, track_id=9)
    frames = [[p(0.3)]] * 5 + [[p(2.5), staff]] * 5
    assert run(GeometricFallCriterionV2(config), frames) == [0.8]


def test_one_alert_per_episode(config):
    frames = [[p(0.3)]] * 5 + [[p(2.5)]] * 600  # 60 s en el suelo
    assert len(run(GeometricFallCriterionV2(config), frames)) == 1


def test_min_score_filters_weak_detections(config):
    cfg = config.model_copy(update={"min_score": 0.5})
    frames = [[p(0.3)]] * 5 + [[p(2.5, score=0.3)]] * 30
    assert run(GeometricFallCriterionV2(cfg), frames) == []


def test_rejects_upright_above_horizontal_threshold():
    with pytest.raises(ValueError):
        CriterionConfig(name="geometric-v2", upright_aspect_ratio=1.2)
