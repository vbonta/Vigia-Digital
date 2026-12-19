"""Panel de la estación y su API, sobre Starlette (la base de FastAPI).

Seguridad:
- Solo las estaciones registradas ven el panel: cookie HttpOnly, SameSite=Strict y, con
  TLS, Secure. Sin cookie válida, la API responde 401 y el panel lo explica.
- Las acciones (POST) y la conexión en vivo (WebSocket) exigen que la cabecera Origin sea
  la del propio maestro: otra página abierta en la estación no puede actuar por ella.
- Tomar o cerrar una alerta exige el PIN de una persona habilitada; cada intento queda
  en la auditoría. Además, una estación con demasiados PIN fallidos seguidos espera.
- Cabeceras: política de contenido estricta (sin scripts ni estilos en línea), sin
  marcos, sin referer hacia otros sitios y sin caché en la API.
"""

import asyncio
import contextlib
import html
import json
import logging
import mimetypes
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import HTTPConnection, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from vigia_master.alerts import AlertConflict
from vigia_master.app import Master
from vigia_master.staff import PinLocked, PinRejected
from vigia_master.stations import EnrollmentError, Station

log = logging.getLogger(__name__)

# En Windows, Python toma los tipos MIME del registro, que a veces dice text/plain para .js;
# el navegador rechaza entonces el script (nosniff). Se fijan explícitamente.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff", ".woff")

STATIC_DIR = Path(__file__).parent / "static"
COOKIE = "vigia_estacion"
COOKIE_MAX_AGE = 400 * 24 * 3600  # el máximo que respetan los navegadores
MAX_BODY = 4096
STATION_FAILURES = (10, 60.0)
"""Más de 10 PIN fallidos en 60 s desde una misma estación: la estación espera."""


class PinBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    staff_id: str = Field(min_length=1, max_length=64)
    pin: str = Field(pattern=r"^\d{6}$")


class CloseBody(PinBody):
    outcome: str = Field(min_length=1, max_length=40)


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status,
                        headers={"Cache-Control": "no-store"})


class FailureWindow:
    """Cuenta fallos por clave en una ventana deslizante (en memoria)."""

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic):
        self._limit, self._window, self._clock = limit, window_s, clock
        self._failures: dict[str, deque[float]] = {}

    def blocked(self, key: str) -> bool:
        times = self._failures.get(key)
        if not times:
            return False
        while times and self._clock() - times[0] > self._window:
            times.popleft()
        return len(times) >= self._limit

    def add(self, key: str) -> None:
        self._failures.setdefault(key, deque()).append(self._clock())


# --- Seguridad de cada petición -------------------------------------------------------


def _origin_ok(conn: HTTPConnection, public_url: str) -> bool:
    origin = conn.headers.get("origin")
    if not origin:
        return False
    allowed = {f"{conn.url.scheme}://{conn.url.netloc}", _origin_of(public_url)}
    if conn.url.scheme in ("ws", "wss"):
        http = "https" if conn.url.scheme == "wss" else "http"
        allowed.add(f"{http}://{conn.url.netloc}")
    return origin in allowed


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _station(conn: HTTPConnection) -> Station | None:
    master: Master = conn.app.state.master
    return master.stations.authenticate(conn.cookies.get(COOKIE))


class RevalidatedStaticFiles(StaticFiles):
    """Archivos del panel: el navegador debe preguntar si cambiaron (ETag) antes de usar su
    copia, así una actualización del maestro llega a la estación sin borrar la caché."""

    def file_response(self, *args, **kwargs) -> Response:  # noqa: ANN002, ANN003
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


class SecurityHeaders:
    """Middleware ASGI puro: agrega las cabeceras de seguridad a cada respuesta HTTP."""

    def __init__(self, app: ASGIApp, public_url: str) -> None:
        self.app = app
        ws_origin = _origin_of(public_url).replace("http", "ws", 1)
        self.headers = [
            (b"content-security-policy", (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                f"connect-src 'self' {ws_origin}; frame-ancestors 'none'; form-action 'self'; "
                "base-uri 'none'; object-src 'none'"
            ).encode()),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            # same-origin y no no-referrer: con no-referrer, Chrome envía "Origin: null" en
            # los POST del propio sitio y la verificación de origen los rechazaría todos.
            (b"referrer-policy", b"same-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
            (b"cross-origin-opener-policy", b"same-origin"),
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + self.headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


# --- Rutas ----------------------------------------------------------------------------


async def index(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


async def health(request: Request) -> JSONResponse:
    master: Master = request.app.state.master
    ok = master.mqtt_connected()
    return JSONResponse({"status": "ok" if ok else "degradado", "mqtt": ok},
                        status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})


async def state(request: Request) -> JSONResponse:
    if _station(request) is None:
        return error(401, "Este equipo no está registrado como estación de la unidad")
    master: Master = request.app.state.master
    return JSONResponse(master.snapshot(), headers={"Cache-Control": "no-store"})


async def _read_body(request: Request, model: type[PinBody]) -> PinBody | JSONResponse:
    declared = request.headers.get("content-length") or "0"
    if not declared.isdigit():
        return error(400, "Cabecera Content-Length inválida")
    if int(declared) > MAX_BODY:
        return error(413, "Petición demasiado grande")
    body = await request.body()
    if len(body) > MAX_BODY:
        return error(413, "Petición demasiado grande")
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        if any(err["loc"] == ("pin",) for err in exc.errors()):
            return error(422, "El PIN tiene 6 dígitos")
        return error(422, "Datos inválidos")


def _alert_action(
    model: type[PinBody],
    run: Callable[[Master, str, PinBody, Station], Awaitable[object]],
) -> Callable[[Request], Awaitable[Response]]:
    async def endpoint(request: Request) -> Response:
        master: Master = request.app.state.master
        station = _station(request)
        if station is None:
            return error(401, "Este equipo no está registrado como estación de la unidad")
        if not _origin_ok(request, master.config.web.public_url):
            return error(403, "Origen no permitido")
        failures: FailureWindow = request.app.state.failures
        if failures.blocked(station.id):
            return error(429, "Demasiados PIN incorrectos desde esta estación. Espera un minuto.")
        body = await _read_body(request, model)
        if isinstance(body, JSONResponse):
            return body
        alert_id = request.path_params["alert_id"]
        try:
            await run(master, alert_id, body, station)
        except KeyError:
            return error(404, "La alerta no existe")
        except PinLocked as exc:
            minutes = max(1, round((exc.until - master.now()).total_seconds() / 60))
            return error(423, f"Bloqueado por demasiados intentos. Prueba en {minutes} min "
                              "o pide a coordinación que te desbloquee.")
        except PinRejected as exc:
            failures.add(station.id)
            return error(403, str(exc))
        except AlertConflict as exc:
            return error(409, str(exc))
        except ValueError as exc:
            return error(422, str(exc))
        return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})

    return endpoint


async def _take(master: Master, alert_id: str, body: PinBody, station: Station) -> object:
    return await master.take(alert_id, body.staff_id, body.pin, station)


async def _close(master: Master, alert_id: str, body: PinBody, station: Station) -> object:
    assert isinstance(body, CloseBody)  # noqa: S101 - garantizado por el modelo de la ruta
    return await master.close(alert_id, body.staff_id, body.pin, body.outcome, station)


async def websocket_endpoint(websocket: WebSocket) -> None:
    master: Master = websocket.app.state.master
    station = _station(websocket)
    if station is None or not _origin_ok(websocket, master.config.web.public_url):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    subscriber = master.hub.register(station.id)
    subscriber.offer(_json(master))

    async def send_updates() -> None:
        while (message := await subscriber.next()) is not None:
            await websocket.send_text(message)
        await websocket.close(code=1008)  # estación revocada

    async def wait_disconnect() -> None:
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                await websocket.receive_text()

    tasks = {asyncio.create_task(send_updates()), asyncio.create_task(wait_disconnect())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        master.hub.unregister(subscriber)


def _json(master: Master) -> str:
    return json.dumps(master.snapshot(), ensure_ascii=False)


# --- Registro de estaciones -----------------------------------------------------------


MARK_SVG = (
    "<svg class='mark' viewBox='0 0 48 48' aria-hidden='true'>"
    "<path d='M40 24A16 16 0 1 1 24 8' fill='none' stroke='currentColor' stroke-width='3.5' "
    "stroke-linecap='round' opacity='.45'/>"
    "<circle cx='24' cy='24' r='9.5' fill='none' stroke='currentColor' stroke-width='3.5'/>"
    "<circle cx='24' cy='24' r='4' fill='currentColor'/></svg>"
)


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta name='color-scheme' content='light dark'>"
        f"<title>{html.escape(title)} · Vigía Digital</title>"
        "<link rel='stylesheet' href='/static/panel.css'>"
        "<link rel='icon' href='/static/favicon.svg' type='image/svg+xml'>"
        f"</head><body class='page'><main class='page-card'>{MARK_SVG}"
        f"<h1>{html.escape(title)}</h1>{body}</main></body></html>",
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


async def enrollment_form(request: Request) -> Response:
    master: Master = request.app.state.master
    code = request.query_params.get("codigo", "")
    try:
        station = master.stations.preview(code)
    except EnrollmentError as exc:
        return _page("Registro de estación", f"<p>{html.escape(str(exc))}.</p>"
                     "<p>Pide a Informática un enlace nuevo.</p>", status=400)
    return _page(
        "Registro de estación",
        f"<p>Este equipo quedará registrado como <strong>{html.escape(station.name)}</strong> "
        f"de la unidad <strong>{html.escape(master.config.unit_name)}</strong> y mostrará sus "
        "alertas sin que nadie inicie sesión.</p>"
        "<form method='post' action='/estacion/registro'>"
        f"<input type='hidden' name='codigo' value='{html.escape(code, quote=True)}'>"
        "<button type='submit' class='btn primary'>Registrar este equipo</button></form>",
    )


async def enroll(request: Request) -> Response:
    master: Master = request.app.state.master
    if not _origin_ok(request, master.config.web.public_url):
        return _page("Registro de estación", "<p>Origen no permitido.</p>", status=403)
    body = await request.body()
    if len(body) > MAX_BODY:
        return _page("Registro de estación", "<p>Petición demasiado grande.</p>", status=413)
    code = parse_qs(body.decode("utf-8", "replace")).get("codigo", [""])[0]
    try:
        _, token = master.stations.enroll(code)
    except EnrollmentError as exc:
        return _page("Registro de estación", f"<p>{html.escape(str(exc))}.</p>", status=400)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict",
        secure=master.config.web.cookie_secure, path="/",
    )
    return response


# --- Aplicación -----------------------------------------------------------------------


def create_app(
    master: Master,
    start_mqtt: Callable[[asyncio.Queue], Callable[[], None]] | None = None,
    tick_s: float = 1.0,
) -> Starlette:
    """`start_mqtt` recibe la cola de mensajes, arranca el cliente y devuelve cómo
    detenerlo. Sin él (pruebas), los mensajes se inyectan con `master.handle_message`."""

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(maxsize=10_000)
        stop_mqtt = start_mqtt(queue) if start_mqtt else (lambda: None)

        async def consume() -> None:
            while True:
                topic, payload = await queue.get()
                try:
                    await master.handle_message(topic, payload)
                except Exception:
                    log.exception("Error al procesar un mensaje de %s", topic)

        async def ticker() -> None:
            while True:
                try:
                    await master.tick()
                except Exception:
                    log.exception("Error en la revisión periódica")
                await asyncio.sleep(tick_s)

        tasks = [asyncio.create_task(consume()), asyncio.create_task(ticker())]
        if master.central_link:
            tasks.append(asyncio.create_task(master.central_link.run()))
        try:
            yield
        finally:
            stop_mqtt()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if master.central_link:
                await master.central_link.aclose()

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/salud", health),
            Route("/api/estado", state),
            Route("/api/alertas/{alert_id}/tomar", _alert_action(PinBody, _take),
                  methods=["POST"]),
            Route("/api/alertas/{alert_id}/cerrar", _alert_action(CloseBody, _close),
                  methods=["POST"]),
            Route("/estacion/registro", enrollment_form, methods=["GET"]),
            Route("/estacion/registro", enroll, methods=["POST"]),
            WebSocketRoute("/ws", websocket_endpoint),
            Mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static"),
        ],
        lifespan=lifespan,
    )
    app.state.master = master
    app.state.failures = FailureWindow(*STATION_FAILURES)
    app.add_middleware(SecurityHeaders, public_url=master.config.web.public_url)
    return app
