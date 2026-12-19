"""Enlace del maestro con el servidor central y acciones desde la app."""

import asyncio
import json

import httpx
import pytest
from master_support import GOOD_PIN, OTHER_PIN
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from vigia_common import DetectionEvent, EventType
from vigia_master.alerts import AlertStatus
from vigia_master.app import Master
from vigia_master.central_link import CentralLink
from vigia_master.cli import main
from vigia_master.config import CentralLinkConfig, MasterConfig, load_config
from vigia_master.staff import Role

TOKEN = "vgm_" + "x" * 40


def fall(camera="cam-sala-1"):
    return DetectionEvent(
        type=EventType.FALL, hospital_id="hospital-demo", unit_id="salud-mental",
        node_id="nodo-01", camera_id=camera, room_id="sala-1", bed_id="cama-1",
        occurred_at="2026-12-17T04:00:00Z", confidence=0.6, detector="yolo26n",
        criterion="geometric-v2",
    )


@pytest.fixture
def master(config, conn, hasher, clock) -> Master:
    return Master(config, conn, hasher, clock=clock)


@pytest.fixture
def victor(master):
    return master.staff.add("Victor Bonta", Role.SHIFT_LEAD, GOOD_PIN, actor="cli:prueba",
                            username="victor")


def open_alert(master) -> str:
    _, alert = master.alerts.ingest(fall())
    return alert.id


# --- Personal con cuenta de Keycloak ---------------------------------------------------


def test_usuario_de_keycloak(master, victor):
    assert victor.username == "victor"
    assert master.staff.by_username("victor").id == victor.id
    other = master.staff.add("Ana Pérez", Role.STAFF, OTHER_PIN, actor="cli:prueba")
    with pytest.raises(ValueError, match="ya es de Victor Bonta"):
        master.staff.set_username(other.id, "victor", actor="cli:prueba")
    master.staff.set_username(other.id, "ana.perez", actor="cli:prueba")
    assert master.staff.by_username("ana.perez").display_name == "Ana Pérez"
    master.staff.set_username(other.id, None, actor="cli:prueba")
    with pytest.raises(KeyError):
        master.staff.by_username("ana.perez")


@pytest.mark.parametrize("bad", ["con espacio", "a/b", "x" * 81, "ñandú"])
def test_usuario_invalido(master, bad):
    with pytest.raises(ValueError):
        master.staff.add("Luis", Role.STAFF, GOOD_PIN, actor="cli:prueba", username=bad)


def test_persona_inactiva_no_actua_desde_la_app(master, victor):
    master.staff.deactivate(victor.id, actor="cli:prueba")
    with pytest.raises(KeyError):
        master.staff.by_username("victor")
    # y su usuario queda libre para otra persona
    master.staff.add("Victor B.", Role.STAFF, OTHER_PIN, actor="cli:prueba", username="victor")


# --- Órdenes desde la app -------------------------------------------------------------


def test_tomar_y_cerrar_desde_la_app(master, victor, conn):
    alert_id = open_alert(master)
    result = asyncio.run(master.apply_remote(
        {"id": "c1", "accion": "tomar", "alerta": alert_id, "usuario": "victor"}))
    assert result == {"ok": True}
    alert = master.alerts.get(alert_id)
    assert alert.status is AlertStatus.TAKEN
    assert alert.taken_by_name == "Victor Bonta"
    room = next(r for r in master.snapshot()["rooms"] if r["id"] == "sala-1")
    assert room["attended_by"] == "Victor Bonta"  # la estación lo muestra
    result = asyncio.run(master.apply_remote(
        {"id": "c2", "accion": "cerrar", "alerta": alert_id, "usuario": "victor",
         "resultado": "caida_sin_lesion"}))
    assert result == {"ok": True}
    assert master.alerts.get(alert_id).status is AlertStatus.CLOSED
    details = [json.loads(row[0]) for row in conn.execute(
        "SELECT detail FROM audit WHERE action IN ('alerta.tomada', 'alerta.cerrada')"
        " ORDER BY seq")]
    assert [d["origen"] for d in details] == ["app", "app"]
    assert details[0]["estacion"] is None


@pytest.mark.parametrize(
    ("command", "fragment"),
    [
        ({"accion": "tomar", "usuario": "desconocido"}, "no está en el personal"),
        ({"accion": "tomar", "usuario": "victor", "alerta": "no-existe"}, "No existe la alerta"),
        ({"accion": "cerrar", "usuario": "victor", "resultado": "inventado"},
         "Resultado no válido"),
        ({"accion": "borrar", "usuario": "victor"}, "Acción desconocida"),
    ],
)
def test_ordenes_rechazadas(master, victor, command, fragment):
    alert_id = open_alert(master)
    result = asyncio.run(master.apply_remote({"id": "c", "alerta": alert_id, **command}))
    assert result["ok"] is False
    assert fragment in result["error"]


def test_tomar_una_alerta_ya_tomada(master, victor):
    alert_id = open_alert(master)
    ana = master.staff.add("Ana Pérez", Role.STAFF, OTHER_PIN, actor="cli:prueba")
    master.alerts.take(alert_id, ana, None)
    result = asyncio.run(master.apply_remote(
        {"id": "c", "accion": "tomar", "alerta": alert_id, "usuario": "victor"}))
    assert result == {"ok": False, "error": "Ya la tomó Ana Pérez"}


def test_estado_para_el_servidor_central(master):
    alert_id = open_alert(master)
    payload = master.central_snapshot()
    assert payload["unidad"] == "salud-mental"
    assert payload["nombre"] == "Salud Mental Adultos"
    [alert] = payload["alertas"]
    assert alert["id"] == alert_id
    assert alert["room_name"] == "Sala 1" and alert["bed_name"] == "Cama 1"
    assert {"id": "caida_sin_lesion", "label": "Caída sin lesión"} in alert["outcomes"]
    salas = {room["id"]: room for room in payload["salas"]}
    assert salas["sala-1"]["nombre"] == "Sala 1"
    assert set(salas["sala-1"]) == {"id", "nombre", "estado", "estado_nombre", "camaras"}


# --- Enlace HTTP con un servidor central de prueba -------------------------------------


class FakeCentral:
    def __init__(self) -> None:
        self.states: list[dict] = []
        self.results: list[tuple[str, dict]] = []
        self.auth: list[str | None] = []
        self.commands: list[dict] = []
        self.status = 200

        async def state(request: Request) -> JSONResponse:
            self.auth.append(request.headers.get("authorization"))
            if self.status != 200:
                return JSONResponse({"error": "no"}, status_code=self.status)
            self.states.append(await request.json())
            return JSONResponse({"ok": True})

        async def commands(request: Request) -> JSONResponse:
            pending, self.commands = self.commands, []
            return JSONResponse({"comandos": pending})

        async def result(request: Request) -> JSONResponse:
            self.results.append((request.path_params["cid"], await request.json()))
            return JSONResponse({"ok": True})

        self.app = Starlette(routes=[
            Route("/api/maestro/estado", state, methods=["POST"]),
            Route("/api/maestro/comandos", commands),
            Route("/api/maestro/comandos/{cid}/resultado", result, methods=["POST"]),
        ])


def link_for(master, central: FakeCentral) -> CentralLink:
    config = CentralLinkConfig(url="http://localhost:8100", token=TOKEN)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=central.app),
                               base_url="http://localhost:8100",
                               headers={"Authorization": f"Bearer {TOKEN}"})
    link = CentralLink(master, config, client=client)
    master.central_link = link
    return link


def test_el_enlace_envia_el_estado_y_aplica_ordenes(master, victor):
    central = FakeCentral()
    link = link_for(master, central)
    alert_id = open_alert(master)

    async def scenario():
        await link.push_once()
        central.commands.append({"id": "c1", "accion": "tomar", "alerta": alert_id,
                                 "usuario": "victor", "nombre": "Victor Bonta"})
        applied = await link.poll_once()
        await link.aclose()
        return applied

    assert asyncio.run(scenario()) == 1
    assert central.auth[0] == f"Bearer {TOKEN}"
    assert central.states[0]["alertas"][0]["id"] == alert_id
    assert central.results == [("c1", {"ok": True})]
    assert master.alerts.get(alert_id).taken_by_name == "Victor Bonta"
    assert link.connected and link.last_error is None


def test_token_rechazado_se_avisa_en_la_estacion(master):
    central = FakeCentral()
    central.status = 401
    link = link_for(master, central)

    async def scenario():
        with pytest.raises(httpx.HTTPStatusError) as caught:
            await link.push_once()
        link._fail(caught.value)
        await link.aclose()

    asyncio.run(scenario())
    assert link.connected is False
    assert "rechazó el token" in link.last_error
    warnings = [w["text"] for w in master.snapshot()["warnings"]]
    assert any("Sin conexión con el servidor central" in w for w in warnings)
    # El aviso del enlace no se le manda al propio servidor central
    assert all("servidor central" not in w["text"] for w in master.central_snapshot()["avisos"])


def test_el_enlace_reintenta_hasta_que_el_central_vuelve(master):
    central = FakeCentral()
    central.status = 503
    link = link_for(master, central)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            central.status = 200
        await asyncio.sleep(0)

    link._sleep = fake_sleep
    link._keepalive_s = 0.01

    async def scenario():
        task = asyncio.create_task(link._push_loop())
        for _ in range(200):
            await asyncio.sleep(0.005)
            if central.states:
                break
        task.cancel()
        await link.aclose()

    asyncio.run(scenario())
    assert sleeps[:3] == [1.0, 2.0, 4.0]  # espera creciente
    assert central.states and link.connected


def test_sin_enlace_no_hay_aviso(master):
    assert all("servidor central" not in w["text"] for w in master.snapshot()["warnings"])


# --- Configuración y línea de comandos ------------------------------------------------


def test_configuracion_del_enlace(tmp_path, config):
    data = config.model_dump(mode="json")
    data["central"] = {"url": "http://localhost:8100", "token": "${VIGIA_MAESTRO_TOKEN}"}
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = load_config(path, environ={"VIGIA_MAESTRO_TOKEN": TOKEN})
    assert loaded.central.token == TOKEN
    with pytest.raises(ValueError, match="VIGIA_MAESTRO_TOKEN"):
        load_config(path, environ={})
    with pytest.raises(ValueError, match="HTTPS"):
        MasterConfig.model_validate({**data, "central": {"url": "http://192.168.1.8:8100",
                                                         "token": TOKEN}})


def test_cli_usuario(tmp_path, config, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(config.model_dump(mode="json")), encoding="utf-8")

    def run(*argv):
        return main(["--config", str(path), *argv], pin_prompt=lambda _: GOOD_PIN)

    assert run("personal", "agregar", "--nombre", "Victor Bonta", "--rol", "jefatura",
               "--usuario", "victor") == 0
    out = capsys.readouterr().out
    assert "usuario victor" in out
    staff_id = out.split("id ")[1].split()[0]
    assert run("personal", "listar") == 0
    assert "victor" in capsys.readouterr().out.splitlines()[-1]
    assert run("personal", "usuario", staff_id, "--quitar") == 0
    assert "ya no está vinculada" in capsys.readouterr().out
    assert run("personal", "usuario", staff_id, "vbonta") == 0
    assert "como «vbonta»" in capsys.readouterr().out
    assert run("personal", "usuario", staff_id) == 1
    assert "Indica el usuario" in capsys.readouterr().err
