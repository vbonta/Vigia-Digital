from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from vigia_common import (
    BBox,
    CameraState,
    CameraStatus,
    DetectionEvent,
    EventType,
    Heartbeat,
    topics,
    utcnow,
)


def make_event(**overrides):
    data = {
        "type": EventType.FALL,
        "hospital_id": "hospital-demo",
        "unit_id": "salud-mental",
        "node_id": "nodo-01",
        "camera_id": "cam-sala-3",
        "room_id": "sala-3",
        "occurred_at": utcnow(),
        "confidence": 0.91,
        "detector": "yolo26n-pose",
        "criterion": "geometric-v1",
    }
    data.update(overrides)
    return DetectionEvent(**data)


class TestDetectionEvent:
    def test_json_round_trip(self):
        event = make_event(bbox=BBox(x1=0.1, y1=0.5, x2=0.6, y2=0.8), track_id=4)
        restored = DetectionEvent.model_validate_json(event.model_dump_json())
        assert restored == event

    def test_converts_time_to_utc(self):
        santiago = timezone(timedelta(hours=-3))
        event = make_event(occurred_at=datetime(2026, 12, 17, 3, 0, tzinfo=santiago))
        assert event.occurred_at.utcoffset() == timedelta(0)
        assert event.occurred_at.hour == 6

    def test_rejects_time_without_zone(self):
        with pytest.raises(ValidationError):
            make_event(occurred_at=datetime(2026, 12, 17, 3, 0))

    def test_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            make_event(patient_name="Juan")

    @pytest.mark.parametrize("bad", ["Sala 3", "sala/3", "sala+", "#", "", "-sala"])
    def test_rejects_unsafe_ids(self, bad):
        with pytest.raises(ValidationError):
            make_event(room_id=bad)

    def test_rejects_confidence_out_of_range(self):
        with pytest.raises(ValidationError):
            make_event(confidence=1.5)

    def test_is_immutable(self):
        event = make_event()
        with pytest.raises(ValidationError):
            event.confidence = 0.1


class TestBBox:
    def test_aspect_ratio(self):
        box = BBox(x1=0.0, y1=0.0, x2=0.6, y2=0.3)
        assert box.aspect_ratio == pytest.approx(2.0)

    def test_rejects_inverted_box(self):
        with pytest.raises(ValidationError):
            BBox(x1=0.5, y1=0.1, x2=0.4, y2=0.3)


class TestHeartbeat:
    def test_round_trip_with_cameras(self):
        beat = Heartbeat(
            hospital_id="hospital-demo",
            unit_id="salud-mental",
            node_id="nodo-01",
            sent_at=utcnow(),
            interval_s=5,
            software_version="0.1.0",
            uptime_s=12.5,
            cameras=(
                CameraStatus(
                    camera_id="cam-sala-3", room_id="sala-3", state=CameraState.ONLINE, fps=9.5
                ),
                CameraStatus(
                    camera_id="cam-sala-4", room_id="sala-4", state=CameraState.OFFLINE, fps=0
                ),
            ),
        )
        assert Heartbeat.model_validate_json(beat.model_dump_json()) == beat


class TestTopics:
    def test_node_topics(self):
        assert (
            topics.node_events("hospital-demo", "salud-mental", "nodo-01")
            == "vigia/v1/hospital-demo/salud-mental/node/nodo-01/events"
        )
        assert topics.node_heartbeat("h", "u", "n").endswith("/node/n/heartbeat")

    def test_unit_subscription_uses_single_level_wildcard(self):
        assert topics.unit_events_subscription("h", "u") == "vigia/v1/h/u/node/+/events"

    @pytest.mark.parametrize("bad", ["#", "a/b", "+", "Nodo"])
    def test_rejects_wildcard_injection(self, bad):
        with pytest.raises(ValueError):
            topics.node_events("h", "u", bad)
