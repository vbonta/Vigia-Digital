"""API del servidor central y panel de gestión, sobre Starlette.

Autenticación: cada petición a /api (salvo configuración y salud) trae
`Authorization: Bearer <token de acceso de Keycloak>`. El panel obtiene ese token con el
flujo de código con PKCE y lo guarda solo en memoria. No hay cookies de sesión propias,
así que no hay CSRF que defender: otra página no puede leer ni enviar el token.

Respuestas de error, según RFC 6750:
- 401 sin token, o con un token inválido o vencido (cabecera WWW-Authenticate);
- 403 con un token válido pero sin el rol o la unidad necesarios;
- 503 si no se pudo contactar a Keycloak para obtener sus claves.
El motivo exacto de un rechazo va a los registros, nunca al cliente.
"""

import asyncio
import logging
import mimetypes
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vigia_central import __version__
from vigia_central.access import (
    can_manage_roster,
    can_see_changes,
    can_see_roster,
    can_see_unit,
    visible_units,
)
from vigia_central.auth import ROLE_LABELS, InvalidToken, KeysUnavailable, Principal, TokenVerifier
from vigia_central.config import CentralConfig

if TYPE_CHECKING:
    from vigia_central.live import LiveHub, MasterLinks
    from vigia_central.store import RosterStore

log = logging.getLogger(__name__)

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff", ".woff")

STATIC_DIR = Path(__file__).parent / "static"
MAX_TOKEN_LENGTH = 16_384
NO_STORE = {"Cache-Control": "no-store"}

Endpoint = Callable[[Request, Principal], Awaitable[Response]]


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _error(status: int, message: str, www_authenticate: str | None = None) -> JSONResponse:
    headers = dict(NO_STORE)
    if www_authenticate:
        headers["WWW-Authenticate"] = www_authenticate
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > MAX_TOKEN_LENGTH:
        return None
    return token


def authenticated(endpoint: Endpoint) -> Callable[[Request], Awaitable[Response]]:
    """Verifica el token y entrega al endpoint quién hace la petición."""

    async def wrapper(request: Request) -> Response:
        token = _bearer(request)
        if token is None:
            return _error(401, "Debes iniciar sesión", 'Bearer realm="vigia"')
        verifier: TokenVerifier = request.app.state.verifier
        try:
            # La primera vez (o al rotar claves) se consulta a Keycloak: fuera del bucle.
            principal = await run_in_threadpool(verifier.verify, token)
        except KeysUnavailable as exc:
            log.warning("Sin claves de Keycloak: %s", exc)
            return _error(503, "No se pudo contactar al servidor de identidad")
        except InvalidToken as exc:
            log.info("Token rechazado: %s", exc)
            return _error(
                401, "Tu sesión no es válida o venció",
                'Bearer realm="vigia", error="invalid_token"',
            )
        return await endpoint(request, principal)

    return wrapper


def forbidden() -> JSONResponse:
    return _error(403, "No tienes permiso para esto",
                  'Bearer realm="vigia", error="insufficient_scope"')


class SecurityHeaders:
    """Cabeceras de seguridad en cada respuesta. El panel solo puede hablar con esta API
    y con Keycloak (para canjear el código y renovar el token)."""

    def __init__(self, app: ASGIApp, identity_origin: str) -> None:
        self.app = app
        self.headers = [
            (b"content-security-policy", (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                f"connect-src 'self' {identity_origin}; frame-ancestors 'none'; "
                "form-action 'self'; base-uri 'none'; object-src 'none'"
            ).encode()),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            # Sin referer hacia Keycloak ni otros sitios: la URL de retorno lleva el código.
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
            (b"cross-origin-opener-policy", b"same-origin"),
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + self.headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs) -> Response:  # noqa: ANN002, ANN003
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# --- Rutas ----------------------------------------------------------------------------


async def index(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


async def public_config(request: Request) -> JSONResponse:
    """Lo que el panel necesita para iniciar sesión. No contiene secretos: el cliente
    vigia-panel es público y se protege con PKCE y direcciones de retorno fijas."""
    config: CentralConfig = request.app.state.config
    issuer = config.oidc.issuer.rstrip("/")
    endpoints = f"{issuer}/protocol/openid-connect"
    return JSONResponse(
        {
            "hospital": config.hospital_name,
            "issuer": issuer,
            "client_id": config.oidc.panel_client_id,
            "authorization_endpoint": f"{endpoints}/auth",
            "token_endpoint": f"{endpoints}/token",
            "end_session_endpoint": f"{endpoints}/logout",
            "account_url": f"{issuer}/account",
            "redirect_uri": config.web.public_url.rstrip("/") + "/",
            "idle_logout_min": config.web.idle_logout_min,
            "zona_horaria": config.timezone,
            "version": __version__,
        },
        headers=NO_STORE,
    )


async def health(request: Request) -> JSONResponse:
    verifier: TokenVerifier = request.app.state.verifier
    keys_ok = await run_in_threadpool(verifier.keys.ensure_loaded)
    db_ok = await run_in_threadpool(_database_ok, request.app.state.store)
    ok = keys_ok and db_ok
    body = {"estado": "ok" if ok else "degradado",
            "identidad": "ok" if keys_ok else "sin claves",
            "base": "ok" if db_ok else "sin conexión"}
    return JSONResponse(body, status_code=200 if ok else 503, headers=NO_STORE)


def _database_ok(store: "RosterStore") -> bool:
    try:
        with store.db.transaction() as conn:
            conn.execute("SELECT 1 AS ok").fetchone()
        return True
    except Exception:  # noqa: BLE001 - cualquier falla de la base cuenta como caída
        log.warning("La base de datos no responde", exc_info=True)
        return False


def _unit_view(config: CentralConfig, unit_id: str) -> dict[str, str]:
    return {"id": unit_id, "nombre": config.unit_name(unit_id) or unit_id}


@authenticated
async def me(request: Request, principal: Principal) -> JSONResponse:
    config: CentralConfig = request.app.state.config
    hospital_units = [unit.id for unit in config.units]
    foreign = [unit for unit in principal.units if unit not in hospital_units]
    if foreign:
        log.warning("%s pertenece a unidades que este hospital no tiene: %s",
                    principal.username, ", ".join(foreign))
    return JSONResponse(
        {
            "usuario": principal.username,
            "nombre": principal.name,
            "correo": principal.email,
            "roles": [
                {"id": role.value, "nombre": ROLE_LABELS[role]}
                for role in sorted(principal.roles, key=lambda r: list(ROLE_LABELS).index(r))
            ],
            "unidades": [_unit_view(config, u) for u in principal.units if u in hospital_units],
            "unidades_visibles": [
                _unit_view(config, u) for u in visible_units(principal, hospital_units)
            ],
            "unidades_desconocidas": foreign,
            "hospital": config.hospital_name,
            "aplicacion": principal.client,
            "sesion_vence": principal.expires_at,
            "ve_planilla": [
                u for u in hospital_units if can_see_roster(principal, u, hospital_units)],
            "gestiona_planilla": [u for u in hospital_units if can_manage_roster(principal, u)],
            "ve_cambios": [
                u for u in hospital_units if can_see_changes(principal, u, hospital_units)],
        },
        headers=NO_STORE,
    )


@authenticated
async def units(request: Request, principal: Principal) -> JSONResponse:
    config: CentralConfig = request.app.state.config
    hospital_units = [unit.id for unit in config.units]
    return JSONResponse(
        [_unit_view(config, u) for u in visible_units(principal, hospital_units)],
        headers=NO_STORE,
    )


@authenticated
async def unit_detail(request: Request, principal: Principal) -> JSONResponse:
    config: CentralConfig = request.app.state.config
    unit_id = request.path_params["unit_id"]
    hospital_units = [unit.id for unit in config.units]
    if unit_id not in hospital_units:
        # Igual que sin permiso: no se revela qué unidades existen.
        return forbidden()
    if not can_see_unit(principal, unit_id, hospital_units):
        log.info("%s intentó ver la unidad %s sin permiso", principal.username, unit_id)
        return forbidden()
    return JSONResponse(_unit_view(config, unit_id), headers=NO_STORE)


async def api_not_found(request: Request) -> JSONResponse:
    return _error(404, "No existe")


def create_app(
    config: CentralConfig,
    verifier: TokenVerifier,
    store: "RosterStore",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    live: "LiveHub | None" = None,
    links: "MasterLinks | None" = None,
    watch_s: float = 5.0,
) -> Starlette:
    from vigia_central.live import LiveHub, MasterLinks
    from vigia_central.web_live import routes as live_routes
    from vigia_central.web_roster import routes as roster_routes

    live = live or LiveHub()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async def watch() -> None:
            while True:
                await asyncio.sleep(watch_s)
                live.check_offline()

        task = asyncio.create_task(watch())
        try:
            yield
        finally:
            task.cancel()

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/configuracion", public_config),
            Route("/api/salud", health),
            Route("/api/yo", me),
            Route("/api/unidades", units),
            Route("/api/unidades/{unit_id}", unit_detail),
            *roster_routes(),
            *live_routes(),
            Route("/api/{rest:path}", api_not_found),
            Mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static"),
        ],
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.verifier = verifier
    app.state.store = store
    app.state.clock = clock
    app.state.live = live
    app.state.links = links or MasterLinks(store.db, clock)
    app.add_middleware(SecurityHeaders, identity_origin=origin_of(config.oidc.issuer))
    return app
