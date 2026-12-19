import asyncio
import threading

import pytest
from central_support import FakeClock, FakeIdentityProvider, make_config, make_verifier
from roster_support import SANTIAGO
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from vigia_central.live import LiveHub, MasterLinks
from vigia_central.store import NotFound, RosterStore
from vigia_central.web import create_app

UNIT = "salud-mental"
OTHER = "psiquiatria-infantil"

ALERT = {
    "id": "a-1", "type": "caida", "type_label": "Caída", "priority": 1, "status": "abierta",
    "status_label": "Sin tomar", "room_id": "sala-1", "room_name": "Sala 1",
    "bed_name": "Cama 2", "opened_at": "2026-12-18T21:00:00.000Z", "taken_at": None,
    "taken_by_name": None,
    "outcomes": [{"id": "caida_sin_lesion", "label": "Caída sin lesión"}],
}


def state(unit=UNIT, alerts=(ALERT,)):
    return {"unidad": unit, "nombre": "Salud Mental Adultos", "hora": "2026-12-18T21:00:01Z",
            "alertas": list(alerts), "cerradas": [], "avisos": []}


# --- Memoria en vivo ------------------------------------------------------------------


class Ticks:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_estado_y_suscriptores():
    async def scenario():
        ticks = Ticks()
        live = LiveHub(monotonic=ticks)
        mine = live.subscribe([UNIT])
        other = live.subscribe([OTHER])
        await mine.wait()
        await other.wait()  # el primer estado se envía siempre
        assert not live.is_online(UNIT)
        live.update(UNIT, state())
        assert live.is_online(UNIT)
        assert live.alerts(UNIT)[0]["id"] == "a-1"
        await asyncio.wait_for(mine.wait(), 1)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(other.wait(), 0.05)
        ticks.now += 60
        live.check_offline()
        assert not live.is_online(UNIT)
        await asyncio.wait_for(mine.wait(), 1)

    asyncio.run(scenario())


def test_orden_ida_y_vuelta():
    async def scenario():
        live = LiveHub()
        live.update(UNIT, state())

        async def master():
            [command] = await live.next_commands(UNIT, 5)
            assert command.as_json() == {"id": command.id, "accion": "tomar", "alerta": "a-1",
                                         "usuario": "victor", "nombre": "Victor Bonta",
                                         "resultado": None}
            assert live.resolve(UNIT, command.id, {"ok": True, "error": None})
            assert not live.resolve(UNIT, command.id, {"ok": True})  # solo una vez

        task = asyncio.create_task(master())
        result = await live.submit(UNIT, "tomar", "a-1", "victor", "Victor Bonta")
        await task
        assert result == {"ok": True, "error": None}

    asyncio.run(scenario())


def test_orden_sin_maestro_conectado():
    async def scenario():
        live = LiveHub()
        return await live.submit(UNIT, "tomar", "a-1", "victor", "Victor")

    assert "no está conectada" in asyncio.run(scenario())["error"]


def test_orden_que_el_maestro_no_recoge_vence():
    async def scenario():
        live = LiveHub()
        live.update(UNIT, state())
        result = await live.submit(UNIT, "tomar", "a-1", "victor", "V", timeout_s=0.05)
        assert await live.next_commands(UNIT, 0) == []  # ya no queda pendiente
        return result

    assert "no respondió a tiempo" in asyncio.run(scenario())["error"]


def test_espera_larga_sin_ordenes():
    async def scenario():
        live = LiveHub()
        return await live.next_commands(UNIT, 0.05)

    assert asyncio.run(scenario()) == []


# --- API de los maestros y canal de la app --------------------------------------------


@pytest.fixture
def idp():
    return FakeIdentityProvider()


@pytest.fixture
def store(database):
    config = make_config()
    store = RosterStore(database, SANTIAGO)
    store.sync_units((u.id, u.name) for u in config.units)
    return store


@pytest.fixture
def token(store):
    return MasterLinks(store.db).create(UNIT, "cli:prueba")


@pytest.fixture
def client(idp, store):
    config = make_config()
    app = create_app(config, make_verifier(idp, FakeClock()), store)
    with TestClient(app, base_url="http://localhost:8100") as test_client:
        yield test_client


def master_headers(token):
    return {"Authorization": f"Bearer {token}"}


def app_headers(idp, roles=("jefatura",), groups=("/unidades/salud-mental",), **claims):
    return {"Authorization": "Bearer " + idp.token(
        azp="vigia-app", realm_access={"roles": list(roles)}, groups=list(groups), **claims)}


def test_token_de_unidad(store):
    links = MasterLinks(store.db)
    first = links.create(UNIT, "cli:prueba")
    assert first.startswith("vgm_") and len(first) > 40
    assert links.unit_for(first) == UNIT
    second = links.create(UNIT, "cli:prueba")
    assert links.unit_for(first) is None  # el anterior deja de servir
    assert links.unit_for(second) == UNIT
    with pytest.raises(NotFound):
        links.create("no-existe", "cli:prueba")
    rows = {r["id"]: r for r in links.listing()}
    assert rows[UNIT]["created_by"] == "cli:prueba"
    assert rows[OTHER]["created_at"] is None


def test_maestro_sin_token_o_con_token_ajeno(client, token):
    assert client.post("/api/maestro/estado", json=state()).status_code == 401
    bad = client.post("/api/maestro/estado", json=state(),
                      headers=master_headers("vgm_inventado"))
    assert bad.status_code == 401
    other_unit = client.post("/api/maestro/estado", json=state(unit=OTHER),
                             headers=master_headers(token))
    assert other_unit.status_code == 403
    broken = client.post("/api/maestro/estado", content=b"{", headers=master_headers(token))
    assert broken.status_code == 400


def test_la_app_recibe_lo_que_informa_el_maestro(client, idp, token):
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        first = ws.receive_json()
        assert first["tipo"] == "estado"
        [unit] = first["unidades"]
        assert unit == {"id": UNIT, "nombre": "Salud Mental Adultos", "conectada": False,
                        "actualizada_en": None, "puede_actuar": True, "alertas": [],
                        "cerradas": [], "salas": [], "avisos": []}
        assert client.post("/api/maestro/estado", json=state(),
                           headers=master_headers(token)).status_code == 200
        update = ws.receive_json()
        [unit] = update["unidades"]
        assert unit["conectada"] is True
        [alert] = unit["alertas"]
        assert alert == {
            "id": "a-1", "tipo": "caida", "tipo_nombre": "Caída", "prioridad": 1,
            "estado": "abierta", "estado_nombre": "Sin tomar", "sala": "Sala 1",
            "cama": "Cama 2", "abierta_en": "2026-12-18T21:00:00.000Z", "tomada_en": None,
            "tomada_por": None,
            "resultados": [{"id": "caida_sin_lesion", "nombre": "Caída sin lesión"}],
        }


def test_la_app_recibe_salas_cerradas_y_avisos(client, idp, token):
    snapshot = state(alerts=())
    snapshot["salas"] = [{"id": "sala-1", "nombre": "Sala 1", "estado": "vigilada",
                          "estado_nombre": "Vigilada", "camaras": 1}, "basura"]
    snapshot["cerradas"] = [{**ALERT, "status": "cerrada", "closed_at": "2026-12-18T21:05:00.000Z",
                             "closed_by_name": "Ana Pérez", "outcome_label": "Falsa alarma"}]
    snapshot["avisos"] = [{"level": "alta", "text": "El nodo nodo-01 no responde."}]
    assert client.post("/api/maestro/estado", json=snapshot,
                       headers=master_headers(token)).status_code == 200
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        [unit] = ws.receive_json()["unidades"]
    assert unit["salas"] == [{"id": "sala-1", "nombre": "Sala 1", "estado": "vigilada",
                              "estado_nombre": "Vigilada", "camaras": 1}]
    assert unit["cerradas"] == [{
        "id": "a-1", "tipo": "caida", "tipo_nombre": "Caída", "sala": "Sala 1", "cama": "Cama 2",
        "abierta_en": "2026-12-18T21:00:00.000Z", "cerrada_en": "2026-12-18T21:05:00.000Z",
        "cerrada_por": "Ana Pérez", "resultado": "Falsa alarma",
    }]
    assert unit["avisos"] == [{"nivel": "alta", "texto": "El nodo nodo-01 no responde."}]


def test_tomar_desde_la_app(client, idp, token):
    client.post("/api/maestro/estado", json=state(), headers=master_headers(token))
    received = []

    def master():
        response = client.get("/api/maestro/comandos", params={"espera": 5},
                              headers=master_headers(token))
        [command] = response.json()["comandos"]
        received.append(command)
        client.post(f"/api/maestro/comandos/{command['id']}/resultado",
                    json={"ok": True}, headers=master_headers(token))

    thread = threading.Thread(target=master)
    with client.websocket_connect("/api/app/ws",
                                  headers=app_headers(idp, preferred_username="ana")) as ws:
        ws.receive_json()
        thread.start()
        ws.send_json({"tipo": "tomar", "ref": "r1", "unidad": UNIT, "alerta": "a-1"})
        reply = ws.receive_json()
        thread.join(5)
    assert reply == {"tipo": "respuesta", "ref": "r1", "ok": True, "error": None}
    assert received[0]["accion"] == "tomar"
    assert received[0]["usuario"] == "ana"
    changes = client.get(f"/api/unidades/{UNIT}/cambios",
                         headers=app_headers(idp)).json()
    assert changes[0]["accion"] == "app.tomar"
    assert changes[0]["quien"] == "ana"


def test_error_del_maestro_llega_a_la_app(client, idp, token):
    client.post("/api/maestro/estado", json=state(), headers=master_headers(token))

    def master():
        command = client.get("/api/maestro/comandos", params={"espera": 5},
                             headers=master_headers(token)).json()["comandos"][0]
        client.post(f"/api/maestro/comandos/{command['id']}/resultado",
                    json={"ok": False, "error": "Ya la tomó Ana Torres"},
                    headers=master_headers(token))

    thread = threading.Thread(target=master)
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        ws.receive_json()
        thread.start()
        ws.send_json({"tipo": "cerrar", "ref": "r2", "unidad": UNIT, "alerta": "a-1",
                       "resultado": "caida_sin_lesion"})
        reply = ws.receive_json()
        thread.join(5)
    assert reply == {"tipo": "respuesta", "ref": "r2", "ok": False,
                     "error": "Ya la tomó Ana Torres"}


def test_sin_maestro_conectado_la_app_lo_sabe(client, idp):
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        ws.receive_json()
        ws.send_json({"tipo": "tomar", "ref": "r3", "unidad": UNIT, "alerta": "a-1"})
        reply = ws.receive_json()
    assert reply["ok"] is False and "no está conectada" in reply["error"]


def test_calidad_ve_pero_no_actua(client, idp):
    headers = app_headers(idp, roles=("calidad",), groups=())
    with client.websocket_connect("/api/app/ws", headers=headers) as ws:
        units = ws.receive_json()["unidades"]
        assert [u["id"] for u in units] == [UNIT, OTHER]
        assert all(u["puede_actuar"] is False for u in units)
        ws.send_json({"tipo": "tomar", "ref": "r4", "unidad": UNIT, "alerta": "a-1"})
        assert "No puedes actuar" in ws.receive_json()["error"]


def test_otra_unidad_no_se_puede_tocar(client, idp):
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        ws.receive_json()
        ws.send_json({"tipo": "tomar", "ref": "r5", "unidad": OTHER, "alerta": "a-1"})
        assert ws.receive_json()["ok"] is False


@pytest.mark.parametrize(
    ("headers_for", "code"),
    [
        (lambda idp: {}, 4401),
        (lambda idp: {"Authorization": "Bearer basura"}, 4401),
        (lambda idp: {"Authorization": "Bearer " + idp.token(azp="otra-app")}, 4401),
        (lambda idp: app_headers(idp, roles=("informatica",)), 4403),
        (lambda idp: app_headers(idp, roles=("jefatura",), groups=()), 4403),
    ],
)
def test_conexiones_rechazadas(client, idp, headers_for, code):
    with client.websocket_connect("/api/app/ws", headers=headers_for(idp)) as ws, \
            pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == code


def test_renovar_token(client, idp):
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        ws.receive_json()
        ws.send_json({"tipo": "token", "token": idp.token(azp="vigia-app")})
        ws.send_json({"tipo": "desconocido", "ref": "x"})
        assert ws.receive_json()["error"] == "Tipo de mensaje desconocido"  # sigue abierta
        ws.send_json({"tipo": "token", "token": idp.token(azp="vigia-app", sub="otra-persona")})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4401


def test_mensajes_invalidos(client, idp):
    with client.websocket_connect("/api/app/ws", headers=app_headers(idp)) as ws:
        ws.receive_json()
        ws.send_text("no es json")
        assert ws.receive_json()["error"] == "Mensaje inválido"
        ws.send_text("x" * 5000)
        assert ws.receive_json()["error"] == "Mensaje demasiado grande"
        ws.send_json({"tipo": "cerrar", "ref": "r", "unidad": UNIT, "alerta": "a-1"})
        assert ws.receive_json()["error"] == "Faltan datos"
