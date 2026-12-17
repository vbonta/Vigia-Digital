"""Identificadores legibles (slugs) para hospitales, unidades, nodos, cámaras, salas y camas.

Los slugs forman parte de los tópicos MQTT. Restringirlos a minúsculas, dígitos y guiones
impide que un identificador mal formado inyecte comodines (`+`, `#`) o niveles (`/`)
en un tópico y termine leyendo o escribiendo donde no debe.
"""

import re
from typing import Annotated

from pydantic import StringConstraints

SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"
_SLUG_RE = re.compile(SLUG_PATTERN)

Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN)]


def validate_slug(value: str) -> str:
    """Devuelve el slug si es válido; si no, lanza ValueError."""
    if not _SLUG_RE.fullmatch(value):
        raise ValueError(
            f"Identificador inválido: {value!r}. "
            "Usa minúsculas, dígitos y guiones (máximo 63 caracteres)."
        )
    return value
