import pytest

from vigia_node.config import CriterionConfig
from vigia_node.criteria import GeometricFallCriterionV2, build_criterion
from vigia_node.detection import Person


def p(
    ratio: float, score: float = 0.8, track_id: int | None = 1, frame_aspect: float = 1.0
) -> Person:
    """Persona con una proporción ancho/alto dada, en coordenadas normalizadas."""
    height = 0.3
    bbox = (0.1, 0.1, 0.1 + ratio * height, 0.1 + height)
    return Person(bbox=bbox, score=score, track_id=track_id, frame_aspect=frame_aspect)


def u(ratio: float, score: float = 0.8, track_id: int | None = 1) -> Person:
    """Persona medida en UR Fall (640×480): proporción normalizada, imagen 4:3."""
    return p(ratio, score, track_id, frame_aspect=4 / 3)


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


# Secuencia real de rgb-fall-02 medida con diagnostico_clip.py (modelo de pose, umbral 0,25):
# de pie, inclinándose, perdida 0,7 s durante la caída y de nuevo visible en el suelo.
RGB_FALL_02 = (
    [[u(0.33)]] * 14
    + [[u(r)] for r in (0.34, 0.35, 0.36, 0.37, 0.40, 0.42, 0.46, 0.52, 0.61, 0.69)]
    + [[]] * 7
    + [[u(3.04, 0.41, 6)], [u(3.05, 0.48, 6)], [u(3.04, 0.51, 6)], [u(3.04, 0.44, 6)]]
    + [[u(3.07, 0.32, 6)], []]
)


def test_rgb_fall_02_with_wide_transition_window(config):
    # Con una ventana amplia se reconoce la transición y alerta a los 0,3 s en el suelo.
    # El v1 no alertaba: solo 0,4 s visible en el suelo y con cortes.
    cfg = config.model_copy(
        update={
            "upright_aspect_ratio": 0.8,
            "transition_window_s": 1.5,
            "confirm_after_transition_s": 0.3,
        }
    )
    assert run(GeometricFallCriterionV2(cfg), RGB_FALL_02) == [3.4]


def test_rgb_fall_02_with_defaults_waits_on_the_floor(config):
    # Con los valores por defecto (de pie bajo 0,67, ventana de 1 s), la última vez que se
    # la vio de pie fue 1,1 s antes de verla en el suelo: no cuenta como transición y se
    # exigen 2 s. El clip termina antes, pero en una cámara real la persona sigue en el
    # suelo y la alerta llega a los 2 s.
    assert run(GeometricFallCriterionV2(config), RGB_FALL_02) == []
    still_on_floor = [[u(3.05, 0.45, 6)]] * 20
    assert run(GeometricFallCriterionV2(config), RGB_FALL_02 + still_on_floor) == [5.1]


def test_short_detector_gap_does_not_reset_episode(config):
    # Horizontal 0,5-0,6 s, perdido 0,7-0,9 s, de nuevo visible a 1,0 s: un solo episodio.
    frames = [[p(0.3)]] * 5 + [[p(2.0)]] * 2 + [[]] * 3 + [[p(2.0)]] * 3
    assert run(GeometricFallCriterionV2(config), frames) == [1.0]


def test_long_gap_ends_episode(config):
    cfg = config.model_copy(update={"confirm_after_transition_s": 0.5})
    frames = [[p(0.3)]] * 5 + [[p(2.0)]] * 3 + [[]] * 15 + [[p(2.0)]] * 3
    assert run(GeometricFallCriterionV2(cfg), frames) == []


def test_lying_without_transition_needs_more_time(config):
    # Alguien que ya estaba acostado al empezar (p. ej., en una cama): 2 s.
    assert run(GeometricFallCriterionV2(config), [[p(2.5)]] * 30) == [2.0]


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
    assert run(GeometricFallCriterionV2(config), frames) == [0.7]


def test_one_alert_per_episode(config):
    frames = [[p(0.3)]] * 5 + [[p(2.5)]] * 600  # 60 s en el suelo
    assert len(run(GeometricFallCriterionV2(config), frames)) == 1


def test_min_score_filters_weak_detections(config):
    cfg = config.model_copy(update={"min_score": 0.5})
    frames = [[p(0.3)]] * 5 + [[p(2.5, score=0.3)]] * 30
    assert run(GeometricFallCriterionV2(cfg), frames) == []


def test_rejects_upright_above_horizontal_threshold():
    with pytest.raises(ValueError):
        CriterionConfig(name="geometric-v2", upright_aspect_ratio=1.5)


def test_episode_state_is_visible_while_confirming(config):
    criterion = GeometricFallCriterionV2(config)
    assert criterion.episode is None
    for i, persons in enumerate([[p(0.3)]] * 5 + [[p(2.5)]]):
        criterion.update(persons, i / 10)
    state = criterion.episode
    assert state is not None
    assert state.after_transition and not state.alerted
    assert state.required_s == pytest.approx(0.2)
    criterion.update([], 2.0)  # más de max_gap_s sin nadie horizontal
    assert criterion.episode is None


def test_same_posture_gives_same_ratio_in_4_3_and_16_9():
    # Una persona 1,5 veces más ancha que alta, en píxeles, vista por dos cámaras.
    in_4_3 = Person(bbox=(0.1, 0.5, 0.1 + 0.3 * 1.5 * 3 / 4, 0.8), score=0.9, frame_aspect=4 / 3)
    in_16_9 = Person(bbox=(0.1, 0.5, 0.1 + 0.3 * 1.5 * 9 / 16, 0.8), score=0.9, frame_aspect=16 / 9)
    assert in_4_3.aspect_ratio == pytest.approx(1.5)
    assert in_16_9.aspect_ratio == pytest.approx(1.5)
