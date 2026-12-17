"""Configuración del servidor central, cargada desde YAML y validada al arrancar."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from vigia_common import Slug


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OidcConfig(_Section):
    issuer: str = "http://localhost:8080/realms/vigia"
    """Emisor de los tokens: la dirección del reino en Keycloak, tal como la ve el navegador."""
    audience: str = "vigia-api"
    """Los tokens deben estar dirigidos a esta API (claim aud)."""
    clients: list[str] = Field(default_factory=lambda: ["vigia-panel"], min_length=1)
    """Aplicaciones que pueden llamar a la API (claim azp). La app Android se suma en la
    etapa 3."""
    panel_client_id: str = "vigia-panel"
    jwks_url: str | None = None
    """Por defecto, {issuer}/protocol/openid-connect/certs."""
    leeway_s: int = Field(default=30, ge=0, le=120)
    """Tolerancia de reloj entre Keycloak y este servidor."""

    @model_validator(mode="after")
    def _check(self) -> "OidcConfig":
        if not self.issuer.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError("El emisor debe usar HTTPS (http solo para localhost)")
        if self.panel_client_id not in self.clients:
            raise ValueError("panel_client_id debe estar entre los clients permitidos")
        return self

    @property
    def certs_url(self) -> str:
        return self.jwks_url or f"{self.issuer.rstrip('/')}/protocol/openid-connect/certs"


class WebConfig(_Section):
    host: str = "127.0.0.1"
    port: int = Field(default=8100, ge=1, le=65535)
    public_url: str = "http://localhost:8100"
    """Debe coincidir con las direcciones de retorno del cliente vigia-panel en Keycloak."""
    idle_logout_min: int = Field(default=15, ge=1, le=240)
    """Sin teclado ni mouse durante este tiempo, el panel cierra la sesión en Keycloak.
    Pensado para computadores compartidos de la unidad."""


class UnitConfig(_Section):
    id: Slug
    name: str = Field(min_length=1, max_length=60)


class CentralConfig(_Section):
    hospital_id: Slug
    hospital_name: str = Field(min_length=1, max_length=80)
    oidc: OidcConfig = OidcConfig()
    web: WebConfig = WebConfig()
    units: list[UnitConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_units(self) -> "CentralConfig":
        ids = [unit.id for unit in self.units]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"Unidades repetidas: {', '.join(repeated)}")
        return self

    def unit_name(self, unit_id: str) -> str | None:
        return next((unit.name for unit in self.units if unit.id == unit_id), None)


def load_config(path: str | Path) -> CentralConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("El archivo de configuración debe ser un objeto YAML")
    return CentralConfig.model_validate(raw)
