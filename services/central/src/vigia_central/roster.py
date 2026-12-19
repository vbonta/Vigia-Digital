"""Planilla y turnos automáticos: quién está de turno, sin que nadie marque nada.

La coordinación define una vez:
- los tipos de turno de la unidad, con su hora de inicio y de término en hora local
  (por ejemplo, Largo 08:00–20:00 y Noche 20:00–08:00);
- uno o más patrones de rotación (el cuarto turno es Largo, Noche, libre, libre);
- los equipos, cada uno con su patrón y su desfase en días (A=0, B=1, C=2, D=3);
- el personal de cada equipo, con su rol en el turno: personal o jefatura de turno.

Con eso, el calendario se calcula para cualquier fecha. Sobre él, la jefatura marca
ausencias (la persona no está en los turnos de esos días) y reemplazos (alguien cubre un
turno puntual). Nada de esto se guarda como calendario: se recalcula siempre, así que un
cambio en la planilla se refleja de inmediato en quién recibe las alertas.

Horas: los turnos se definen en hora local del hospital y se convierten a instantes reales
con la base de zonas horarias (zoneinfo). Así, una noche que cruza el cambio de hora de
Chile dura 11 o 13 horas reales y termina igual a las 08:00 en el reloj de la pared. Si una
hora no existe ese día (el reloj salta de 00:00 a 01:00), cuenta desde el salto; si existe
dos veces (el reloj vuelve atrás), cuenta la primera.

Entrega de turno: durante los minutos de traslape después del término, el turno saliente
sigue de turno junto con el entrante; ambos reciben alertas.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

OFF = "-"
"""Día libre en un patrón de rotación."""


class ShiftRole(StrEnum):
    STAFF = "personal"
    LEAD = "jefatura"


ABSENCE_KINDS = {
    "licencia": "Licencia",
    "feriado": "Feriado legal",
    "permiso": "Permiso",
    "capacitacion": "Capacitación",
    "otro": "Otro motivo",
}


@dataclass(frozen=True, slots=True)
class ShiftType:
    code: str
    name: str
    starts: time
    ends: time

    @property
    def overnight(self) -> bool:
        return self.ends <= self.starts


@dataclass(frozen=True, slots=True)
class Rotation:
    id: str
    name: str
    pattern: tuple[str, ...]
    anchor: date
    """Día en que un equipo con desfase 0 hace el primer elemento del patrón."""

    def code_for(self, day: date, offset: int) -> str | None:
        index = ((day - self.anchor).days - offset) % len(self.pattern)
        code = self.pattern[index]
        return None if code == OFF else code


@dataclass(frozen=True, slots=True)
class Team:
    id: str
    name: str
    rotation_id: str
    offset: int


@dataclass(frozen=True, slots=True)
class StaffMember:
    id: str
    code: str
    name: str
    role: ShiftRole
    team_id: str | None
    username: str | None = None
    active: bool = True


@dataclass(frozen=True, slots=True)
class Absence:
    id: str
    staff_id: str
    kind: str
    first_day: date
    last_day: date

    def covers(self, day: date) -> bool:
        return self.first_day <= day <= self.last_day


@dataclass(frozen=True, slots=True)
class ExtraShift:
    """Reemplazo o turno extra: una persona cubre un turno puntual."""

    id: str
    staff_id: str
    day: date
    shift_code: str
    role: ShiftRole


@dataclass(frozen=True, slots=True)
class RosterSettings:
    handover_min: int = 15
    min_staff: int = 2
    """Personas mínimas por turno, contando a la jefatura."""


@dataclass(frozen=True, slots=True)
class UnitRoster:
    unit_id: str
    tz: ZoneInfo
    settings: RosterSettings
    shift_types: tuple[ShiftType, ...]
    rotations: tuple[Rotation, ...]
    teams: tuple[Team, ...]
    staff: tuple[StaffMember, ...]
    absences: tuple[Absence, ...] = ()
    extras: tuple[ExtraShift, ...] = ()

    def shift_type(self, code: str) -> ShiftType | None:
        return next((s for s in self.shift_types if s.code == code), None)

    def rotation(self, rotation_id: str) -> Rotation | None:
        return next((r for r in self.rotations if r.id == rotation_id), None)

    def member(self, staff_id: str) -> StaffMember | None:
        return next((s for s in self.staff if s.id == staff_id), None)

    def local_day(self, at: datetime) -> date:
        return at.astimezone(self.tz).date()


@dataclass(frozen=True, slots=True)
class Assignment:
    member: StaffMember
    role: ShiftRole
    extra_id: str | None = None
    """Si viene de un reemplazo, su id; si viene de la planilla, None."""


@dataclass(frozen=True, slots=True)
class ShiftInstance:
    day: date
    shift: ShiftType
    starts_at: datetime
    ends_at: datetime
    teams: tuple[Team, ...]
    people: tuple[Assignment, ...]
    absent: tuple[tuple[StaffMember, Absence], ...] = ()

    @property
    def key(self) -> str:
        return f"{self.day.isoformat()}/{self.shift.code}"

    @property
    def leads(self) -> tuple[Assignment, ...]:
        return tuple(a for a in self.people if a.role == ShiftRole.LEAD)


@dataclass(frozen=True, slots=True)
class OnDuty:
    at: datetime
    current: tuple[ShiftInstance, ...]
    handing_over: tuple[ShiftInstance, ...]
    """Turnos que ya terminaron pero siguen en la entrega."""
    next_change: datetime | None

    @property
    def people(self) -> tuple[Assignment, ...]:
        """Todas las personas que reciben alertas ahora, sin repetir."""
        seen: set[str] = set()
        result = []
        for instance in self.current + self.handing_over:
            for assignment in instance.people:
                if assignment.member.id not in seen:
                    seen.add(assignment.member.id)
                    result.append(assignment)
        return tuple(result)

    @property
    def leads(self) -> tuple[Assignment, ...]:
        """Jefatura de turno: primero la del turno en curso, luego la saliente."""
        return tuple(a for a in self.people if a.role == ShiftRole.LEAD)


@dataclass(frozen=True, slots=True)
class CoverageWarning:
    kind: str
    """"sin-jefatura", "falta-personal" o "sin-turno"."""
    starts_at: datetime
    ends_at: datetime
    message: str
    shift_key: str | None = None


# --- Horas ----------------------------------------------------------------------------


def local_instant(day: date, at: time, tz: ZoneInfo) -> datetime:
    """El instante real (UTC) de una hora local. Hora que no existe ese día (el reloj se
    adelanta): el momento del salto. Hora que existe dos veces (el reloj se atrasa): la
    primera vez."""
    naive = datetime.combine(day, at)
    instant = naive.replace(tzinfo=tz, fold=0).astimezone(UTC)
    if instant.astimezone(tz).replace(tzinfo=None) == naive:
        return instant
    # Hora inexistente: se busca, minuto a minuto, el primer instante cuya hora local ya
    # pasó la pedida. Parte de la interpretación con el horario posterior, que queda antes.
    candidate = naive.replace(tzinfo=tz, fold=1).astimezone(UTC).replace(second=0, microsecond=0)
    while candidate.astimezone(tz).replace(tzinfo=None) < naive:
        candidate += timedelta(minutes=1)
    return candidate


def days(first: date, last: date) -> Iterable[date]:
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


# --- Calendario -----------------------------------------------------------------------


def expand(roster: UnitRoster, first_day: date, last_day: date) -> list[ShiftInstance]:
    """Los turnos que empiezan entre esas fechas (hora local), con su gente."""
    members_by_team: dict[str, list[StaffMember]] = {}
    for member in roster.staff:
        if member.active and member.team_id:
            members_by_team.setdefault(member.team_id, []).append(member)
    absences_by_staff: dict[str, list[Absence]] = {}
    for absence in roster.absences:
        absences_by_staff.setdefault(absence.staff_id, []).append(absence)

    def absence_for(member: StaffMember, day: date) -> Absence | None:
        return next((a for a in absences_by_staff.get(member.id, ()) if a.covers(day)), None)

    slots: dict[tuple[date, str], dict] = {}

    def slot(day: date, code: str) -> dict:
        return slots.setdefault((day, code), {"teams": [], "people": [], "absent": []})

    for day in days(first_day, last_day):
        for team in roster.teams:
            rotation = roster.rotation(team.rotation_id)
            code = rotation.code_for(day, team.offset) if rotation else None
            if code is None or roster.shift_type(code) is None:
                continue
            current = slot(day, code)
            current["teams"].append(team)
            for member in sorted(members_by_team.get(team.id, ()), key=_member_order):
                absence = absence_for(member, day)
                if absence:
                    current["absent"].append((member, absence))
                else:
                    current["people"].append(Assignment(member, member.role))

    for extra in roster.extras:
        member = roster.member(extra.staff_id)
        if not (first_day <= extra.day <= last_day) or member is None or not member.active:
            continue
        if roster.shift_type(extra.shift_code) is None:
            continue
        current = slot(extra.day, extra.shift_code)
        if any(a.member.id == member.id for a in current["people"]):
            continue  # ya está en ese turno por la planilla
        absence = absence_for(member, extra.day)
        if absence:
            if all(m.id != member.id for m, _ in current["absent"]):
                current["absent"].append((member, absence))
            continue
        current["people"].append(Assignment(member, extra.role, extra.id))

    instances = []
    for (day, code), content in slots.items():
        shift = roster.shift_type(code)
        if shift is None:  # no ocurre: los slots solo se crean con turnos que existen
            continue
        end_day = day + timedelta(days=1) if shift.overnight else day
        instances.append(ShiftInstance(
            day=day,
            shift=shift,
            starts_at=local_instant(day, shift.starts, roster.tz),
            ends_at=local_instant(end_day, shift.ends, roster.tz),
            teams=tuple(content["teams"]),
            people=tuple(sorted(content["people"], key=lambda a: _member_order(a.member, a.role))),
            absent=tuple(content["absent"]),
        ))
    instances.sort(key=lambda i: (i.starts_at, i.shift.code))
    return instances


def _member_order(member: StaffMember, role: ShiftRole | None = None) -> tuple:
    role = role or member.role
    return (0 if role == ShiftRole.LEAD else 1, member.name.casefold())


# --- Quién está de turno ----------------------------------------------------------------


def on_duty(roster: UnitRoster, at: datetime) -> OnDuty:
    today = roster.local_day(at)
    instances = expand(roster, today - timedelta(days=2), today + timedelta(days=2))
    handover = timedelta(minutes=roster.settings.handover_min)
    current = tuple(i for i in instances if i.starts_at <= at < i.ends_at)
    handing_over = tuple(i for i in instances if i.ends_at <= at < i.ends_at + handover)
    boundaries = [
        moment
        for i in instances
        for moment in (i.starts_at, i.ends_at, i.ends_at + handover)
        if moment > at
    ]
    return OnDuty(at=at, current=current, handing_over=handing_over,
                  next_change=min(boundaries) if boundaries else None)


# --- Cobertura ------------------------------------------------------------------------


def coverage(roster: UnitRoster, start: datetime, days_ahead: int = 14) -> list[CoverageWarning]:
    """Problemas de los turnos desde `start` en los próximos días, incluido el turno en curso.

    El turno en curso también cuenta: si a esta hora no hay jefatura, el aviso tiene que
    aparecer junto a los demás y no solo en el panel de turno actual.
    """
    first = roster.local_day(start)
    last = first + timedelta(days=days_ahead - 1)
    horizon_end = local_instant(last + timedelta(days=1), time(0, 0), roster.tz)
    instances = [
        i for i in expand(roster, first - timedelta(days=1), last)
        if i.ends_at > start and i.starts_at < horizon_end
    ]
    warnings: list[CoverageWarning] = []
    for instance in instances:
        label = f"{instance.shift.name} del {instance.day.strftime('%d-%m')}"
        if instance.starts_at < start:
            label += " (en curso)"
        if not instance.leads:
            warnings.append(CoverageWarning(
                "sin-jefatura", instance.starts_at, instance.ends_at,
                f"{label}: sin jefatura de turno", instance.key))
        if len(instance.people) < roster.settings.min_staff:
            warnings.append(CoverageWarning(
                "falta-personal", instance.starts_at, instance.ends_at,
                f"{label}: {len(instance.people)} de {roster.settings.min_staff} personas",
                instance.key))

    cursor = start
    for instance in sorted(instances, key=lambda i: i.starts_at):
        if instance.starts_at > cursor:
            warnings.append(_gap(cursor, instance.starts_at, roster.tz))
        cursor = max(cursor, instance.ends_at)
    if cursor < horizon_end:
        warnings.append(_gap(cursor, horizon_end, roster.tz))
    warnings.sort(key=lambda w: (w.starts_at, w.kind))
    return warnings


def _gap(start: datetime, end: datetime, tz: ZoneInfo) -> CoverageWarning:
    a, b = start.astimezone(tz), end.astimezone(tz)
    return CoverageWarning(
        "sin-turno", start, end,
        f"Sin turno definido entre el {a:%d-%m %H:%M} y el {b:%d-%m %H:%M}",
    )


# --- Validación -----------------------------------------------------------------------


@dataclass
class RosterProblems:
    items: list[str] = field(default_factory=list)

    def add(self, message: str) -> None:
        self.items.append(message)

    def __bool__(self) -> bool:
        return bool(self.items)


def validate(roster: UnitRoster) -> list[str]:
    """Errores que impiden usar la planilla. Vacío si está bien."""
    problems = RosterProblems()
    codes = [s.code for s in roster.shift_types]
    _duplicates(codes, "tipo de turno", problems)
    for shift in roster.shift_types:
        if shift.starts == shift.ends:
            problems.add(f"El turno {shift.code} empieza y termina a la misma hora")

    _duplicates([r.id for r in roster.rotations], "patrón", problems)
    for rotation in roster.rotations:
        if not rotation.pattern:
            problems.add(f"El patrón {rotation.id} está vacío")
        unknown = sorted({c for c in rotation.pattern if c != OFF and c not in codes})
        if unknown:
            problems.add(f"El patrón {rotation.id} usa turnos que no existen: {', '.join(unknown)}")
        if rotation.pattern and all(c == OFF for c in rotation.pattern):
            problems.add(f"El patrón {rotation.id} no tiene ningún turno")

    _duplicates([t.id for t in roster.teams], "equipo", problems)
    for team in roster.teams:
        rotation = roster.rotation(team.rotation_id)
        if rotation is None:
            problems.add(f"El equipo {team.id} usa un patrón que no existe: {team.rotation_id}")
        elif not 0 <= team.offset < len(rotation.pattern):
            problems.add(
                f"El desfase del equipo {team.id} debe estar entre 0 y {len(rotation.pattern) - 1}"
            )

    _duplicates([s.code for s in roster.staff], "persona", problems)
    _duplicates([s.username for s in roster.staff if s.username], "usuario", problems)
    team_ids = {t.id for t in roster.teams}
    for member in roster.staff:
        if member.team_id and member.team_id not in team_ids:
            problems.add(f"{member.name} está en un equipo que no existe: {member.team_id}")
    return problems.items


def _duplicates(values: list[str], what: str, problems: RosterProblems) -> None:
    repeated = sorted({v for v in values if values.count(v) > 1})
    if repeated:
        problems.add(f"Hay {what} repetido: {', '.join(repeated)}")
