"""API de la planilla: quién está de turno, calendario, cobertura, ausencias y reemplazos.

Ver la planilla: personal, jefatura y coordinación de la unidad, y calidad.
Cambiarla (ausencias y reemplazos): jefatura y coordinación de esa misma unidad.
Las horas viajan en UTC (ISO 8601); el panel las muestra en la hora del hospital.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from vigia_central import audit
from vigia_central.access import can_manage_roster, can_see_changes, can_see_roster
from vigia_central.auth import Principal
from vigia_central.config import CentralConfig
from vigia_central.roster import (
    ABSENCE_KINDS,
    Absence,
    Assignment,
    ShiftInstance,
    ShiftRole,
    StaffMember,
    coverage,
    expand,
    on_duty,
)
from vigia_central.store import AbsenceView, Conflict, Invalid, NotFound, RosterStore
from vigia_central.web import NO_STORE, authenticated, forbidden

log = logging.getLogger(__name__)

MAX_BODY = 4096
MAX_DAYS = 42
DATE_WINDOW = timedelta(days=400)
ROLE_LABELS = {ShiftRole.STAFF: "Personal", ShiftRole.LEAD: "Jefatura de turno"}


def _json(body: object, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _bad(message: str, status: int = 400) -> JSONResponse:
    return _json({"error": message}, status)


# --- Formato de salida ----------------------------------------------------------------


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def _person(member: StaffMember, role: ShiftRole | None = None,
            extra_id: str | None = None) -> dict:
    role = role or member.role
    return {
        "id": member.id,
        "nombre": member.name,
        "rol": role.value,
        "rol_nombre": ROLE_LABELS[role],
        "equipo": member.team_id,
        "reemplazo": extra_id,
    }


def _assignment(assignment: Assignment) -> dict:
    return _person(assignment.member, assignment.role, assignment.extra_id)


def _absence(absence: Absence) -> dict:
    return {
        "id": absence.id,
        "tipo": absence.kind,
        "tipo_nombre": ABSENCE_KINDS[absence.kind],
        "desde": absence.first_day.isoformat(),
        "hasta": absence.last_day.isoformat(),
    }


def _instance(instance: ShiftInstance, min_staff: int) -> dict:
    return {
        "clave": instance.key,
        "dia": instance.day.isoformat(),
        "turno": {
            "codigo": instance.shift.code,
            "nombre": instance.shift.name,
            "inicio": _hhmm(instance.shift.starts),
            "termino": _hhmm(instance.shift.ends),
        },
        "inicio": _iso(instance.starts_at),
        "termino": _iso(instance.ends_at),
        "equipos": [{"id": t.id, "nombre": t.name} for t in instance.teams],
        "personas": [_assignment(a) for a in instance.people],
        "ausentes": [
            {"persona": _person(member), "ausencia": _absence(absence)}
            for member, absence in instance.absent
        ],
        "sin_jefatura": not instance.leads,
        "falta_personal": len(instance.people) < min_staff,
    }


# --- Entrada --------------------------------------------------------------------------


class AbsenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona: str = Field(min_length=1, max_length=64)
    tipo: Literal["licencia", "feriado", "permiso", "capacitacion", "otro"]
    desde: date
    hasta: date


class ExtraBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    persona: str = Field(min_length=1, max_length=64)
    dia: date
    turno: str = Field(pattern=r"^[A-Z][A-Z0-9]{0,3}$")
    rol: Literal["personal", "jefatura"] = "personal"


async def _read_body(request: Request, model: type[BaseModel]) -> BaseModel | Response:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return _bad("Se espera JSON", 415)
    body = await request.body()
    if len(body) > MAX_BODY:
        return _bad("Solicitud demasiado grande", 413)
    try:
        return model.model_validate(json.loads(body))
    except (ValueError, ValidationError):
        return _bad("Datos inválidos")


# --- Contexto común -------------------------------------------------------------------


class RosterContext:
    def __init__(self, request: Request, principal: Principal) -> None:
        self.request = request
        self.principal = principal
        self.config: CentralConfig = request.app.state.config
        self.store: RosterStore = request.app.state.store
        self.clock: Callable[[], datetime] = request.app.state.clock
        self.unit_id: str = request.path_params["unit_id"]
        self.hospital_units = [u.id for u in self.config.units]

    @property
    def actor(self) -> str:
        return f"keycloak:{self.principal.username}"

    def today(self) -> date:
        return self.clock().astimezone(self.config.tz).date()

    def in_window(self, *days: date) -> bool:
        today = self.today()
        return all(abs(day - today) <= DATE_WINDOW for day in days)


Handler = Callable[[RosterContext], Awaitable[Response]]


def _roster_route(need: Literal["ver", "gestionar", "cambios"]) -> Callable[[Handler], Callable]:
    def decorate(handler: Handler) -> Callable:
        @authenticated
        async def endpoint(request: Request, principal: Principal) -> Response:
            ctx = RosterContext(request, principal)
            allowed = {
                "ver": lambda: can_see_roster(principal, ctx.unit_id, ctx.hospital_units),
                "gestionar": lambda: ctx.unit_id in ctx.hospital_units
                and can_manage_roster(principal, ctx.unit_id),
                "cambios": lambda: can_see_changes(principal, ctx.unit_id, ctx.hospital_units),
            }[need]()
            if not allowed:
                log.info("%s sin permiso (%s) en la unidad %s", principal.username, need,
                         ctx.unit_id)
                return forbidden()
            try:
                return await handler(ctx)
            except NotFound as exc:
                return _bad(str(exc), 404)
            except Conflict as exc:
                return _bad(str(exc), 409)
            except Invalid as exc:
                return _bad(str(exc), 400)

        return endpoint

    return decorate


# --- Rutas ----------------------------------------------------------------------------


def _parse_moment(value: str | None, ctx: RosterContext) -> datetime | None | JSONResponse:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return _bad("Fecha y hora inválidas")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ctx.config.tz)  # hora del hospital
    if not ctx.in_window(moment.astimezone(ctx.config.tz).date()):
        return _bad("Fecha fuera de rango")
    return moment.astimezone(UTC)


@_roster_route("ver")
async def current_shift(ctx: RosterContext) -> Response:
    now = ctx.clock()
    at = _parse_moment(ctx.request.query_params.get("en"), ctx)
    if isinstance(at, JSONResponse):
        return at
    moment = at or now
    day = moment.astimezone(ctx.config.tz).date()
    roster = await run_in_threadpool(ctx.store.load, ctx.unit_id, day - timedelta(days=2),
                                     day + timedelta(days=2))
    duty = on_duty(roster, moment)
    min_staff = roster.settings.min_staff
    handover_until = max((i.ends_at for i in duty.handing_over), default=None)
    if handover_until:
        handover_until += timedelta(minutes=roster.settings.handover_min)
    return _json({
        "unidad": {"id": ctx.unit_id, "nombre": ctx.config.unit_name(ctx.unit_id)},
        "ahora": _iso(now),
        "en": _iso(moment),
        "otro_momento": at is not None,
        "turnos": [_instance(i, min_staff) for i in duty.current],
        "entrega": [_instance(i, min_staff) for i in duty.handing_over],
        "entrega_hasta": _iso(handover_until),
        "jefatura": [_assignment(a) for a in duty.leads],
        "personas": len(duty.people),
        "proximo_cambio": _iso(duty.next_change),
        "planilla_vacia": not roster.teams and not roster.extras,
        "traslape_min": roster.settings.handover_min,
    })


@_roster_route("ver")
async def calendar(ctx: RosterContext) -> Response:
    params = ctx.request.query_params
    try:
        first = date.fromisoformat(params["desde"]) if "desde" in params else ctx.today()
        days = int(params.get("dias", "14"))
    except ValueError:
        return _bad("Parámetros inválidos")
    if not 1 <= days <= MAX_DAYS:
        return _bad(f"Se pueden pedir entre 1 y {MAX_DAYS} días")
    last = first + timedelta(days=days - 1)
    if not ctx.in_window(first, last):
        return _bad("Fecha fuera de rango")
    roster = await run_in_threadpool(ctx.store.load, ctx.unit_id, first, last)
    return _json({
        "desde": first.isoformat(),
        "hasta": last.isoformat(),
        "hoy": ctx.today().isoformat(),
        "ahora": _iso(ctx.clock()),
        "tipos": [
            {"codigo": s.code, "nombre": s.name, "inicio": _hhmm(s.starts),
             "termino": _hhmm(s.ends)}
            for s in roster.shift_types
        ],
        "turnos": [_instance(i, roster.settings.min_staff) for i in expand(roster, first, last)],
        "minimo_por_turno": roster.settings.min_staff,
        "puede_editar": can_manage_roster(ctx.principal, ctx.unit_id),
    })


@_roster_route("ver")
async def coverage_view(ctx: RosterContext) -> Response:
    try:
        days = int(ctx.request.query_params.get("dias", "14"))
    except ValueError:
        return _bad("Parámetros inválidos")
    if not 1 <= days <= MAX_DAYS:
        return _bad(f"Se pueden pedir entre 1 y {MAX_DAYS} días")
    now = ctx.clock()
    today = ctx.today()
    roster = await run_in_threadpool(ctx.store.load, ctx.unit_id, today - timedelta(days=1),
                                     today + timedelta(days=days))
    return _json({
        "dias": days,
        "avisos": [
            {"tipo": w.kind, "inicio": _iso(w.starts_at), "termino": _iso(w.ends_at),
             "mensaje": w.message, "turno": w.shift_key}
            for w in coverage(roster, now, days)
        ],
    })


@_roster_route("ver")
async def staff_list(ctx: RosterContext) -> Response:
    today = ctx.today()
    roster = await run_in_threadpool(ctx.store.load, ctx.unit_id, today, today)
    teams = {t.id: t.name for t in roster.teams}
    return _json([
        {**_person(m), "equipo_nombre": teams.get(m.team_id or "")}
        for m in roster.staff if m.active
    ])


def _absence_view(view: AbsenceView) -> dict:
    return {**_absence(view.absence), "persona": _person(view.member)}


@_roster_route("ver")
async def absences_list(ctx: RosterContext) -> Response:
    params = ctx.request.query_params
    today = ctx.today()
    try:
        first = date.fromisoformat(params["desde"]) if "desde" in params else today
        last = (date.fromisoformat(params["hasta"]) if "hasta" in params
                else first + timedelta(days=60))
    except ValueError:
        return _bad("Parámetros inválidos")
    if last < first or (last - first).days > 400 or not ctx.in_window(first, last):
        return _bad("Fechas fuera de rango")
    views = await run_in_threadpool(ctx.store.absences, ctx.unit_id, first, last)
    return _json([_absence_view(v) for v in views])


@_roster_route("gestionar")
async def absence_create(ctx: RosterContext) -> Response:
    body = await _read_body(ctx.request, AbsenceBody)
    if not isinstance(body, AbsenceBody):
        return body
    if not ctx.in_window(body.desde, body.hasta):
        return _bad("Fechas fuera de rango")
    view = await run_in_threadpool(ctx.store.add_absence, ctx.unit_id, body.persona, body.tipo,
                                   body.desde, body.hasta, ctx.actor)
    return _json(_absence_view(view), 201)


@_roster_route("gestionar")
async def absence_delete(ctx: RosterContext) -> Response:
    view = await run_in_threadpool(ctx.store.remove_absence, ctx.unit_id,
                                   ctx.request.path_params["item_id"], ctx.actor)
    return _json(_absence_view(view))


@_roster_route("gestionar")
async def extra_create(ctx: RosterContext) -> Response:
    body = await _read_body(ctx.request, ExtraBody)
    if not isinstance(body, ExtraBody):
        return body
    if not ctx.in_window(body.dia):
        return _bad("Fecha fuera de rango")
    extra, member = await run_in_threadpool(ctx.store.add_extra, ctx.unit_id, body.persona,
                                            body.dia, body.turno, ShiftRole(body.rol), ctx.actor)
    return _json({"id": extra.id, "dia": extra.day.isoformat(), "turno": extra.shift_code,
                  "persona": _person(member, extra.role, extra.id)}, 201)


@_roster_route("gestionar")
async def extra_delete(ctx: RosterContext) -> Response:
    extra = await run_in_threadpool(ctx.store.remove_extra, ctx.unit_id,
                                    ctx.request.path_params["item_id"], ctx.actor)
    return _json({"id": extra.id, "dia": extra.day.isoformat(), "turno": extra.shift_code})


ACTION_LABELS = {
    "planilla.cargada": "Cargó la planilla",
    "ausencia.creada": "Marcó una ausencia",
    "ausencia.eliminada": "Quitó una ausencia",
    "reemplazo.creado": "Agregó un reemplazo",
    "reemplazo.eliminado": "Quitó un reemplazo",
    "maestro.enlazado": "Enlazó el nodo maestro",
    "app.tomar": "Tomó una alerta desde la app",
    "app.cerrar": "Cerró una alerta desde la app",
}


@_roster_route("cambios")
async def changes(ctx: RosterContext) -> Response:
    entries = await run_in_threadpool(audit.recent, ctx.store.db, 30, ctx.unit_id)
    return _json([
        {"n": e.seq, "en": _iso(e.at), "quien": e.actor.split(":", 1)[-1],
         "accion": e.action, "accion_nombre": ACTION_LABELS.get(e.action, e.action),
         "detalle": e.detail}
        for e in entries
    ])


def routes() -> list[Route]:
    base = "/api/unidades/{unit_id}"
    return [
        Route(f"{base}/turno", current_shift),
        Route(f"{base}/calendario", calendar),
        Route(f"{base}/cobertura", coverage_view),
        Route(f"{base}/personal", staff_list),
        Route(f"{base}/ausencias", absences_list, methods=["GET"]),
        Route(f"{base}/ausencias", absence_create, methods=["POST"]),
        Route(f"{base}/ausencias/{{item_id}}", absence_delete, methods=["DELETE"]),
        Route(f"{base}/reemplazos", extra_create, methods=["POST"]),
        Route(f"{base}/reemplazos/{{item_id}}", extra_delete, methods=["DELETE"]),
        Route(f"{base}/cambios", changes),
    ]
