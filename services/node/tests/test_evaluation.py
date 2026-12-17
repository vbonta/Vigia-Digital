from pathlib import Path

import pytest

from vigia_node.config import CriterionConfig
from vigia_node.detection import Person
from vigia_node.evaluation import (
    THESIS_BASELINE,
    ClipResult,
    Summary,
    alert_times,
    explain_v2,
    label_from_name,
    load_frames,
    save_frames,
    summarize,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("rgb-fall-02-cam0.mp4", True),
        ("rgb-adl-14-cam0.mp4", False),
        ("fall-01.mp4", True),
        ("video.mp4", None),
    ],
)
def test_label_from_name(name, expected):
    assert label_from_name(Path(name)) is expected


def test_cache_round_trip(tmp_path):
    frames = [
        (0.0, [Person(bbox=(0.1, 0.2, 0.3, 0.9), score=0.88, track_id=1)]),
        (0.1, []),
        (0.2, [Person(bbox=(0.1, 0.6, 0.8, 0.8), score=0.41, track_id=None)]),
    ]
    path = tmp_path / "cache" / "clip.json"
    save_frames(path, frames, frame_aspect=1.0)
    assert load_frames(path) == frames


def test_cache_keeps_frame_aspect_and_reads_old_format(tmp_path):
    lying = Person(bbox=(0.1, 0.6, 0.7, 0.8), score=0.5, track_id=None, frame_aspect=16 / 9)
    path = tmp_path / "nueva.json"
    save_frames(path, [(0.0, [lying])], frame_aspect=16 / 9)
    assert load_frames(path)[0][1][0].aspect_ratio == pytest.approx(lying.aspect_ratio)

    old = tmp_path / "antigua.json"  # primera versión: lista sin formato de imagen
    old.write_text("[[0.0, [[0.1, 0.6, 0.7, 0.8, 0.5, null]]]]", encoding="utf-8")
    with pytest.raises(ValueError):
        load_frames(old)
    assert load_frames(old, frame_aspect=4 / 3)[0][1][0].aspect_ratio == pytest.approx(4.0)


def test_alert_times_runs_selected_criterion():
    standing = Person(bbox=(0.1, 0.1, 0.2, 0.5), score=0.9, track_id=1)
    lying = Person(bbox=(0.1, 0.6, 0.7, 0.8), score=0.9, track_id=2)
    frames = [(i / 10, [standing]) for i in range(5)] + [(0.5 + i / 10, [lying]) for i in range(6)]
    assert alert_times(frames, CriterionConfig(name="geometric-v2")) == [pytest.approx(0.7)]
    assert alert_times(frames, CriterionConfig(name="geometric-v1")) == [pytest.approx(1.0)]


def test_thesis_baseline_metrics_match_reported_values():
    baseline = Summary(**THESIS_BASELINE)
    assert baseline.sensitivity == pytest.approx(0.867, abs=1e-3)
    assert baseline.f1 == pytest.approx(0.83, abs=5e-3)


def test_summarize_counts_clips_not_alerts():
    results = [
        ClipResult("rgb-fall-01", True, (2.0, 40.0), 50),  # dos alertas, cuenta una vez
        ClipResult("rgb-fall-02", True, (), 4),
        ClipResult("rgb-adl-01", False, (1.0,), 5),
        ClipResult("rgb-adl-02", False, (), 5),
    ]
    summary = summarize(results)
    assert (summary.falls_detected, summary.falls_total) == (1, 2)
    assert (summary.false_alarms, summary.adl_total) == (1, 2)
    assert summary.precision == pytest.approx(0.5)


STANDING_PERSON = Person(bbox=(0.1, 0.1, 0.2, 0.5), score=0.9, track_id=None)
LYING_PERSON = Person(bbox=(0.1, 0.6, 0.7, 0.8), score=0.9, track_id=None)
V2 = CriterionConfig(name="geometric-v2")


def clip(*segments: tuple[int, Person | None]) -> list:
    """Clip a 10 cuadros/s a partir de tramos (cuadros, persona o None)."""
    frames, t = [], 0
    for count, person in segments:
        for _ in range(count):
            frames.append((t / 10, [person] if person else []))
            t += 1
    return frames


def test_explain_alert():
    explanation = explain_v2(clip((5, STANDING_PERSON), (5, LYING_PERSON)), V2)
    assert explanation.cause == "alerta"
    assert "con transición" in explanation.text


def test_explain_never_horizontal():
    explanation = explain_v2(clip((20, STANDING_PERSON)), V2)
    assert explanation.cause == "nunca_horizontal"
    assert "0.25" in explanation.text  # proporción máxima vista


def test_explain_clip_ends_before_confirming():
    # Visible en el suelo sin transición, pero el clip termina 1 s después.
    explanation = explain_v2(clip((20, None), (10, LYING_PERSON)), V2)
    assert explanation.cause == "clip_corto"


def test_explain_episode_interrupted():
    # En el suelo 0,5 s sin transición y luego de pie el resto del clip (largo).
    explanation = explain_v2(clip((20, None), (5, LYING_PERSON), (40, STANDING_PERSON)), V2)
    assert explanation.cause == "interrumpido"
