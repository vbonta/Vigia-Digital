"""La planilla en PostgreSQL: leerla, cargarla desde un archivo y registrar las ausencias y
los reemplazos. Cada cambio queda en la auditoría dentro de la misma transacción."""

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from vigia_central import audit
from vigia_central.db import (
    CHECK_VIOLATION,
    EXCLUSION_VIOLATION,
    FOREIGN_KEY_VIOLATION,
    UNIQUE_VIOLATION,
    Connection,
    Database,
    sqlstate,
)
from vigia_central.roster import (
    ABSENCE_KINDS,
    Absence,
    ExtraShift,
    RosterSettings,
    Rotation,
    ShiftRole,
    ShiftType,
    StaffMember,
    Team,
    UnitRoster,
    expand,
    validate,
)


class StoreError(Exception):
    """Error con un mensaje que se puede mostrar a quien hizo la acción."""


class NotFound(StoreError):
    pass


class Conflict(StoreError):
    pass


class Invalid(StoreError):
    pass


@dataclass(frozen=True, slots=True)
class StaffSpec:
    code: str
    name: str
    role: ShiftRole
    team_id: str | None
    username: str | None = None


@dataclass(frozen=True, slots=True)
class RosterSetup:
    """Lo que define la coordinación: reglas, sin ausencias ni reemplazos."""

    settings: RosterSettings
    shift_types: tuple[ShiftType, ...]
    rotations: tuple[Rotation, ...]
    teams: tuple[Team, ...]
    staff: tuple[StaffSpec, ...]


@dataclass
class SetupResult:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AbsenceView:
    absence: Absence
    member: StaffMember


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError as exc:
        raise NotFound("No existe") from exc


def _member(row: dict[str, Any]) -> StaffMember:
    return StaffMember(
        id=str(row["id"]), code=row["code"], name=row["full_name"],
        role=ShiftRole(row["shift_role"]), team_id=row["team_id"],
        username=row["username"], active=row["active"],
    )


class RosterStore:
    def __init__(self, db: Database, tz: ZoneInfo,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.db = db
        self.tz = tz
        self._clock = clock

    # --- Lectura ----------------------------------------------------------------------

    def sync_units(self, units: Iterable[tuple[str, str]]) -> None:
        """Las unidades vienen de la configuración: se crean o se renombran aquí."""
        with self.db.transaction() as conn:
            for unit_id, name in units:
                conn.execute(
                    "INSERT INTO unit (id, name) VALUES (%(id)s, %(name)s)"
                    " ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name",
                    {"id": unit_id, "name": name},
                )

    def load(self, unit_id: str, first_day: date, last_day: date) -> UnitRoster:
        """La planilla de la unidad con las ausencias y reemplazos de esas fechas."""
        with self.db.transaction() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return self._load(conn, unit_id, first_day, last_day)

    def _load(self, conn: Connection, unit_id: str, first_day: date, last_day: date
              ) -> UnitRoster:
        params = {"u": unit_id, "first": first_day, "last": last_day}
        unit = conn.execute(
            "SELECT handover_min, min_staff FROM unit WHERE id = %(u)s", params).fetchone()
        if unit is None:
            raise NotFound(f"La unidad {unit_id} no existe")
        shift_types = tuple(
            ShiftType(r["code"], r["name"], r["starts"], r["ends"])
            for r in conn.execute(
                "SELECT code, name, starts, ends FROM shift_type WHERE unit_id = %(u)s"
                " ORDER BY starts, code", params).fetchall()
        )
        rotations = tuple(
            Rotation(r["id"], r["name"], tuple(r["pattern"].split(",")), r["anchor"])
            for r in conn.execute(
                "SELECT id, name, pattern, anchor FROM rotation WHERE unit_id = %(u)s"
                " ORDER BY id", params).fetchall()
        )
        teams = tuple(
            Team(r["id"], r["name"], r["rotation_id"], r["offset_days"])
            for r in conn.execute(
                "SELECT id, name, rotation_id, offset_days FROM team WHERE unit_id = %(u)s"
                " ORDER BY id", params).fetchall()
        )
        staff = tuple(
            _member(r) for r in conn.execute(
                "SELECT id, code, full_name, username, shift_role, team_id, active FROM staff"
                " WHERE unit_id = %(u)s ORDER BY full_name, code", params).fetchall()
        )
        absences = tuple(
            Absence(str(r["id"]), str(r["staff_id"]), r["kind"], r["first_day"], r["last_day"])
            for r in conn.execute(
                "SELECT a.id, a.staff_id, a.kind, a.first_day, a.last_day FROM absence a"
                " JOIN staff s ON s.id = a.staff_id WHERE s.unit_id = %(u)s"
                " AND a.last_day >= %(first)s AND a.first_day <= %(last)s"
                " ORDER BY a.first_day", params).fetchall()
        )
        extras = tuple(
            ExtraShift(str(r["id"]), str(r["staff_id"]), r["day"], r["shift_code"],
                       ShiftRole(r["shift_role"]))
            for r in conn.execute(
                "SELECT id, staff_id, day, shift_code, shift_role FROM extra_shift"
                " WHERE unit_id = %(u)s AND day BETWEEN %(first)s AND %(last)s"
                " ORDER BY day, shift_code", params).fetchall()
        )
        return UnitRoster(
            unit_id=unit_id, tz=self.tz,
            settings=RosterSettings(unit["handover_min"], unit["min_staff"]),
            shift_types=shift_types, rotations=rotations, teams=teams, staff=staff,
            absences=absences, extras=extras,
        )

    def absences(self, unit_id: str, first_day: date, last_day: date) -> list[AbsenceView]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT a.id, a.staff_id, a.kind, a.first_day, a.last_day,"
                " s.id AS member_id, s.code, s.full_name, s.username, s.shift_role, s.team_id,"
                " s.active FROM absence a JOIN staff s ON s.id = a.staff_id"
                " WHERE s.unit_id = %(u)s AND a.last_day >= %(first)s"
                " AND a.first_day <= %(last)s ORDER BY a.first_day, s.full_name",
                {"u": unit_id, "first": first_day, "last": last_day},
            ).fetchall()
        return [
            AbsenceView(
                Absence(str(r["id"]), str(r["staff_id"]), r["kind"], r["first_day"],
                        r["last_day"]),
                _member({**r, "id": r["member_id"]}),
            )
            for r in rows
        ]

    # --- Carga de la planilla ---------------------------------------------------------

    def apply_setup(self, unit_id: str, setup: RosterSetup, actor: str) -> SetupResult:
        """Deja la planilla de la unidad igual al archivo. Las personas que ya no están
        quedan inactivas (no se borran), con sus ausencias y su historia."""
        preview = UnitRoster(
            unit_id=unit_id, tz=self.tz, settings=setup.settings,
            shift_types=setup.shift_types, rotations=setup.rotations, teams=setup.teams,
            staff=tuple(StaffMember(s.code, s.code, s.name, s.role, s.team_id, s.username)
                        for s in setup.staff),
        )
        problems = validate(preview)
        if problems:
            raise Invalid("; ".join(problems))

        result = SetupResult()
        try:
            with self.db.transaction() as conn:
                self._apply(conn, unit_id, setup, result)
                audit.append(
                    conn, actor, "planilla.cargada", unit_id=unit_id, clock=self._clock,
                    detail={
                        "turnos": [s.code for s in setup.shift_types],
                        "patrones": [r.id for r in setup.rotations],
                        "equipos": [t.id for t in setup.teams],
                        "personas": len(setup.staff),
                        "nuevas": result.added,
                        "actualizadas": result.updated,
                        "inactivas": result.deactivated,
                    },
                )
        except StoreError:
            raise
        except Exception as exc:
            state = sqlstate(exc)
            if state == FOREIGN_KEY_VIOLATION:
                raise Conflict(
                    "No se puede quitar un tipo de turno que tiene reemplazos registrados: "
                    "quita primero esos reemplazos") from exc
            if state in (UNIQUE_VIOLATION, CHECK_VIOLATION):
                raise Invalid(f"La planilla no es válida: {_first_line(exc)}") from exc
            raise
        return result

    def _apply(self, conn: Connection, unit_id: str, setup: RosterSetup,
               result: SetupResult) -> None:
        unit = conn.execute(
            "UPDATE unit SET handover_min = %(h)s, min_staff = %(m)s WHERE id = %(u)s"
            " RETURNING id",
            {"u": unit_id, "h": setup.settings.handover_min, "m": setup.settings.min_staff},
        ).fetchone()
        if unit is None:
            raise NotFound(f"La unidad {unit_id} no existe en la configuración")

        for shift in setup.shift_types:
            conn.execute(
                "INSERT INTO shift_type (unit_id, code, name, starts, ends)"
                " VALUES (%(u)s, %(c)s, %(n)s, %(s)s, %(e)s)"
                " ON CONFLICT (unit_id, code) DO UPDATE"
                " SET name = EXCLUDED.name, starts = EXCLUDED.starts, ends = EXCLUDED.ends",
                {"u": unit_id, "c": shift.code, "n": shift.name, "s": shift.starts,
                 "e": shift.ends},
            )
        for rotation in setup.rotations:
            conn.execute(
                "INSERT INTO rotation (unit_id, id, name, pattern, anchor)"
                " VALUES (%(u)s, %(i)s, %(n)s, %(p)s, %(a)s)"
                " ON CONFLICT (unit_id, id) DO UPDATE"
                " SET name = EXCLUDED.name, pattern = EXCLUDED.pattern,"
                " anchor = EXCLUDED.anchor",
                {"u": unit_id, "i": rotation.id, "n": rotation.name,
                 "p": ",".join(rotation.pattern), "a": rotation.anchor},
            )
        for team in setup.teams:
            conn.execute(
                "INSERT INTO team (unit_id, id, name, rotation_id, offset_days)"
                " VALUES (%(u)s, %(i)s, %(n)s, %(r)s, %(o)s)"
                " ON CONFLICT (unit_id, id) DO UPDATE SET name = EXCLUDED.name,"
                " rotation_id = EXCLUDED.rotation_id, offset_days = EXCLUDED.offset_days",
                {"u": unit_id, "i": team.id, "n": team.name, "r": team.rotation_id,
                 "o": team.offset},
            )

        codes = [s.code for s in setup.staff]
        # Primero se liberan los usuarios de quienes salen, por si otra persona los toma.
        for row in conn.execute(
            "UPDATE staff SET active = false, team_id = NULL"
            " WHERE unit_id = %(u)s AND active AND NOT (code = ANY(%(codes)s::text[]))"
            " RETURNING code",
            {"u": unit_id, "codes": codes},
        ).fetchall():
            result.deactivated.append(row["code"])
        for member in setup.staff:
            row = conn.execute(
                "INSERT INTO staff (unit_id, code, full_name, username, shift_role, team_id)"
                " VALUES (%(u)s, %(c)s, %(n)s, %(user)s, %(r)s, %(t)s)"
                " ON CONFLICT (unit_id, code) DO UPDATE SET full_name = EXCLUDED.full_name,"
                " username = EXCLUDED.username, shift_role = EXCLUDED.shift_role,"
                " team_id = EXCLUDED.team_id, active = true"
                " RETURNING (xmax = 0) AS inserted",
                {"u": unit_id, "c": member.code, "n": member.name, "user": member.username,
                 "r": member.role.value, "t": member.team_id},
            ).fetchone()
            (result.added if row["inserted"] else result.updated).append(member.code)
        result.deactivated.sort()

        team_ids = [t.id for t in setup.teams]
        conn.execute(
            "DELETE FROM team WHERE unit_id = %(u)s AND NOT (id = ANY(%(ids)s::text[]))",
            {"u": unit_id, "ids": team_ids},
        )
        conn.execute(
            "DELETE FROM rotation WHERE unit_id = %(u)s AND NOT (id = ANY(%(ids)s::text[]))",
            {"u": unit_id, "ids": [r.id for r in setup.rotations]},
        )
        conn.execute(
            "DELETE FROM shift_type WHERE unit_id = %(u)s"
            " AND NOT (code = ANY(%(codes)s::text[]))",
            {"u": unit_id, "codes": [s.code for s in setup.shift_types]},
        )

    # --- Ausencias --------------------------------------------------------------------

    def _active_member(self, conn: Connection, unit_id: str, staff_id: str) -> StaffMember:
        row = conn.execute(
            "SELECT id, code, full_name, username, shift_role, team_id, active FROM staff"
            " WHERE id = %(s)s AND unit_id = %(u)s AND active",
            {"s": _uuid(staff_id), "u": unit_id},
        ).fetchone()
        if row is None:
            raise NotFound("Esa persona no está en la planilla de la unidad")
        return _member(row)

    def add_absence(self, unit_id: str, staff_id: str, kind: str, first_day: date,
                    last_day: date, actor: str) -> AbsenceView:
        if kind not in ABSENCE_KINDS:
            raise Invalid(f"Tipo de ausencia desconocido: {kind}")
        if last_day < first_day:
            raise Invalid("La ausencia termina antes de empezar")
        if (last_day - first_day).days > 366:
            raise Invalid("Una ausencia puede durar hasta un año; regístrala por partes")
        try:
            with self.db.transaction() as conn:
                member = self._active_member(conn, unit_id, staff_id)
                extra = conn.execute(
                    "SELECT day, shift_code FROM extra_shift WHERE staff_id = %(s)s"
                    " AND day BETWEEN %(first)s AND %(last)s ORDER BY day LIMIT 1",
                    {"s": _uuid(member.id), "first": first_day, "last": last_day},
                ).fetchone()
                if extra:
                    raise Conflict(
                        f"{member.name} tiene un reemplazo el {extra['day']:%d-%m}: "
                        "quítalo antes de marcar la ausencia")
                row = conn.execute(
                    "INSERT INTO absence (staff_id, kind, first_day, last_day, created_by)"
                    " VALUES (%(s)s, %(k)s, %(first)s, %(last)s, %(by)s) RETURNING id",
                    {"s": _uuid(member.id), "k": kind, "first": first_day, "last": last_day,
                     "by": actor},
                ).fetchone()
                absence = Absence(str(row["id"]), member.id, kind, first_day, last_day)
                audit.append(conn, actor, "ausencia.creada", unit_id=unit_id,
                             target=absence.id, clock=self._clock,
                             detail={"persona": member.code, "tipo": kind,
                                     "desde": first_day.isoformat(),
                                     "hasta": last_day.isoformat()})
        except StoreError:
            raise
        except Exception as exc:
            if sqlstate(exc) == EXCLUSION_VIOLATION:
                raise Conflict("Esa persona ya tiene una ausencia en esas fechas") from exc
            raise
        return AbsenceView(absence, member)

    def remove_absence(self, unit_id: str, absence_id: str, actor: str) -> AbsenceView:
        with self.db.transaction() as conn:
            row = conn.execute(
                "DELETE FROM absence a USING staff s WHERE a.id = %(id)s"
                " AND s.id = a.staff_id AND s.unit_id = %(u)s"
                " RETURNING a.id, a.staff_id, a.kind, a.first_day, a.last_day,"
                " s.id AS member_id, s.code, s.full_name, s.username, s.shift_role,"
                " s.team_id, s.active",
                {"id": _uuid(absence_id), "u": unit_id},
            ).fetchone()
            if row is None:
                raise NotFound("Esa ausencia no existe")
            view = AbsenceView(
                Absence(str(row["id"]), str(row["staff_id"]), row["kind"], row["first_day"],
                        row["last_day"]),
                _member({**row, "id": row["member_id"]}),
            )
            audit.append(conn, actor, "ausencia.eliminada", unit_id=unit_id,
                         target=view.absence.id, clock=self._clock,
                         detail={"persona": view.member.code, "tipo": view.absence.kind,
                                 "desde": view.absence.first_day.isoformat(),
                                 "hasta": view.absence.last_day.isoformat()})
        return view

    # --- Reemplazos -------------------------------------------------------------------

    def add_extra(self, unit_id: str, staff_id: str, day: date, shift_code: str,
                  role: ShiftRole, actor: str) -> tuple[ExtraShift, StaffMember]:
        try:
            with self.db.transaction() as conn:
                member = self._active_member(conn, unit_id, staff_id)
                roster = self._load(conn, unit_id, day, day)
                if roster.shift_type(shift_code) is None:
                    raise Invalid(f"El turno {shift_code} no existe en la unidad")
                if any(a.covers(day) for a in roster.absences if a.staff_id == member.id):
                    raise Conflict(f"{member.name} está ausente ese día")
                instance = next((i for i in expand(roster, day, day)
                                 if i.shift.code == shift_code), None)
                if instance and any(a.member.id == member.id and a.extra_id is None
                                    for a in instance.people):
                    raise Conflict(f"{member.name} ya está en ese turno por la planilla")
                row = conn.execute(
                    "INSERT INTO extra_shift (staff_id, unit_id, day, shift_code, shift_role,"
                    " created_by) VALUES (%(s)s, %(u)s, %(d)s, %(c)s, %(r)s, %(by)s)"
                    " RETURNING id",
                    {"s": _uuid(member.id), "u": unit_id, "d": day, "c": shift_code,
                     "r": role.value, "by": actor},
                ).fetchone()
                extra = ExtraShift(str(row["id"]), member.id, day, shift_code, role)
                audit.append(conn, actor, "reemplazo.creado", unit_id=unit_id,
                             target=extra.id, clock=self._clock,
                             detail={"persona": member.code, "dia": day.isoformat(),
                                     "turno": shift_code, "rol": role.value})
        except StoreError:
            raise
        except Exception as exc:
            if sqlstate(exc) == UNIQUE_VIOLATION:
                raise Conflict("Ese reemplazo ya está registrado") from exc
            raise
        return extra, member

    def remove_extra(self, unit_id: str, extra_id: str, actor: str) -> ExtraShift:
        with self.db.transaction() as conn:
            row = conn.execute(
                "DELETE FROM extra_shift e USING staff s WHERE e.id = %(id)s"
                " AND e.unit_id = %(u)s AND s.id = e.staff_id"
                " RETURNING e.id, e.staff_id, e.day, e.shift_code, e.shift_role, s.code",
                {"id": _uuid(extra_id), "u": unit_id},
            ).fetchone()
            if row is None:
                raise NotFound("Ese reemplazo no existe")
            extra = ExtraShift(str(row["id"]), str(row["staff_id"]), row["day"],
                               row["shift_code"], ShiftRole(row["shift_role"]))
            audit.append(conn, actor, "reemplazo.eliminado", unit_id=unit_id,
                         target=extra.id, clock=self._clock,
                         detail={"persona": row["code"], "dia": extra.day.isoformat(),
                                 "turno": extra.shift_code})
        return extra


def _first_line(error: BaseException) -> str:
    return str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__

