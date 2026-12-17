import json
import time

import pytest
from master_support import GOOD_PIN, OTHER_PIN
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from vigia_common import CameraState, CameraStatus, DetectionEvent, EventType, Heartbeat
from vigia_master.app import Master
from vigia_master.db import connect
from vigia_master.staff import Role
from vigia_master.web import COOKIE, create_app

ORIGIN = {"origin": "http://testserver"}
EVENTS = "vigia/v1/hospital-demo/salud-mental/node/nodo-01/events"
HEARTBEAT = "vigia/v1/hospital-demo/salud-mental/node/nodo-01/heartbeat"


def fall(camera="cam-1", room="sala-1"):
    return DetectionEvent(
        type=EventType.FALL, hospital_id="hospital-demo", unit_id="salud-mental",
        node_id="nodo-01", camera_id=camera, room_id=room, bed_id="cama-1",
        occurred_at="2026-12-17T04:00:00Z", confidence=0.6, detector="yolo26n",
        criterion="geometric-v2",
    ).model_dump_json().encode()


def heartbeat(clock):
    return Heartbeat(
        hospital_id="hospital-demo", unit_id="salud-mental", node_id="nodo-01",
        sent_at=clock.now, interval_s=5, software_version="0.1.0", uptime_s=3,
        cameras=(CameraStatus(camera_id="cam-1", room_id="sala-1", state=CameraState.ONLINE,
                              fps=10),),
    ).model_dump_json().encode()


@pytest.fixture
def master(config, hasher, clock):
    conn = connect(config.database)
    yield Master(config, conn, hasher, clock=clock)
    conn.close()


@pytest.fixture
def client(master):
    master.mqtt_connected = lambda: True
    with TestClient(create_app(master, tick_s=0.05)) as test_client:
        yield test_client


def call(client, fn, *args):
    """Ejecuta en el hilo del servidor, como lo haría el propio maestro."""
    return client.portal.call(fn, *args)


def enroll(client, master, name="Estación enfermería"):
    _, code = call(client, lambda: master.stations.create_enrollment(name, actor="cli:prueba"))
    page = client.get(f"/estacion/registro?codigo={code}")
    assert page.status_code == 200 and name in page.text
    response = client.post("/estacion/registro", data={"codigo": code}, headers=ORIGIN,
                           follow_redirects=False)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    client.cookies.set(COOKIE, response.cookies[COOKIE])
    return response.cookies[COOKIE]


def add_staff(client, master, name="Ana Pérez", pin=GOOD_PIN):
    return call(client, lambda: master.staff.add(name, Role.STAFF, pin, actor="cli:prueba"))


def open_alert(client, master):
    call(client, master.handle_message, EVENTS, fall())
    return master.alerts.active()[0]


# --- Acceso ---------------------------------------------------------------------------


def test_unregistered_equipment_sees_nothing(client):
    assert client.get("/").status_code == 200  # el panel explica que falta registrarlo
    assert client.get("/api/estado").status_code == 401
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers=ORIGIN):
        pass


def test_enrollment_link_is_single_use(client, master):
    _, code = call(client, lambda: master.stations.create_enrollment("E", actor="cli:prueba"))
    assert client.post("/estacion/registro", data={"codigo": code}, headers=ORIGIN,
                       follow_redirects=False).status_code == 303
    again = client.post("/estacion/registro", data={"codigo": code}, headers=ORIGIN)
    assert again.status_code == 400
    assert client.get(f"/estacion/registro?codigo={code}").status_code == 400


def test_enrollment_requires_same_origin(client, master):
    _, code = call(client, lambda: master.stations.create_enrollment("E", actor="cli:prueba"))
    response = client.post("/estacion/registro", data={"codigo": code},
                           headers={"origin": "http://malicioso.example"})
    assert response.status_code == 403


def test_registered_station_gets_state(client, master):
    enroll(client, master)
    data = client.get("/api/estado").json()
    assert data["unit"]["name"] == "Salud Mental Adultos"
    assert [room["state"] for room in data["rooms"]] == ["sin_camara"] * 3
    assert any("Ningún nodo" in w["text"] for w in data["warnings"])


def test_security_headers(client):
    headers = client.get("/").headers
    assert "script-src 'self'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "same-origin"


def test_health_reports_broker(client, master):
    assert client.get("/api/salud").json() == {"status": "ok", "mqtt": True}
    master.mqtt_connected = lambda: False
    assert client.get("/api/salud").status_code == 503


def test_revoked_station_is_disconnected(client, master):
    enroll(client, master)
    station = master.stations.list()[0]
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        assert ws.receive_json()["type"] == "state"
        call(client, lambda: master.stations.revoke(station.id, actor="cli:prueba"))
        with pytest.raises(WebSocketDisconnect):
            for _ in range(50):
                ws.receive_json()
    assert client.get("/api/estado").status_code == 401


def test_websocket_requires_same_origin(client, master):
    enroll(client, master)
    evil = {"origin": "http://malicioso.example"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers=evil):
        pass


# --- Flujo de una alerta --------------------------------------------------------------


def test_fall_reaches_station_and_is_taken_and_closed(client, master, clock):
    enroll(client, master)
    ana = add_staff(client, master)
    call(client, master.handle_message, HEARTBEAT, heartbeat(clock))
    with client.websocket_connect("/ws", headers=ORIGIN) as ws:
        first = ws.receive_json()
        assert first["rooms"][0]["state"] == "vigilada"
        assert first["staff"] == [{"id": ana.id, "name": "Ana Pérez"}]

        call(client, master.handle_message, EVENTS, fall())
        state = next(m for m in iter(ws.receive_json, None) if m["alerts"])
        alert = state["alerts"][0]
        assert (alert["type_label"], alert["room_name"], alert["bed_name"]) == (
            "Caída", "Sala 1", "Cama 1")
        assert state["rooms"][0]["has_alert"] is True
        assert state["rooms"][0]["alert_status"] == "abierta"
        assert master.beacon.status().on is True

        taken = client.post(f"/api/alertas/{alert['id']}/tomar", headers=ORIGIN,
                            json={"staff_id": ana.id, "pin": GOOD_PIN})
        assert taken.status_code == 200
        state = next(m for m in iter(ws.receive_json, None)
                     if m["alerts"] and m["alerts"][0]["status"] == "tomada")
        assert state["alerts"][0]["taken_by_name"] == "Ana Pérez"
        room = state["rooms"][0]
        assert (room["alert_status"], room["attended_by"]) == ("tomada", "Ana Pérez")
        assert master.beacon.status().on is False

        closed = client.post(f"/api/alertas/{alert['id']}/cerrar", headers=ORIGIN,
                             json={"staff_id": ana.id, "pin": GOOD_PIN,
                                   "outcome": "caida_sin_lesion"})
        assert closed.status_code == 200
        state = next(m for m in iter(ws.receive_json, None) if not m["alerts"])
        assert state["closed"][0]["outcome_label"] == "Caída sin lesión"


def test_actions_require_same_origin(client, master):
    enroll(client, master)
    ana = add_staff(client, master)
    alert = open_alert(client, master)
    response = client.post(f"/api/alertas/{alert.id}/tomar",
                           json={"staff_id": ana.id, "pin": GOOD_PIN})
    assert response.status_code == 403


def test_wrong_pin_then_lockout(client, master):
    enroll(client, master)
    ana = add_staff(client, master)
    alert = open_alert(client, master)
    url = f"/api/alertas/{alert.id}/tomar"
    body = {"staff_id": ana.id, "pin": OTHER_PIN}
    first = client.post(url, headers=ORIGIN, json=body)
    assert first.status_code == 403 and "Quedan 4" in first.json()["error"]
    for _ in range(3):
        client.post(url, headers=ORIGIN, json=body)
    locked = client.post(url, headers=ORIGIN, json=body)
    assert locked.status_code == 423 and "5 min" in locked.json()["error"]
    assert client.post(url, headers=ORIGIN,
                       json={"staff_id": ana.id, "pin": GOOD_PIN}).status_code == 423


def test_station_slows_down_after_many_failures(client, master):
    enroll(client, master)
    people = [add_staff(client, master, f"Persona {i}") for i in range(3)]
    alert = open_alert(client, master)
    url = f"/api/alertas/{alert.id}/tomar"
    codes = [
        client.post(url, headers=ORIGIN, json={"staff_id": people[i // 4].id, "pin": OTHER_PIN})
        .status_code
        for i in range(11)
    ]
    assert codes[-1] == 429


def test_second_person_gets_conflict(client, master):
    enroll(client, master)
    ana = add_staff(client, master)
    luis = add_staff(client, master, "Luis Soto", OTHER_PIN)
    alert = open_alert(client, master)
    url = f"/api/alertas/{alert.id}/tomar"
    first = client.post(url, headers=ORIGIN, json={"staff_id": ana.id, "pin": GOOD_PIN})
    assert first.status_code == 200
    response = client.post(url, headers=ORIGIN, json={"staff_id": luis.id, "pin": OTHER_PIN})
    assert response.status_code == 409 and "Ana Pérez" in response.json()["error"]


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"staff_id": "x", "pin": "12"}, 422, "6 dígitos"),
        ({"staff_id": "x", "pin": "482915", "extra": 1}, 422, "Datos inválidos"),
        ({"staff_id": "x", "pin": "482915", "outcome": "inventado"}, 422, "no válido"),
    ],
)
def test_invalid_bodies(client, master, body, status, message):
    enroll(client, master)
    alert = open_alert(client, master)
    response = client.post(f"/api/alertas/{alert.id}/cerrar", headers=ORIGIN, json=body)
    assert response.status_code == status and message in response.json()["error"]


def test_unknown_alert_and_big_body(client, master):
    enroll(client, master)
    ana = add_staff(client, master)
    response = client.post("/api/alertas/no-existe/tomar", headers=ORIGIN,
                           json={"staff_id": ana.id, "pin": GOOD_PIN})
    assert response.status_code == 404
    headers = {**ORIGIN, "content-type": "application/json"}
    big = client.post("/api/alertas/x/tomar", headers=headers,
                      content=json.dumps({"staff_id": "a" * 5000, "pin": GOOD_PIN}))
    assert big.status_code == 413


def test_silent_node_shows_no_coverage(client, master, clock):
    enroll(client, master)
    call(client, master.handle_message, HEARTBEAT, heartbeat(clock))
    assert client.get("/api/estado").json()["rooms"][0]["state"] == "vigilada"
    clock.advance(20)
    time.sleep(0.15)  # deja correr la revisión periódica
    data = client.get("/api/estado").json()
    assert data["rooms"][0]["state"] == "sin_cobertura"
    assert any("nodo-01 no responde" in w["text"] for w in data["warnings"])


def test_hub_close_cannot_be_overwritten():
    import asyncio

    from vigia_master.hub import Hub

    async def scenario():
        hub = Hub()
        subscriber = hub.register("estacion-1")
        hub.disconnect_station("estacion-1")
        hub.broadcast("estado nuevo")  # llega en el mismo instante: no debe tapar el cierre
        assert await subscriber.next() is None
        assert await subscriber.next() is None

    asyncio.run(scenario())
