"""Mensajes que publican los nodos de detección.

Reglas del contrato:
- Ningún mensaje lleva imágenes ni datos de pacientes. Una captura se referencia por un
  identificador local (`snapshot_ref`) y se pide al nodo solo cuando alguien autorizado la ve.
- Todas las horas viajan en UTC y con zona horaria explícita.
- Los modelos rechazan campos desconocidos, para detectar a tiempo versiones incompatibles.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vigia_common.ids import Slug

SCHEMA_VERSION = 1


def utcnow() -> datetime:
    """Hora actual en UTC, con zona horaria."""
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("La hora debe incluir zona horaria")
    return value.astimezone(UTC)


class _Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EventType(StrEnum):
    """Tipos de evento, de mayor a menor prioridad."""

    FALL = "fall"
    """Persona en el suelo tras una caída. Alerta crítica, con escalamiento."""

    IMMINENT_RISK = "imminent_risk"
    """Señal previa en una cama de riesgo alto (p. ej., sentarse al borde de noche)."""

    RISK_SIGNAL = "risk_signal"
    """Señal de riesgo menor. Solo panel y reportes."""


class BBox(_Message):
    """Recuadro de una persona, en coordenadas normalizadas (0 a 1).

    Normalizar hace que el contrato no dependa de la resolución de cada cámara.
    """

    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)
    x2: float = Field(ge=0.0, le=1.0)
    y2: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_order(self) -> "BBox":
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("El recuadro debe cumplir x1 < x2 e y1 < y2")
        return self

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def aspect_ratio(self) -> float:
        """Ancho dividido por alto, en coordenadas normalizadas.

        No es la proporción en píxeles: para eso hay que multiplicar por el ancho/alto de
        la imagen (por ejemplo, 16/9 en una cámara de 1280×720).
        """
        return self.width / self.height


class DetectionEvent(_Message):
    """Un evento detectado por un nodo en una cámara."""

    schema_version: Literal[1] = SCHEMA_VERSION
    event_id: UUID = Field(default_factory=uuid4)
    type: EventType
    hospital_id: Slug
    unit_id: Slug
    node_id: Slug
    camera_id: Slug
    room_id: Slug
    bed_id: Slug | None = None
    occurred_at: datetime
    confidence: float = Field(ge=0.0, le=1.0)
    track_id: int | None = Field(default=None, ge=0)
    bbox: BBox | None = None
    detector: str = Field(min_length=1, max_length=64)
    """Modelo usado, p. ej. 'yolo26n-pose'."""
    criterion: str = Field(min_length=1, max_length=64)
    """Criterio que decidió el evento, p. ej. 'geometric-v1'."""
    snapshot_ref: str | None = Field(default=None, max_length=128)
    """Identificador local de la captura cifrada. Nunca la imagen."""

    check_occurred_at = field_validator("occurred_at")(_ensure_utc)


class CameraState(StrEnum):
    ONLINE = "online"
    DEGRADED = "degraded"
    """Recibe video, pero por debajo de los cuadros por segundo esperados."""
    OFFLINE = "offline"


class CameraStatus(_Message):
    camera_id: Slug
    room_id: Slug
    """Sala que vigila la cámara: con esto el maestro sabe qué salas tienen cobertura."""
    bed_id: Slug | None = None
    state: CameraState
    fps: float = Field(ge=0.0)
    last_frame_at: datetime | None = None
    error: str | None = Field(default=None, max_length=200)
    """Mensaje breve. Nunca credenciales ni direcciones RTSP completas."""

    @field_validator("last_frame_at")
    @classmethod
    def _utc_optional(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _ensure_utc(value)


class Heartbeat(_Message):
    """Latido periódico de un nodo. Si deja de llegar, sus salas quedan 'sin cobertura'."""

    schema_version: Literal[1] = SCHEMA_VERSION
    hospital_id: Slug
    unit_id: Slug
    node_id: Slug
    sent_at: datetime
    interval_s: float = Field(gt=0.0, le=300.0)
    """Cada cuánto envía latidos este nodo; el receptor lo usa para saber cuándo alarmarse."""
    software_version: str = Field(min_length=1, max_length=32)
    uptime_s: float = Field(ge=0.0)
    cameras: tuple[CameraStatus, ...] = ()
    cpu_percent: float | None = Field(default=None, ge=0.0, le=100.0)

    check_sent_at = field_validator("sent_at")(_ensure_utc)
