import json

from vigia_common import DetectionEvent, EventType, Heartbeat, utcnow
from vigia_node.publisher import EventPublisher, Spool


class FakeTransport:
    def __init__(self, connected: bool = True) -> None:
        self.connected = connected
        self.sent: list[tuple[str, str]] = []
        self.qos: list[int] = []
        self.on_connected = None

    def start(self, on_connected) -> None:
        self.on_connected = on_connected

    def stop(self) -> None:
        pass

    def is_connected(self) -> bool:
        return self.connected

    def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        if not self.connected:
            return False
        self.sent.append((topic, payload))
        self.qos.append(qos)
        return True

    def reconnect(self) -> None:
        self.connected = True
        self.on_connected()


def event(n: int = 0) -> DetectionEvent:
    return DetectionEvent(
        type=EventType.FALL,
        hospital_id="hospital-demo",
        unit_id="salud-mental",
        node_id="nodo-01",
        camera_id="cam-sala-3",
        room_id="sala-3",
        occurred_at=utcnow(),
        confidence=0.8,
        track_id=n,
        detector="yolo26n-pose",
        criterion="geometric-v1",
    )


def make(tmp_path, connected=True):
    transport = FakeTransport(connected)
    publisher = EventPublisher(transport, Spool(tmp_path))
    publisher.start()
    return transport, publisher


def test_publishes_directly_when_connected(tmp_path):
    transport, publisher = make(tmp_path)
    publisher.publish_event(event())
    assert len(transport.sent) == 1
    topic, payload = transport.sent[0]
    assert topic == "vigia/v1/hospital-demo/salud-mental/node/nodo-01/events"
    assert DetectionEvent.model_validate_json(payload).type is EventType.FALL


def test_spools_when_offline_and_flushes_in_order(tmp_path):
    transport, publisher = make(tmp_path, connected=False)
    for n in range(3):
        publisher.publish_event(event(n))
    assert transport.sent == []

    transport.reconnect()
    track_ids = [json.loads(p)["track_id"] for _, p in transport.sent]
    assert track_ids == [0, 1, 2]
    assert len(Spool(tmp_path)) == 0


def test_spool_survives_restart(tmp_path):
    _, publisher = make(tmp_path, connected=False)
    publisher.publish_event(event(5))

    transport, _ = make(tmp_path, connected=False)  # "reinicio" del nodo
    transport.reconnect()
    assert [json.loads(p)["track_id"] for _, p in transport.sent] == [5]


def test_new_event_waits_behind_spooled_ones(tmp_path):
    transport, publisher = make(tmp_path, connected=False)
    publisher.publish_event(event(1))
    transport.connected = True  # vuelve la conexión, aún sin vaciar la cola
    publisher.publish_event(event(2))
    assert [json.loads(p)["track_id"] for _, p in transport.sent] == [1, 2]


def test_heartbeat_is_not_spooled(tmp_path):
    transport, publisher = make(tmp_path, connected=False)
    beat = Heartbeat(
        hospital_id="hospital-demo",
        unit_id="salud-mental",
        node_id="nodo-01",
        sent_at=utcnow(),
        interval_s=5,
        software_version="0.1.0",
        uptime_s=1,
    )
    publisher.publish_heartbeat(beat)
    transport.reconnect()
    assert transport.sent == []


def test_spool_drops_oldest_when_full(tmp_path):
    spool = Spool(tmp_path, max_entries=3)
    for n in range(5):
        spool.append("t", str(n))
    sent = []
    spool.drain(lambda topic, payload: sent.append(payload) or True)
    assert sent == ["2", "3", "4"]


def test_events_use_qos1_and_heartbeats_qos0(tmp_path):
    transport, publisher = make(tmp_path)
    publisher.publish_event(event())
    publisher.publish_heartbeat(
        Heartbeat(
            hospital_id="hospital-demo", unit_id="salud-mental", node_id="nodo-01",
            sent_at=utcnow(), interval_s=5, software_version="0.1.0", uptime_s=1,
        )
    )
    assert transport.qos == [1, 0]
