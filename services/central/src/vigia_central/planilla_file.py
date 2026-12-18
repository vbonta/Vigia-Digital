"""La planilla de una unidad escrita como archivo YAML (ver planilla-demo.yaml).

Es la forma de definir la planilla mientras el panel no tenga sus formularios: el archivo
se revisa, se guarda donde la coordinación quiera y se carga con
`vigia-central planilla cargar archivo.yaml`. Cargarlo de nuevo deja la planilla igual al
archivo; las ausencias y los reemplazos ya registrados no se tocan.
"""

from datetime import date, time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from vigia_central.roster import (
    OFF,
    RosterSettings,
    Rotation,
    ShiftRole,
    ShiftType,
    Team,
)
from vigia_central.store import RosterSetup, StaffSpec
from vigia_common import Slug

ShiftCode = str


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _parse_time(value: Any) -> Any:
    # YAML 1.1 lee 20:00 sin comillas como el número 1200 (base 60): se recupera la hora.
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 24 * 60:
        hours, minutes = divmod(value, 60)
        return time(hours, minutes)
    return value


class ShiftTypeFile(_Strict):
    codigo: ShiftCode = Field(pattern=r"^[A-Z][A-Z0-9]{0,3}$")
    nombre: str = Field(min_length=1, max_length=40)
    inicio: time
    termino: time

    _times = field_validator("inicio", "termino", mode="before")(_parse_time)


class RotationFile(_Strict):
    id: Slug
    nombre: str = Field(min_length=1, max_length=60)
    secuencia: list[str] = Field(min_length=1, max_length=56)
    """Un código de turno por día; "-" es libre. También se acepta "L N - -"."""
    desde: date

    @field_validator("secuencia", mode="before")
    @classmethod
    def _split(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(",", " ").split()
        return [OFF if v is None else str(v) for v in value] if isinstance(value, list) else value


class TeamFile(_Strict):
    id: Slug
    nombre: str = Field(min_length=1, max_length=60)
    patron: Slug
    desfase: int = Field(ge=0, le=55)


class StaffFile(_Strict):
    codigo: Slug
    nombre: str = Field(min_length=1, max_length=80)
    rol: Literal["personal", "jefatura"]
    equipo: Slug | None = None
    usuario: str | None = Field(default=None, min_length=1, max_length=80)


class PlanillaFile(_Strict):
    unidad: Slug
    traslape_min: int = Field(default=15, ge=0, le=120)
    minimo_por_turno: int = Field(default=2, ge=1, le=50)
    turnos: list[ShiftTypeFile] = Field(min_length=1)
    patrones: list[RotationFile] = Field(min_length=1)
    equipos: list[TeamFile] = Field(default_factory=list)
    personal: list[StaffFile] = Field(default_factory=list)

    def to_setup(self) -> RosterSetup:
        return RosterSetup(
            settings=RosterSettings(self.traslape_min, self.minimo_por_turno),
            shift_types=tuple(ShiftType(t.codigo, t.nombre, t.inicio, t.termino)
                              for t in self.turnos),
            rotations=tuple(Rotation(r.id, r.nombre, tuple(r.secuencia), r.desde)
                            for r in self.patrones),
            teams=tuple(Team(t.id, t.nombre, t.patron, t.desfase) for t in self.equipos),
            staff=tuple(StaffSpec(p.codigo, p.nombre, ShiftRole(p.rol), p.equipo, p.usuario)
                        for p in self.personal),
        )


def load_planilla(path: str | Path) -> PlanillaFile:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("La planilla debe ser un objeto YAML")
    return PlanillaFile.model_validate(raw)
