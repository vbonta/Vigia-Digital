import asyncio
import json
import uuid

import pytest
from master_support import OTHER_PIN

from vigia_common import CameraState, CameraStatus, DetectionEvent, EventType, Heartbeat
from vigia_master.alerts import AlertConflict, AlertService, AlertStatus, IngestResult
from vigia_master.beacon import BeaconController, HttpRelay
from vigia_master.coverage import CameraView, CoverageTracker, RoomState
from vigia_master.ingest import MessageRouter, Rejected
from vigia_master.staff import Role


def fall(camera="cam-sala-1", room="sala-1", bed="cama-1", type_=EventType.FALL, **extra):
    return DetectionEvent(
        type=type_, hospital_id="hospital-demo", unit_id="salud-mental", node_id="nodo-01",
        camera_id=camera, room_id=room, bed_id=bed, occurred_at="2026-12-17T04:00:00Z",
        confidence=0.6, detector="yolo26n", criterion="geometric-v2", **extra,
    )


def beat(*cameras, node="nodo-01"):
    return Heartbeat(
        hospital_id="hospital-demo", unit_id="salud-mental", node_id=node,
        sent_at="2026-12-17T04:00:00Z", interval_s=5, software_version="0.1.0", uptime_s=10,
        cameras=cameras,
    )


def cam(camera, room, state=CameraState.ONLINE):
    return CameraStatus(camera_id=camera, room_id=room, state=state, fps=10)


@pytest.fixture
def alerts(conn, audit, clock) -> AlertService:
    return AlertService(conn, audit, clock)


@pytest.fixture
def luis(staff):
    return staff.add("Luis Soto", Role.STAFF, OTHER_PIN, actor="cli:prueba")


# --- Alertas --------------------------------------------------------------------------


def test_fall_opens_alert(alerts, audit):
    result, alert = alerts.ingest(fall())
    assert result is IngestResult.NEW_ALERT
    assert alert.status is AlertStatus.OPEN and alert.priority == 1
    assert alerts.has_open(EventType.FALL)
    assert audit.recent(1)[0].action == "alerta.abierta"


def test_duplicate_delivery_is_ignored(alerts):
    event = fall()
    alerts.ingest(event)
    assert alerts.ingest(event) == (IngestResult.DUPLICATE, None)
    assert len(alerts.active()) == 1


def test_repeat_from_same_camera_joins_open_alert(alerts):
    _, first = alerts.ingest(fall())
    result, again = alerts.ingest(fall())
    assert result is IngestResult.REPEAT
    assert again.id == first.id and again.event_count == 2
    assert len(alerts.active()) == 1
    _, other_room = alerts.ingest(fall(camera="cam-sala-2", room="sala-2", bed="cama-2"))
    assert other_room.id != first.id


def test_risk_signal_is_stored_without_alert(alerts):
    assert alerts.ingest(fall(type_=EventType.RISK_SIGNAL)) == (IngestResult.STORED_ONLY, None)
    assert alerts.active() == []


def test_take_then_close(alerts, ana, clock, audit):
    _, alert = alerts.ingest(fall())
    clock.advance(42)
    taken = alerts.take(alert.id, ana, station_id=None)
    assert taken.status is AlertStatus.TAKEN and taken.taken_by_name == "Ana Pérez"
    assert not alerts.has_open(EventType.FALL)  # la baliza se apaga al tomarla
    clock.advance(300)
    closed = alerts.close(alert.id, ana, None, "caida_sin_lesion")
    assert closed.status is AlertStatus.CLOSED and closed.outcome == "caida_sin_lesion"
    assert alerts.active() == []
    took = next(e for e in audit.recent() if e.action == "alerta.tomada")
    assert took.detail["segundos_hasta_tomar"] == 42


def test_second_person_sees_who_took_it(alerts, ana, luis):
    _, alert = alerts.ingest(fall())
    alerts.take(alert.id, ana, None)
    with pytest.raises(AlertConflict, match="Ya la tomó Ana Pérez"):
        alerts.take(alert.id, luis, None)


def test_close_untaken_alert_records_both_actions(alerts, ana, conn):
    _, alert = alerts.ingest(fall())
    closed = alerts.close(alert.id, ana, None, "falsa_alarma")
    assert closed.taken_by == ana.id and closed.closed_by == ana.id
    actions = [row["action"] for row in conn.execute("SELECT action FROM alert_actions")]
    assert actions == ["tomar", "cerrar"]


def test_outcome_must_match_alert_type(alerts, ana):
    _, alert = alerts.ingest(fall())
    with pytest.raises(ValueError, match="Resultado no válido"):
        alerts.close(alert.id, ana, None, "intervenido")
    with pytest.raises(AlertConflict):
        alerts.close(alerts.close(alert.id, ana, None, "falsa_alarma").id, ana, None,
                     "falsa_alarma")


def test_new_alert_after_close(alerts, ana):
    _, first = alerts.ingest(fall())
    alerts.close(first.id, ana, None, "falsa_alarma")
    _, second = alerts.ingest(fall())
    assert second.id != first.id and second.status is AlertStatus.OPEN


def test_closed_since(alerts, ana, clock):
    _, alert = alerts.ingest(fall())
    alerts.close(alert.id, ana, None, "caida_con_lesion")
    assert [a.id for a in alerts.closed_since(clock.now.replace(hour=0))] == [alert.id]
    clock.advance(3600 * 13)
    assert alerts.closed_since(clock.now.replace(hour=clock.now.hour - 12)) == []


# --- Cobertura ------------------------------------------------------------------------


@pytest.fixture
def coverage(conn, config, clock) -> CoverageTracker:
    return CoverageTracker(conn, config.rooms, clock)


def states(coverage):
    return {room.id: room.state for room in coverage.snapshot().rooms}


def test_rooms_without_cameras_are_never_shown_as_watched(coverage):
    assert set(states(coverage).values()) == {RoomState.NO_CAMERA}


def test_heartbeat_gives_coverage(coverage):
    degraded = cam("cam-2", "sala-2", CameraState.DEGRADED)
    coverage.record_heartbeat(beat(cam("cam-1", "sala-1"), degraded))
    assert states(coverage) == {
        "sala-1": RoomState.WATCHED, "sala-2": RoomState.DEGRADED, "sala-3": RoomState.NO_CAMERA,
    }


def test_silent_node_loses_coverage(coverage, clock):
    coverage.record_heartbeat(beat(cam("cam-1", "sala-1")))
    clock.advance(14)
    assert states(coverage)["sala-1"] is RoomState.WATCHED
    clock.advance(2)  # 16 s > 3 latidos de 5 s
    snap = coverage.snapshot()
    assert snap.rooms[0].state is RoomState.NO_COVERAGE
    assert snap.rooms[0].cameras[0].state is CameraView.NODE_DOWN
    assert not snap.nodes[0].alive


def test_partial_room_is_degraded(coverage):
    offline = cam("cam-1b", "sala-1", CameraState.OFFLINE)
    coverage.record_heartbeat(beat(cam("cam-1a", "sala-1"), offline))
    assert states(coverage)["sala-1"] is RoomState.DEGRADED


def test_camera_dropped_from_node_goes_offline(coverage):
    coverage.record_heartbeat(beat(cam("cam-1", "sala-1"), cam("cam-2", "sala-2")))
    coverage.record_heartbeat(beat(cam("cam-1", "sala-1")))
    assert states(coverage)["sala-2"] is RoomState.NO_COVERAGE
    assert coverage.forget_camera("cam-2")
    assert states(coverage)["sala-2"] is RoomState.NO_CAMERA


def test_unknown_rooms_are_reported(coverage):
    coverage.record_heartbeat(beat(cam("cam-9", "sala-99")))
    assert coverage.snapshot().unknown_rooms == ("sala-99",)


def test_signature_ignores_fps(coverage):
    coverage.record_heartbeat(beat(cam("cam-1", "sala-1")))
    first = coverage.snapshot().signature()
    coverage.record_heartbeat(beat(CameraStatus(camera_id="cam-1", room_id="sala-1",
                                                state=CameraState.ONLINE, fps=7.3)))
    assert coverage.snapshot().signature() == first


# --- Baliza ---------------------------------------------------------------------------


class FakeRelay:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[bool] = []
        self.fail = fail

    def set(self, on: bool) -> None:
        self.calls.append(on)
        if self.fail:
            raise OSError("sin respuesta")


def test_beacon_only_sends_changes_until_resend(clock):
    relay, now = FakeRelay(), [0.0]
    beacon = BeaconController(relay, resend_s=30, clock=lambda: now[0])

    async def scenario():
        await beacon.apply(True)
        await beacon.apply(True)
        now[0] = 31
        await beacon.apply(True)
        await beacon.apply(False)

    asyncio.run(scenario())
    assert relay.calls == [True, True, False]
    assert beacon.status().on is False and beacon.status().error is None


def test_beacon_failure_is_visible_and_retried():
    relay = FakeRelay(fail=True)
    beacon = BeaconController(relay, resend_s=30, clock=lambda: 0.0)

    async def scenario():
        await beacon.apply(True)
        await beacon.apply(True)  # con error se reintenta siempre

    asyncio.run(scenario())
    assert relay.calls == [True, True]
    assert beacon.status().error == "La baliza no responde"


def test_beacon_without_relay():
    beacon = BeaconController(None)
    asyncio.run(beacon.apply(True))
    assert beacon.status() == beacon.status().__class__(configured=False, on=True, error=None)


def test_http_relay_moves_credentials_to_header():
    seen = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout):
        seen.append((request.full_url, request.get_header("Authorization"), timeout))
        return Response()

    relay = HttpRelay("http://admin:clave@10.0.0.5/relay/0?turn=on",
                      "http://10.0.0.5/relay/0?turn=off", timeout_s=1.5, opener=opener)
    relay.set(True)
    relay.set(False)
    assert seen[0] == ("http://10.0.0.5/relay/0?turn=on", "Basic YWRtaW46Y2xhdmU=", 1.5)
    assert seen[1] == ("http://10.0.0.5/relay/0?turn=off", None, 1.5)


# --- Mensajes de los nodos ------------------------------------------------------------


@pytest.fixture
def router(config) -> MessageRouter:
    return MessageRouter(config)


TOPIC = "vigia/v1/hospital-demo/salud-mental/node/nodo-01/"


def test_router_accepts_valid_messages(router):
    assert isinstance(router.parse(TOPIC + "events", fall().model_dump_json().encode()),
                      DetectionEvent)
    assert isinstance(router.parse(TOPIC + "heartbeat", beat().model_dump_json().encode()),
                      Heartbeat)
    assert router.subscriptions == [
        "vigia/v1/hospital-demo/salud-mental/node/+/events",
        "vigia/v1/hospital-demo/salud-mental/node/+/heartbeat",
    ]


@pytest.mark.parametrize(
    ("topic", "payload", "reason"),
    [
        ("otra/cosa", b"{}", "tópico desconocido"),
        ("vigia/v1/hospital-demo/otra-unidad/node/nodo-01/events", b"{}", "otra unidad"),
        (TOPIC + "events", b"no es json", "contenido inválido"),
        (TOPIC + "events", b"x" * 70_000, "demasiado grande"),
        ("vigia/v1/hospital-demo/salud-mental/node/nodo-02/events", None, "no coincide"),
    ],
)
def test_router_rejects(router, topic, payload, reason):
    payload = payload if payload is not None else fall().model_dump_json().encode()
    result = router.parse(topic, payload)
    assert isinstance(result, Rejected) and reason in result.reason
    assert sum(router.rejected.values()) == 1


def test_router_rejects_unknown_fields(router):
    data = json.loads(fall().model_dump_json())
    data["paciente"] = "nombre"  # el contrato prohíbe campos extra
    assert isinstance(router.parse(TOPIC + "events", json.dumps(data).encode()), Rejected)


def test_event_ids_are_uuids():
    assert uuid.UUID(str(fall().event_id))


def test_second_fall_after_taking_opens_a_new_alert(alerts, ana, clock):
    # El caso de la prueba con el celular: se toma la alerta, no se cierra, y la persona
    # vuelve a caer minutos después. Esa segunda caída tiene que sonar.
    _, first = alerts.ingest(fall())
    alerts.take(first.id, ana, None)
    clock.advance(60)  # sigue en el suelo: el detector la vuelve a ver
    result, same = alerts.ingest(fall())
    assert result is IngestResult.REPEAT and same.id == first.id
    clock.advance(121)  # más de 2 min sin eventos: es otra caída
    result, second = alerts.ingest(fall())
    assert result is IngestResult.NEW_ALERT and second.id != first.id
    assert second.status is AlertStatus.OPEN
    assert alerts.has_open(EventType.FALL)  # suena y enciende la baliza
    assert {a.status for a in alerts.active()} == {AlertStatus.OPEN, AlertStatus.TAKEN}


def test_untaken_alert_keeps_grouping_however_long(alerts, clock):
    # Mientras nadie la toma ya está sonando: más eventos no abren otra alerta.
    _, first = alerts.ingest(fall())
    clock.advance(900)
    result, again = alerts.ingest(fall())
    assert result is IngestResult.REPEAT and again.id == first.id
