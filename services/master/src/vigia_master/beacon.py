"""Baliza de pasillo: una luz que se enciende mientras haya una caída que nadie ha tomado.

Se controla con un relé IP en la red local (por ejemplo, un Shelly 1): visitar una URL lo
enciende y otra lo apaga. Funciona sin internet. Solo las caídas encienden la baliza;
los avisos de riesgo nunca lo hacen, para no gastar su efecto.

El maestro reenvía el estado cada `resend_s` segundos por si el relé se reinició, y
muestra en el panel si la baliza no responde: una baliza que no enciende debe notarse.
"""

import asyncio
import base64
import logging
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from vigia_common.env import redact_url

log = logging.getLogger(__name__)


class Relay(Protocol):
    def set(self, on: bool) -> None:
        """Bloqueante. Lanza una excepción si el relé no confirma."""


class HttpRelay:
    """Relé que se maneja con dos URLs. Admite usuario y clave en la URL (Basic)."""

    def __init__(
        self,
        on_url: str,
        off_url: str,
        timeout_s: float = 2.0,
        opener: Callable[..., object] = urllib.request.urlopen,
    ) -> None:
        self._requests = {True: _request(on_url), False: _request(off_url)}
        self._safe = {True: redact_url(on_url), False: redact_url(off_url)}
        self._timeout = timeout_s
        self._open = opener

    def set(self, on: bool) -> None:
        with self._open(self._requests[on], timeout=self._timeout) as response:  # type: ignore[attr-defined]
            if response.status >= 400:
                raise OSError(f"El relé respondió {response.status} a {self._safe[on]}")


def _request(url: str) -> urllib.request.Request:
    """urllib no acepta usuario y clave dentro de la URL: se pasan como cabecera."""
    parts = urlsplit(url)
    headers = {}
    if parts.username is not None:
        credentials = f"{parts.username}:{parts.password or ''}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(credentials).decode("ascii")
        host = parts.hostname or ""
        netloc = f"{host}:{parts.port}" if parts.port else host
        url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310 - URL de config


@dataclass(frozen=True, slots=True)
class BeaconStatus:
    configured: bool
    on: bool
    error: str | None


class BeaconController:
    def __init__(
        self,
        relay: Relay | None,
        resend_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._relay = relay
        self._resend_s = resend_s
        self._clock = clock
        self._desired = False
        self._applied: bool | None = None
        self._last_sent: float | None = None
        self._error: str | None = None
        self._lock = asyncio.Lock()

    async def apply(self, on: bool) -> None:
        """Lleva el relé al estado pedido. Reenvía aunque no cambie si pasó `resend_s`."""
        async with self._lock:
            self._desired = on
            if self._relay is None:
                return
            due = self._last_sent is None or self._clock() - self._last_sent >= self._resend_s
            if self._applied == on and self._error is None and not due:
                return
            try:
                await asyncio.to_thread(self._relay.set, on)
            except Exception as exc:  # noqa: BLE001 - cualquier falla del relé se informa
                if self._error is None:
                    log.error("La baliza no responde: %s", exc)
                self._error = "La baliza no responde"
                self._applied = None
            else:
                if self._error is not None:
                    log.info("La baliza volvió a responder")
                self._error = None
                self._applied = on
            self._last_sent = self._clock()

    def status(self) -> BeaconStatus:
        return BeaconStatus(configured=self._relay is not None, on=self._desired, error=self._error)
