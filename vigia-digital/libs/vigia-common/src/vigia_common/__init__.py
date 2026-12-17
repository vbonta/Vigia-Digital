"""Contrato compartido entre los componentes de Vigía Digital.

Todo mensaje que viaja entre nodos, nodo maestro y servidor central se define aquí,
para que los tres lados validen exactamente lo mismo.
"""

from vigia_common.events import (
    SCHEMA_VERSION,
    BBox,
    CameraState,
    CameraStatus,
    DetectionEvent,
    EventType,
    Heartbeat,
    utcnow,
)
from vigia_common.ids import Slug, validate_slug

__all__ = [
    "SCHEMA_VERSION",
    "BBox",
    "CameraState",
    "CameraStatus",
    "DetectionEvent",
    "EventType",
    "Heartbeat",
    "Slug",
    "utcnow",
    "validate_slug",
]

__version__ = "0.1.0"
