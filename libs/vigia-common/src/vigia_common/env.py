"""Utilidades para archivos de configuración: claves desde el entorno y URLs sin credenciales."""

import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

_ENV_VAR = re.compile(r"\$\{([A-Z0-9_]+)\}")


def expand_env(value: str, environ: Mapping[str, str] | None = None) -> str:
    """Reemplaza ${VARIABLE} por su valor. Falla si la variable no existe."""
    env = os.environ if environ is None else environ

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in env:
            raise ValueError(f"Falta la variable de entorno {name}")
        return env[name]

    return _ENV_VAR.sub(_replace, value)


def redact_url(url: str) -> str:
    """Oculta usuario y clave de una URL (rtsp://usuario:clave@host → rtsp://***@host)."""
    parts = urlsplit(url)
    if not parts.netloc or "@" not in parts.netloc:
        return url
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))
