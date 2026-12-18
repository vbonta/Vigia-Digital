"""Enlace del nodo maestro con el servidor central del hospital.

Siempre es el maestro el que llama: así el servidor central no necesita entrar a la red de
la unidad, y si el enlace se corta la unidad sigue funcionando sola (la estación y la
baliza no dependen de él). Dos tareas en paralelo:

- Envío: cada vez que cambian las alertas, y al menos cada 15 segundos, el maestro manda
  al servidor central el estado de sus alertas (POST /api/maestro/estado).
- Órdenes: el maestro pregunta por órdenes nuevas con espera larga
  (GET /api/maestro/comandos?espera=25); el servidor responde apenas llega una (por
  ejemplo, «tomar» desde la app) o al cumplirse la espera. El maestro la aplica y devuelve
  el resultado.

Si algo falla, reintenta con esperas crecientes (1, 2, 4… hasta 30 segundos) y la estación
muestra un aviso. El token de la unidad viaja en la cabecera Authorization; en la etapa de
endurecimiento se suma mTLS.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import httpx

from vigia_master.config import CentralLinkConfig

if TYPE_CHECKING:
    from vigia_master.app import Master

log = logging.getLogger(__name__)

KEEPALIVE_S = 15.0
MAX_BACKOFF_S = 30.0


class CentralLink:
    def __init__(
        self,
        master: "Master",
        config: CentralLinkConfig,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        keepalive_s: float = KEEPALIVE_S,
    ) -> None:
        self._master = master
        self._config = config
        self._client = client or httpx.AsyncClient(
            base_url=config.url.rstrip("/"),
            timeout=config.timeout_s,
            headers={"Authorization": f"Bearer {config.token}"},
        )
        self._sleep = sleep
        self._keepalive_s = keepalive_s
        self._dirty = asyncio.Event()
        self.connected = False
        self.last_error: str | None = None

    def notify(self) -> None:
        """Hay cambios: el envío se adelanta."""
        self._dirty.set()

    async def run(self) -> None:
        await asyncio.gather(self._push_loop(), self._command_loop())

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- Estado -----------------------------------------------------------------------

    def _ok(self) -> None:
        if not self.connected:
            log.info("Enlace con el servidor central establecido")
        self.connected = True
        self.last_error = None

    def _fail(self, error: Exception) -> None:
        message = _describe(error)
        if self.connected or self.last_error != message:
            log.warning("Enlace con el servidor central: %s", message)
        self.connected = False
        self.last_error = message

    async def push_once(self) -> None:
        response = await self._client.post("/api/maestro/estado",
                                           json=self._master.central_snapshot())
        response.raise_for_status()
        self._ok()

    async def _push_loop(self) -> None:
        delay = 1.0
        self._dirty.set()
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._dirty.wait(), timeout=self._keepalive_s)
            self._dirty.clear()
            try:
                await self.push_once()
                delay = 1.0
            except httpx.HTTPError as exc:
                self._fail(exc)
                self._dirty.set()  # se reintenta con el estado más reciente
                await self._sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_S)

    # --- Órdenes ----------------------------------------------------------------------

    async def poll_once(self) -> int:
        """Una consulta de órdenes. Devuelve cuántas aplicó."""
        wait = self._config.wait_s
        response = await self._client.get(
            "/api/maestro/comandos", params={"espera": wait},
            timeout=wait + self._config.timeout_s,
        )
        response.raise_for_status()
        commands: list[dict[str, Any]] = response.json().get("comandos", [])
        for command in commands:
            result = await self._master.apply_remote(command)
            reply = await self._client.post(
                f"/api/maestro/comandos/{command['id']}/resultado", json=result)
            reply.raise_for_status()
        self._ok()
        return len(commands)

    async def _command_loop(self) -> None:
        delay = 1.0
        while True:
            try:
                await self.poll_once()
                delay = 1.0
            except httpx.HTTPError as exc:
                self._fail(exc)
                await self._sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_S)
            except (KeyError, TypeError, ValueError) as exc:
                log.error("Orden mal formada del servidor central: %s", exc)
                await self._sleep(delay)


def _describe(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in (401, 403):
            return "el servidor central rechazó el token de la unidad"
        return f"el servidor central respondió {status}"
    if isinstance(error, httpx.TimeoutException):
        return "el servidor central no responde"
    if isinstance(error, httpx.ConnectError):
        return "no se pudo conectar con el servidor central"
    if isinstance(error, httpx.TransportError):
        return "se cortó la conexión con el servidor central"
    return type(error).__name__
