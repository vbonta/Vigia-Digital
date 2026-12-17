import pytest
from node_support import LYING, STANDING, person

from vigia_common import EventType
from vigia_node.criteria import GeometricFallCriterion


def run(criterion, frames, fps=10.0):
    """Pasa una secuencia de listas de personas, a `fps` cuadros por segundo."""
    decisions = []
    for i, persons in enumerate(frames):
        decisions += criterion.update(persons, i / fps)
    return decisions


def test_standing_person_never_alerts(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    assert run(criterion, [[person(*STANDING)]] * 50) == []


def test_alerts_after_minimum_duration(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*STANDING)]] * 5 + [[person(*LYING)]] * 10
    decisions = run(criterion, frames)
    assert len(decisions) == 1
    decision = decisions[0]
    assert decision.type is EventType.FALL
    assert decision.started_at == pytest.approx(0.5)  # el cuadro 5, a 10 cuadros/s


def test_brief_horizontal_does_not_alert(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*LYING)]] * 3 + [[person(*STANDING)]] * 20  # 0,3 s horizontal
    assert run(criterion, frames) == []


def test_hysteresis_ignores_flicker_near_threshold(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    # Oscila entre 1,05 y 0,95: nunca baja de 0,9, así que sigue horizontal.
    flicker = [[person(0.21, 0.2)], [person(0.19, 0.2)]] * 5
    assert len(run(criterion, flicker)) == 1


def test_cooldown_prevents_duplicate_alerts(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*LYING)]] * 100  # 10 s en el suelo
    assert len(run(criterion, frames)) == 1


def test_track_id_switch_does_not_duplicate_alert(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*LYING, track_id=1)]] * 8 + [[person(*LYING, track_id=7)]] * 10
    assert len(run(criterion, frames)) == 1


def test_alerts_again_after_cooldown(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    first = [[person(*LYING)]] * 10
    recover = [[person(*STANDING)]] * 300  # 30 s de pie
    second = [[person(*LYING)]] * 10
    assert len(run(criterion, first + recover + second)) == 2


def test_works_without_tracker_ids(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*LYING, track_id=None)]] * 10
    assert len(run(criterion, frames)) == 1


def test_confidence_is_mean_detector_score(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    frames = [[person(*LYING, score=0.6)]] * 3 + [[person(*LYING, score=0.9)]] * 3
    (decision,) = run(criterion, frames)
    assert decision.confidence == pytest.approx(0.75)


def test_forgets_people_who_leave(criterion_config):
    criterion = GeometricFallCriterion(criterion_config)
    run(criterion, [[person(*LYING, track_id=3)]] * 2)
    criterion.update([], 10.0)
    assert criterion._tracks == {}
