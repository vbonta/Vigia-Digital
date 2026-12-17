"""Configuración del nodo, cargada desde YAML y validada al arrancar.

Si algo está mal configurado, el nodo no arranca y dice qué corregir. Es preferible
a un nodo que arranca y vigila a medias.
"""

import os
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vigia_common import Slug

_ENV_VAR = re.compile(r"\$\{([A-Z0-9_]+)\}")
_WEBCAM = re.compile(r"^webcam:(\d{1,2})$")

Coordinate = Annotated[float, Field(ge=0.0, le=1.0)]
Zone = Annotated[list[tuple[Coordinate, Coordinate]], Field(min_length=3, max_length=32)]
"""Polígono en coordenadas normalizadas de la imagen (0 a 1), de 3 a 32 vértices."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MqttConfig(_Section):
    host: str = "localhost"
    port: int = Field(default=1883, ge=1, le=65535)
    tls: bool = False
    ca_file: Path | None = None
    cert_file: Path | None = None
    key_file: Path | None = None
    keepalive_s: int = Field(default=30, ge=5, le=600)

    @model_validator(mode="after")
    def _tls_files(self) -> "MqttConfig":
        if self.tls and not (self.ca_file and self.cert_file and self.key_file):
            raise ValueError("Con tls: true hay que indicar ca_file, cert_file y key_file")
        return self


class DetectorConfig(_Section):
    # Valores por defecto elegidos con tools/evaluar.py sobre los 70 clips de UR Fall:
    # el modelo de detección sin seguimiento, con geometric-v2, iguala el F1 de la tesis
    # (0,83) con menos falsas alarmas (4 de 40 contra 7 de 40).
    model: str = "yolo26n.pt"
    """Modelo de detección (p. ej., yolo26n.pt) o de pose (p. ej., yolo26n-pose.pt).
    La prevención (etapa 6) necesitará puntos clave, es decir, un modelo de pose."""
    confidence: float = Field(default=0.15, gt=0.0, lt=1.0)
    image_size: int = Field(default=640, ge=160, le=1920)
    device: str = "cpu"
    tracking: bool = False
    """Seguimiento ByteTrack. Sin él no hay identificadores por persona, pero llegan al
    criterio también las detecciones débiles que el seguimiento descarta."""


class CriterionConfig(_Section):
    name: Literal["geometric-v1", "geometric-v2"] = "geometric-v2"

    # Comunes. Las proporciones son ancho/alto de la caja en píxeles: valen igual en
    # cámaras 4:3 y 16:9. (Hasta la versión 0.1 se medían en coordenadas normalizadas;
    # en 640×480 los umbrales de entonces, 1,0 / 0,9 / 0,5, equivalen a los de ahora.)
    min_aspect_ratio: float = Field(default=1.33, gt=0.0)
    """Ancho/alto desde el cual una persona se considera horizontal."""
    exit_aspect_ratio: float = Field(default=1.2, gt=0.0)
    cooldown_s: float = Field(default=30.0, ge=0.0)
    min_score: float = Field(default=0.0, ge=0.0, lt=1.0)
    """Descarta detecciones con confianza menor. 0 = usar todas las del detector."""

    # geometric-v1
    min_duration_s: float = Field(default=0.5, ge=0.0, le=10.0)
    track_ttl_s: float = Field(default=3.0, gt=0.0)

    # geometric-v2. Valores elegidos con tools/barrido.py (243 combinaciones, validación
    # cruzada en dos mitades) sobre los 70 clips de UR Fall: 25 de 30 caídas y 2 de 40
    # falsas alarmas (F1 0,88). Donde varios valores daban lo mismo, se eligió el más
    # robusto: 3 cuadros de confirmación en vez de 2 y el corte tolerado intermedio.
    upright_aspect_ratio: float = Field(default=0.67, gt=0.0)
    """Bajo esta proporción, la persona se considera de pie."""
    transition_window_s: float = Field(default=1.0, gt=0.0, le=10.0)
    """Si alguien estuvo de pie hasta este tiempo antes, hubo transición (posible caída)."""
    confirm_after_transition_s: float = Field(default=0.2, ge=0.0, le=10.0)
    confirm_without_transition_s: float = Field(default=2.0, ge=0.0, le=30.0)
    max_gap_s: float = Field(default=1.0, ge=0.0, le=5.0)
    """Cortes del detector más breves que esto no interrumpen un episodio horizontal."""

    # Zonas de cama (ambos criterios)
    bed_overlap: float = Field(default=0.5, gt=0.0, le=1.0)
    """Fracción de la caja dentro de una zona de cama para considerar que está en la cama."""

    @model_validator(mode="after")
    def _coherent(self) -> "CriterionConfig":
        if self.exit_aspect_ratio > self.min_aspect_ratio:
            raise ValueError("exit_aspect_ratio no puede ser mayor que min_aspect_ratio")
        if self.upright_aspect_ratio >= self.min_aspect_ratio:
            raise ValueError("upright_aspect_ratio debe ser menor que min_aspect_ratio")
        return self


class ProcessingConfig(_Section):
    target_fps: float = Field(default=10.0, gt=0.0, le=30.0)
    degraded_fps: float = Field(default=5.0, ge=0.0)


class CameraConfig(_Section):
    id: Slug
    room_id: Slug
    bed_id: Slug | None = None
    source: str = Field(min_length=1)
    """URL RTSP o HTTP, ruta a un archivo de video, o `webcam:0` para una cámara USB."""
    realtime: bool = True
    loop: bool = False
    bed_zones: list[Zone] = Field(default_factory=list, max_length=8)
    """Colchones visibles en esta cámara. Dibújalos con tools/zonas.py."""

    @field_validator("source")
    @classmethod
    def check_source(cls, value: str) -> str:
        if value.startswith("webcam") and not _WEBCAM.match(value):
            raise ValueError("Para una cámara USB usa webcam:0, webcam:1, etc.")
        return value

    @property
    def is_webcam(self) -> bool:
        return _WEBCAM.match(self.source) is not None

    @property
    def is_stream(self) -> bool:
        """Fuente en vivo (cámara IP o USB), a diferencia de un archivo."""
        return self.is_webcam or self.source.startswith(
            ("rtsp://", "rtsps://", "http://", "https://")
        )

    @property
    def capture_target(self) -> str | int:
        """Lo que recibe cv2.VideoCapture: el número de la cámara USB, o la fuente tal cual."""
        match = _WEBCAM.match(self.source)
        return int(match.group(1)) if match else self.source

    @property
    def safe_source(self) -> str:
        """La fuente sin credenciales, para registros y mensajes."""
        return redact_url(self.source)


class NodeConfig(_Section):
    hospital_id: Slug
    unit_id: Slug
    node_id: Slug
    mqtt: MqttConfig = MqttConfig()
    detector: DetectorConfig = DetectorConfig()
    criterion: CriterionConfig = CriterionConfig()
    processing: ProcessingConfig = ProcessingConfig()
    heartbeat_interval_s: float = Field(default=5.0, gt=0.0, le=300.0)
    spool_dir: Path = Path("./spool")
    cameras: list[CameraConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_cameras(self) -> "NodeConfig":
        ids = [camera.id for camera in self.cameras]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"Cámaras repetidas: {', '.join(repeated)}")
        return self


def expand_env(value: str, environ: dict[str, str] | None = None) -> str:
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


def load_config(path: str | Path, environ: dict[str, str] | None = None) -> NodeConfig:
    """Lee y valida la configuración. Las fuentes de cámara admiten ${VARIABLE}."""
    # utf-8-sig: acepta archivos guardados con BOM por el Bloc de notas o PowerShell 5.
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("El archivo de configuración debe ser un objeto YAML")
    for camera in raw.get("cameras") or []:
        if isinstance(camera, dict) and isinstance(camera.get("source"), str):
            camera["source"] = expand_env(camera["source"], environ)
    return NodeConfig.model_validate(raw)
