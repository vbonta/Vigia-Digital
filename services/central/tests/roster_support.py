"""Planilla de prueba: cuarto turno con cuatro equipos de cuatro personas (personal ficticio)."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from vigia_central.roster import (
    RosterSettings,
    Rotation,
    ShiftRole,
    ShiftType,
    StaffMember,
    Team,
    UnitRoster,
)

SANTIAGO = ZoneInfo("America/Santiago")

TEAMS = {
    "a": ["Ana Torres", "Bruno Díaz", "Carla Muñoz", "Diego Rojas"],
    "b": ["Elena Soto", "Felipe Vera", "Gloria Pinto", "Hugo Lagos"],
    "c": ["Inés Fuentes", "Jorge Reyes", "Karen Silva", "Luis Castro"],
    "d": ["Marta Vidal", "Nicolás Paz", "Olga Ríos", "Pablo Mena"],
}


def local(year, month, day, hour=0, minute=0) -> datetime:
    """Hora de Santiago convertida a UTC."""
    return datetime(year, month, day, hour, minute, tzinfo=SANTIAGO).astimezone(UTC)


def demo_roster(rotation_pattern=("L", "N", "-", "-"), handover_min=15, min_staff=2) -> UnitRoster:
    staff = []
    for team_id, people in TEAMS.items():
        for n, name in enumerate(people):
            code = name.split()[0].lower().replace("é", "e").replace("í", "i").replace("ó", "o")
            staff.append(StaffMember(
                id=f"id-{code}", code=code, name=name,
                role=ShiftRole.LEAD if n == 0 else ShiftRole.STAFF,
                team_id=team_id, username=code if n == 0 else None,
            ))
    return UnitRoster(
        unit_id="salud-mental",
        tz=SANTIAGO,
        settings=RosterSettings(handover_min=handover_min, min_staff=min_staff),
        shift_types=(
            ShiftType("L", "Largo", time(8), time(20)),
            ShiftType("N", "Noche", time(20), time(8)),
        ),
        rotations=(Rotation("cuarto", "Cuarto turno", tuple(rotation_pattern), date(2026, 12, 1)),),
        teams=tuple(Team(t, f"Equipo {t.upper()}", "cuarto", n) for n, t in enumerate(TEAMS)),
        staff=tuple(staff),
    )
