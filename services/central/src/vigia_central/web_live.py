"""Alertas en vivo: los nodos maestros informan y los celulares reciben y actúan.

Maestros (token de la unidad en la cabecera Authorization):
    POST /api/maestro/estado                    estado de las alertas de la unidad
    GET  /api/maestro/comandos?espera=25         espera larga por órdenes de la app
    POST /api/maestro/comandos/{id}/resultado    resultado de una orden

App (WebSocket con el token de Keycloak en la cabecera Authorization):
    /api/app/ws
    servidor → app: {"tipo": "estado", ...}, {"tipo": "respuesta", "ref", "ok", "error"}
    app → servidor: {"tipo": "tomar", "ref", "unidad", "alerta"}
                    {"tipo": "cerrar", "ref", "unidad", "alerta", "resultado"}
                    {"tipo": "token", "token"}   renovación antes de que venza
Códigos de cierre: 4401 sesión no válida o vencida; 4403 el rol no recibe alertas.
"""

import asyncio
import contextlib
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from vigia_central import audit
from vigia_central.access import can_act_on_alerts, can_see_clinical
from vigia_central.auth import InvalidToken, KeysUnavailable, Principal, TokenVerifier
from vigia_central.config import CentralConfig
from vigia_central.live import LiveHub, MasterLinks
from vigia_central.web import NO_STORE, _bearer

log = logging.getLogger(__name__)

MAX_STATE_BYTES = 512 * 1024
MAX_MESSAGE_BYTES = 4096
TOKEN_CHECK_S = 10.0


def _json(body: object, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


# --- Maestros -------------------------------------------------------------------------


async def _master_unit(request: Request) -> str | None:
    token = _bearer(request)
    if token is None:
        return None
    links: MasterLinks = request.app.state.links
    return await run_in_threadpool(links.unit_for, token)


def _unauthorized() -> JSONResponse:
    response = _json({"error": "Token de unidad no válido"}, 401)
    response.headers["WWW-Authenticate"] = 'Bearer realm="vigia-maestros"'
    return response


async def master_state(request: Request) -> Response:
    unit_id = await _master_unit(request)
    if unit_id is None:
        return _unauthorized()
    body = await request.body()
    if len(body) > MAX_STATE_BYTES:
        return _json({"error": "Estado demasiado grande"}, 413)
    try:
        snapshot = json.loads(body)
    except ValueError:
        return _json({"error": "JSON inválido"}, 400)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("alertas"), list):
        return _json({"error": "Falta la lista de alertas"}, 400)
    if snapshot.get("unidad") != unit_id:
        log.warning("Un maestro con el token de %s informó como %s", unit_id,
                    snapshot.get("unidad"))
        return _json({"error": "El estado no corresponde a la unidad del token"}, 403)
    request.app.state.live.update(unit_id, snapshot)
    return _json({"ok": True})


async def master_commands(request: Request) -> Response:
    unit_id = await _master_unit(request)
    if unit_id is None:
        return _unauthorized()
    try:
        wait = min(max(float(request.query_params.get("espera", "25")), 0.0), 55.0)
    except ValueError:
        return _json({"error": "espera inválida"}, 400)
    live: LiveHub = request.app.state.live
    commands = await live.next_commands(unit_id, wait)
    return _json({"comandos": [c.as_json() for c in commands]})


async def master_result(request: Request) -> Response:
    unit_id = await _master_unit(request)
    if unit_id is None:
        return _unauthorized()
    try:
        body = json.loads(await request.body())
    except ValueError:
        return _json({"error": "JSON inválido"}, 400)
    if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
        return _json({"error": "Falta ok"}, 400)
    result = {"ok": body["ok"], "error": str(body["error"])[:200] if body.get("error") else None}
    found = request.app.state.live.resolve(unit_id, request.path_params["command_id"], result)
    return _json({"ok": found}, 200 if found else 404)


# --- App ------------------------------------------------------------------------------


def _alert_view(alert: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": alert.get("id"),
        "tipo": alert.get("type"),
        "tipo_nombre": alert.get("type_label"),
        "prioridad": alert.get("priority"),
        "estado": alert.get("status"),
        "estado_nombre": alert.get("status_label"),
        "sala": alert.get("room_name"),
        "cama": alert.get("bed_name"),
        "abierta_en": alert.get("opened_at"),
        "tomada_en": alert.get("taken_at"),
        "tomada_por": alert.get("taken_by_name"),
        "resultados": [{"id": o.get("id"), "nombre": o.get("label")}
                       for o in alert.get("outcomes", [])],
    }


def _closed_view(alert: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": alert.get("id"),
        "tipo": alert.get("type"),
        "tipo_nombre": alert.get("type_label"),
        "sala": alert.get("room_name"),
        "cama": alert.get("bed_name"),
        "abierta_en": alert.get("opened_at"),
        "cerrada_en": alert.get("closed_at"),
        "cerrada_por": alert.get("closed_by_name"),
        "resultado": alert.get("outcome_label"),
    }


def _room_view(room: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": room.get("id"),
        "nombre": room.get("nombre"),
        "estado": room.get("estado"),
        "estado_nombre": room.get("estado_nombre"),
        "camaras": room.get("camaras"),
    }


def _warning_view(warning: dict[str, Any]) -> dict[str, Any]:
    return {"nivel": warning.get("level"), "texto": warning.get("text")}


class AppSession:
    def __init__(self, websocket: WebSocket, principal: Principal) -> None:
        self.websocket = websocket
        self.principal = principal
        app = websocket.app
        self.config: CentralConfig = app.state.config
        self.live: LiveHub = app.state.live
        self.verifier: TokenVerifier = app.state.verifier
        hospital = [u.id for u in self.config.units]
        self.units = [u for u in hospital if can_see_clinical(principal, u, hospital)]

    def state(self) -> dict[str, Any]:
        units = []
        for unit_id in self.units:
            received = self.live.received_at(unit_id)
            units.append({
                "id": unit_id,
                "nombre": self.config.unit_name(unit_id),
                "conectada": self.live.is_online(unit_id),
                "actualizada_en": received.isoformat() if received else None,
                "puede_actuar": can_act_on_alerts(self.principal, unit_id),
                "alertas": [_alert_view(a) for a in self.live.alerts(unit_id)],
                "cerradas": [_closed_view(a) for a in self.live.section(unit_id, "cerradas")],
                "salas": [_room_view(r) for r in self.live.section(unit_id, "salas")],
                "avisos": [_warning_view(w) for w in self.live.section(unit_id, "avisos")],
            })
        return {
            "tipo": "estado",
            "hora": datetime.now(UTC).isoformat(),
            "usuario": {"usuario": self.principal.username, "nombre": self.principal.name},
            "unidades": units,
        }

    async def send(self, message: dict[str, Any]) -> None:
        if self.websocket.application_state == WebSocketState.CONNECTED:
            await self.websocket.send_text(json.dumps(message, ensure_ascii=False))

    async def handle(self, raw: str) -> None:
        if len(raw) > MAX_MESSAGE_BYTES:
            await self.send({"tipo": "respuesta", "ref": None, "ok": False,
                             "error": "Mensaje demasiado grande"})
            return
        try:
            message = json.loads(raw)
            kind = message["tipo"]
        except (ValueError, KeyError, TypeError):
            await self.send({"tipo": "respuesta", "ref": None, "ok": False,
                             "error": "Mensaje inválido"})
            return
        if kind == "token":
            await self.renew(str(message.get("token", "")))
        elif kind in ("tomar", "cerrar"):
            await self.act(kind, message)
        else:
            await self.send({"tipo": "respuesta", "ref": message.get("ref"), "ok": False,
                             "error": "Tipo de mensaje desconocido"})

    async def renew(self, token: str) -> None:
        try:
            principal = await run_in_threadpool(self.verifier.verify, token)
        except (InvalidToken, KeysUnavailable) as exc:
            log.info("Renovación rechazada para %s: %s", self.principal.username, exc)
            await self.websocket.close(code=4401, reason="Sesión no válida")
            return
        if principal.subject != self.principal.subject:
            await self.websocket.close(code=4401, reason="El token es de otra persona")
            return
        self.principal = principal

    async def act(self, kind: str, message: dict[str, Any]) -> None:
        ref = message.get("ref")
        unit_id = str(message.get("unidad", ""))
        alert_id = str(message.get("alerta", ""))[:64]
        outcome = message.get("resultado") if kind == "cerrar" else None
        if unit_id not in self.units or not can_act_on_alerts(self.principal, unit_id):
            await self.send({"tipo": "respuesta", "ref": ref, "ok": False,
                             "error": "No puedes actuar sobre alertas de esa unidad"})
            return
        if not alert_id or (kind == "cerrar" and not isinstance(outcome, str)):
            await self.send({"tipo": "respuesta", "ref": ref, "ok": False,
                             "error": "Faltan datos"})
            return
        result = await self.live.submit(unit_id, kind, alert_id, self.principal.username,
                                        self.principal.name, outcome)
        # Primero el registro, después la respuesta: lo que la persona ve ya quedó anotado.
        await run_in_threadpool(self._audit, kind, unit_id, alert_id, outcome, result)
        await self.send({"tipo": "respuesta", "ref": ref, **result})

    def _audit(self, kind: str, unit_id: str, alert_id: str, outcome: str | None,
               result: dict[str, Any]) -> None:
        try:
            with self.websocket.app.state.store.db.transaction() as conn:
                audit.append(conn, f"keycloak:{self.principal.username}", f"app.{kind}",
                             unit_id=unit_id, target=alert_id,
                             detail={"resultado": outcome, "ok": result.get("ok"),
                                     "error": result.get("error")})
        except Exception:  # noqa: BLE001 - la acción ya ocurrió; solo falla el registro
            log.exception("No se pudo registrar en la auditoría la acción de la app")


async def app_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    token = _bearer(websocket)  # la cabecera Authorization, igual que en la API
    verifier: TokenVerifier = websocket.app.state.verifier
    try:
        if token is None:
            raise InvalidToken("Sin token")
        principal = await run_in_threadpool(verifier.verify, token)
    except (InvalidToken, KeysUnavailable) as exc:
        log.info("Conexión de app rechazada: %s", exc)
        await websocket.close(code=4401, reason="Sesión no válida")
        return
    session = AppSession(websocket, principal)
    if not session.units:
        await websocket.close(code=4403, reason="Tu rol no recibe alertas")
        return
    live: LiveHub = websocket.app.state.live
    subscriber = live.subscribe(session.units)
    log.info("App conectada: %s (%s)", principal.username, ", ".join(session.units))

    async def sender() -> None:
        while True:
            await subscriber.wait()
            await session.send(session.state())

    async def receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            await session.handle(raw)

    async def expiry_watch() -> None:
        while True:
            await asyncio.sleep(TOKEN_CHECK_S)
            if time.time() > session.principal.expires_at + verifier.leeway_s:
                await websocket.close(code=4401, reason="Sesión vencida")
                return

    tasks = [asyncio.create_task(t()) for t in (sender, receiver, expiry_watch)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await task
        live.unsubscribe(subscriber)
        log.info("App desconectada: %s", principal.username)


def routes() -> list:
    return [
        Route("/api/maestro/estado", master_state, methods=["POST"]),
        Route("/api/maestro/comandos", master_commands, methods=["GET"]),
        Route("/api/maestro/comandos/{command_id}/resultado", master_result, methods=["POST"]),
        WebSocketRoute("/api/app/ws", app_socket),
    ]
