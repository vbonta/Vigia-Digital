"""Configuración del nodo maestro, cargada desde YAML y validada al arrancar.

Define la estructura de la unidad (salas y camas), la conexión al broker MQTT, el panel
web, la baliza y los parámetros de seguridad. Las claves vienen de variables de entorno
con la forma ${NOMBRE}; nunca se escriben en el archivo.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from vigia_common import Slug
from vigia_common.env import expand_env


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BedConfig(_Section):
    id: Slug
    name: str = Field(min_length=1, max_length=40)


class RoomConfig(_Section):
    id: Slug
    name: str = Field(min_length=1, max_length=40)
    beds: list[BedConfig] = Field(default_factory=list, max_length=12)


class MqttConfig(_Section):
    host: str = "localhost"
    port: int = Field(default=1883, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    """Admite ${VARIABLE}."""
    client_id: str | None = None
    """Por defecto, maestro-{unidad}. Debe ser estable: la sesión persistente depende de él."""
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


class WebConfig(_Section):
    host: str = "127.0.0.1"
    """Dirección donde escucha el panel. 0.0.0.0 para atender a la estación por la red."""
    port: int = Field(default=8000, ge=1, le=65535)
    public_url: str = "http://localhost:8000"
    """Dirección con la que la estación llega al maestro; se usa en el enlace de registro."""
    cookie_secure: bool = True
    """La cookie de la estación solo viaja por HTTPS. Desactívalo solo en el laboratorio,
    mientras no haya TLS (etapa 2)."""


class BeaconConfig(_Section):
    kind: Literal["ninguna", "http"] = "ninguna"
    """`http`: un relé IP que se enciende y apaga visitando una URL (p. ej., Shelly)."""
    on_url: str | None = None
    off_url: str | None = None
    timeout_s: float = Field(default=2.0, gt=0.0, le=10.0)
    resend_s: float = Field(default=30.0, ge=5.0, le=600.0)
    """Reenvía el estado cada tanto, por si el relé se reinició."""

    @model_validator(mode="after")
    def _urls(self) -> "BeaconConfig":
        if self.kind == "http" and not (self.on_url and self.off_url):
            raise ValueError("Una baliza http necesita on_url y off_url")
        for url in (self.on_url, self.off_url):
            if url and not url.startswith(("http://", "https://")):
                raise ValueError("Las URLs de la baliza deben empezar con http:// o https://")
        return self


class AlertsConfig(_Section):
    escalate_sound_after_s: int = Field(default=60, ge=10, le=600)
    """Si nadie toma una caída en este tiempo, el sonido de la estación sube de nivel."""
    show_closed_hours: float = Field(default=12.0, ge=0.0, le=72.0)
    """Cuántas horas atrás muestra el panel las alertas ya cerradas."""
    same_incident_gap_s: int = Field(default=120, ge=30, le=1800)
    """Un evento de una cámara cuya alerta ya está tomada se suma a ella si el anterior
    llegó hace menos de esto (la persona sigue en el suelo). Si no, es otra caída y abre
    una alerta nueva con sonido."""
    remind_close_after_min: int = Field(default=10, ge=1, le=240)
    """Una alerta tomada y sin cerrar pasado este tiempo pide en el panel que la cierren."""


class SecurityConfig(_Section):
    pin_pepper_file: Path = Path("./data/pin_pepper.key")
    """Secreto que se mezcla con cada PIN antes del hash. Guárdalo fuera de la base de
    datos y de sus respaldos: sin él, una copia robada de la base no sirve para adivinar
    los PIN."""
    pin_max_attempts: int = Field(default=5, ge=3, le=10)
    pin_lockout_s: int = Field(default=300, ge=30, le=3600)
    """Primer bloqueo; cada bloqueo siguiente dura el doble, hasta una hora."""
    enrollment_ttl_s: int = Field(default=900, ge=60, le=86400)


class CentralLinkConfig(_Section):
    """Enlace con el servidor central del hospital: el maestro le envía sus alertas y recibe
    las acciones hechas desde la app. Sin esta sección, el maestro trabaja solo."""

    url: str
    """Dirección del servidor central, p. ej. http://localhost:8100."""
    token: str = Field(min_length=20, repr=False)
    """Lo entrega `vigia-central maestro enlazar`. Escribe ${VARIABLE}: nunca en el archivo."""
    timeout_s: float = Field(default=10.0, gt=0.0, le=60.0)
    wait_s: int = Field(default=25, ge=5, le=55)
    """Cuánto espera cada consulta de órdenes nuevas (espera larga)."""

    @model_validator(mode="after")
    def _url(self) -> "CentralLinkConfig":
        if not self.url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError("El servidor central debe usar HTTPS (http solo para localhost)")
        return self


class MasterConfig(_Section):
    hospital_id: Slug
    unit_id: Slug
    unit_name: str = Field(min_length=1, max_length=60)
    database: Path = Path("./data/maestro.db")
    mqtt: MqttConfig = MqttConfig()
    web: WebConfig = WebConfig()
    beacon: BeaconConfig = BeaconConfig()
    alerts: AlertsConfig = AlertsConfig()
    security: SecurityConfig = SecurityConfig()
    central: CentralLinkConfig | None = None
    rooms: list[RoomConfig] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _unique_ids(self) -> "MasterConfig":
        rooms = [room.id for room in self.rooms]
        beds = [bed.id for room in self.rooms for bed in room.beds]
        for kind, ids in (("Salas", rooms), ("Camas", beds)):
            repeated = sorted({i for i in ids if ids.count(i) > 1})
            if repeated:
                raise ValueError(f"{kind} repetidas: {', '.join(repeated)}")
        return self

    @property
    def mqtt_client_id(self) -> str:
        return self.mqtt.client_id or f"maestro-{self.unit_id}"

    def room_name(self, room_id: str) -> str:
        return next((room.name for room in self.rooms if room.id == room_id), room_id)

    def bed_name(self, bed_id: str | None) -> str | None:
        if bed_id is None:
            return None
        beds = (bed for room in self.rooms for bed in room.beds)
        return next((bed.name for bed in beds if bed.id == bed_id), bed_id)


def load_config(path: str | Path, environ: dict[str, str] | None = None) -> MasterConfig:
    """Lee y valida la configuración. La clave MQTT y las URLs de la baliza admiten
    ${VARIABLE}."""
    # utf-8-sig: acepta archivos guardados con BOM por el Bloc de notas o PowerShell 5.
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("El archivo de configuración debe ser un objeto YAML")
    for section, keys in (("mqtt", ("password",)), ("beacon", ("on_url", "off_url")),
                          ("central", ("token",))):
        values = raw.get(section)
        if isinstance(values, dict):
            for key in keys:
                if isinstance(values.get(key), str):
                    values[key] = expand_env(values[key], environ)
    return MasterConfig.model_validate(raw)
