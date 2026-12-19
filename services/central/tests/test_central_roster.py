from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from roster_support import SANTIAGO, demo_roster, local

from vigia_central.roster import (
    Absence,
    ExtraShift,
    Rotation,
    ShiftRole,
    ShiftType,
    StaffMember,
    Team,
    coverage,
    expand,
    local_instant,
    on_duty,
    validate,
)

# La planilla de prueba: cuarto turno (Largo, Noche, libre, libre) desde el 1 de diciembre
# de 2026. Equipo A hace Largo el 1, Noche el 2, libre el 3 y el 4; B va un día después.


def names(assignments):
    return [a.member.name for a in assignments]


# --- Calendario -----------------------------------------------------------------------


def test_cuarto_turno_rota_cada_dia():
    roster = demo_roster()
    instances = expand(roster, date(2026, 12, 1), date(2026, 12, 4))
    teams = {(i.day.day, i.shift.code): [t.id for t in i.teams] for i in instances}
    assert teams == {
        (1, "L"): ["a"],
        (1, "N"): ["d"],
        (2, "L"): ["b"],
        (2, "N"): ["a"],
        (3, "L"): ["c"],
        (3, "N"): ["b"],
        (4, "L"): ["d"],
        (4, "N"): ["c"],
    }


def test_el_patron_sigue_antes_del_dia_de_inicio():
    roster = demo_roster()
    [largo] = [
        i for i in expand(roster, date(2026, 11, 30), date(2026, 11, 30)) if i.shift.code == "L"
    ]
    assert [t.id for t in largo.teams] == ["d"]


def test_horas_reales_y_noche_que_cruza_la_medianoche():
    roster = demo_roster()
    largo, noche = expand(roster, date(2026, 12, 17), date(2026, 12, 17))
    assert largo.starts_at == local(2026, 12, 17, 8)
    assert largo.ends_at == local(2026, 12, 17, 20)
    assert noche.starts_at == local(2026, 12, 17, 20)
    assert noche.ends_at == local(2026, 12, 18, 8)
    assert largo.starts_at.tzinfo is UTC


def test_jefatura_primero_y_luego_por_nombre():
    roster = demo_roster()
    largo = expand(roster, date(2026, 12, 1), date(2026, 12, 1))[0]
    assert largo.people[0].role == ShiftRole.LEAD
    staff = names(largo.people[1:])
    assert staff == sorted(staff, key=str.casefold)


def test_noche_que_cruza_el_fin_del_horario_de_verano_dura_13_horas():
    # El 4 de abril de 2027 a las 00:00, el reloj vuelve a las 23:00 del día 3.
    roster = demo_roster()
    noche = next(
        i for i in expand(roster, date(2027, 4, 3), date(2027, 4, 3)) if i.shift.code == "N"
    )
    assert noche.ends_at - noche.starts_at == timedelta(hours=13)
    assert noche.ends_at.astimezone(SANTIAGO).hour == 8


def test_noche_que_cruza_el_inicio_del_horario_de_verano_dura_11_horas():
    # El 5 de septiembre de 2027 a las 00:00, el reloj salta a las 01:00.
    roster = demo_roster()
    noche = next(
        i for i in expand(roster, date(2027, 9, 4), date(2027, 9, 4)) if i.shift.code == "N"
    )
    assert noche.ends_at - noche.starts_at == timedelta(hours=11)
    assert noche.ends_at.astimezone(SANTIAGO).hour == 8


def test_hora_que_no_existe_empieza_en_la_primera_que_existe():
    start = local_instant(date(2027, 9, 5), time(0, 30), SANTIAGO)
    assert start.astimezone(SANTIAGO).replace(tzinfo=None) == datetime(2027, 9, 5, 1, 0)


def test_hora_repetida_cuenta_la_primera_vez():
    start = local_instant(date(2027, 4, 3), time(23, 30), SANTIAGO)
    assert start.astimezone(SANTIAGO).utcoffset() == timedelta(hours=-3)


# --- Ausencias y reemplazos -----------------------------------------------------------


def test_ausencia_saca_a_la_persona_de_sus_turnos():
    roster = demo_roster()
    lead_a = next(s for s in roster.staff if s.team_id == "a" and s.role == ShiftRole.LEAD)
    roster = replace(
        roster,
        absences=(Absence("aus-1", lead_a.id, "licencia", date(2026, 12, 1), date(2026, 12, 2)),),
    )
    instances = expand(roster, date(2026, 12, 1), date(2026, 12, 5))
    largo_1 = instances[0]
    assert lead_a.name not in names(largo_1.people)
    assert [m.name for m, _ in largo_1.absent] == [lead_a.name]
    assert not largo_1.leads
    # El día 5 vuelve a su Largo
    largo_5 = next(i for i in instances if i.day.day == 5 and i.shift.code == "L")
    assert lead_a.name in names(largo_5.people)


def test_reemplazo_agrega_a_la_persona_solo_ese_turno():
    roster = demo_roster()
    lead_b = next(s for s in roster.staff if s.team_id == "b" and s.role == ShiftRole.LEAD)
    roster = replace(
        roster, extras=(ExtraShift("ext-1", lead_b.id, date(2026, 12, 1), "L", ShiftRole.LEAD),)
    )
    largo_1, *_ = expand(roster, date(2026, 12, 1), date(2026, 12, 1))
    assert lead_b.name in names(largo_1.leads)
    assert next(a for a in largo_1.people if a.member.id == lead_b.id).extra_id == "ext-1"


def test_reemplazo_en_un_dia_sin_equipo_crea_el_turno():
    roster = demo_roster(rotation_pattern=("L", "-", "-", "-"))
    member = roster.staff[0]
    roster = replace(
        roster, extras=(ExtraShift("e", member.id, date(2026, 12, 2), "N", ShiftRole.STAFF),)
    )
    [noche] = [
        i for i in expand(roster, date(2026, 12, 2), date(2026, 12, 2)) if i.shift.code == "N"
    ]
    assert noche.teams == ()
    assert names(noche.people) == [member.name]


def test_reemplazo_de_quien_ya_esta_no_lo_duplica():
    roster = demo_roster()
    member = next(s for s in roster.staff if s.team_id == "a")
    roster = replace(
        roster, extras=(ExtraShift("e", member.id, date(2026, 12, 1), "L", ShiftRole.STAFF),)
    )
    largo = expand(roster, date(2026, 12, 1), date(2026, 12, 1))[0]
    assert names(largo.people).count(member.name) == 1


def test_persona_inactiva_no_aparece():
    roster = demo_roster()
    member = next(s for s in roster.staff if s.team_id == "a" and s.role == ShiftRole.STAFF)
    staff = tuple(replace(s, active=False) if s.id == member.id else s for s in roster.staff)
    largo = expand(replace(roster, staff=staff), date(2026, 12, 1), date(2026, 12, 1))[0]
    assert member.name not in names(largo.people)


# --- Quién está de turno --------------------------------------------------------------


def test_de_turno_a_media_tarde():
    roster = demo_roster()
    now = on_duty(roster, local(2026, 12, 17, 15))
    [largo] = now.current
    assert largo.shift.code == "L"
    assert now.handing_over == ()
    assert now.next_change == local(2026, 12, 17, 20)
    assert len(now.leads) == 1


def test_de_turno_de_madrugada_es_la_noche_que_empezo_ayer():
    roster = demo_roster()
    now = on_duty(roster, local(2026, 12, 18, 3))
    [noche] = now.current
    assert noche.shift.code == "N"
    assert noche.day == date(2026, 12, 17)
    assert now.next_change == local(2026, 12, 18, 8)


def test_entrega_de_turno_ambos_reciben_alertas():
    roster = demo_roster()
    at = local(2026, 12, 17, 20, 5)
    now = on_duty(roster, at)
    assert [i.shift.code for i in now.current] == ["N"]
    assert [i.shift.code for i in now.handing_over] == ["L"]
    assert len(now.people) == 8  # 4 + 4
    assert [a.role for a in now.leads] == [ShiftRole.LEAD, ShiftRole.LEAD]
    assert now.leads[0].member.team_id == now.current[0].teams[0].id  # la entrante primero
    assert now.next_change == local(2026, 12, 17, 20, 15)


def test_al_terminar_la_entrega_solo_queda_el_turno_entrante():
    roster = demo_roster()
    now = on_duty(roster, local(2026, 12, 17, 20, 15))
    assert now.handing_over == ()
    assert len(now.people) == 4


def test_sin_traslape():
    roster = demo_roster(handover_min=0)
    now = on_duty(roster, local(2026, 12, 17, 20))
    assert now.handing_over == ()
    assert now.next_change == local(2026, 12, 18, 8)


def test_doble_turno_cuenta_una_vez():
    roster = demo_roster()
    member = next(s for s in roster.staff if s.team_id == "b")  # B hace Largo el 18 de diciembre
    noche_17 = ExtraShift("e", member.id, date(2026, 12, 17), "N", ShiftRole.STAFF)
    roster = replace(roster, extras=(noche_17,))
    now = on_duty(roster, local(2026, 12, 18, 8, 5))
    assert [a.member.id for a in now.people].count(member.id) == 1


def test_los_turnos_cambian_solos_durante_el_dia():
    roster = demo_roster()
    seen = []
    at = local(2026, 12, 17, 6)
    while at < local(2026, 12, 18, 9):
        now = on_duty(roster, at)
        seen.append(tuple(sorted(t.id for i in now.current for t in i.teams)))
        at = now.next_change
    # 06:00 noche del 16 (C) → 08:00 Largo (A) → 08:15 fin de la entrega → 20:00 Noche (D)
    # → 20:15 → 08:00 del 18 Largo (B) → 08:15
    assert seen == [("c",), ("a",), ("a",), ("d",), ("d",), ("b",), ("b",)]


# --- Cobertura ------------------------------------------------------------------------


def test_planilla_completa_sin_avisos():
    assert coverage(demo_roster(), local(2026, 12, 17, 9)) == []


def test_aviso_sin_jefatura_y_falta_personal():
    roster = demo_roster()
    team_c = [s for s in roster.staff if s.team_id == "c"]
    absences = tuple(
        Absence(f"x{n}", s.id, "feriado", date(2026, 12, 19), date(2026, 12, 19))
        for n, s in enumerate(team_c[:3])  # la jefatura y dos más
    )
    warnings = coverage(replace(roster, absences=absences), local(2026, 12, 17, 9))
    kinds = [(w.kind, w.shift_key) for w in warnings]
    assert ("sin-jefatura", "2026-12-19/L") in kinds
    assert ("falta-personal", "2026-12-19/L") in kinds
    assert "1 de 2 personas" in next(w.message for w in warnings if w.kind == "falta-personal")


def test_aviso_de_horas_sin_turno():
    roster = demo_roster(rotation_pattern=("L", "-", "-", "-"))  # nadie hace noche
    warnings = coverage(roster, local(2026, 12, 17, 9), days_ahead=1)
    gaps = [w for w in warnings if w.kind == "sin-turno"]
    assert gaps and gaps[0].starts_at == local(2026, 12, 17, 20)


def test_el_turno_en_curso_tambien_genera_avisos():
    roster = demo_roster()
    lead_d = next(s for s in roster.staff if s.team_id == "d" and s.role == ShiftRole.LEAD)
    absent = Absence("x", lead_d.id, "permiso", date(2026, 12, 17), date(2026, 12, 17))
    # El 17 el equipo D hace Noche sin su jefatura; a las 21:00 esa noche ya empezó.
    warnings = coverage(replace(roster, absences=(absent,)), local(2026, 12, 17, 21))
    running = [w for w in warnings if w.shift_key == "2026-12-17/N"]
    assert [w.kind for w in running] == ["sin-jefatura"]
    assert running[0].message == "Noche del 17-12 (en curso): sin jefatura de turno"


def test_un_turno_ya_terminado_no_genera_avisos():
    roster = demo_roster()
    lead_d = next(s for s in roster.staff if s.team_id == "d" and s.role == ShiftRole.LEAD)
    absent = Absence("x", lead_d.id, "permiso", date(2026, 12, 17), date(2026, 12, 17))
    # La Noche del 17 termina el 18 a las 08:00; a las 09:00 ya no se avisa.
    warnings = coverage(replace(roster, absences=(absent,)), local(2026, 12, 18, 9))
    assert all(w.shift_key != "2026-12-17/N" for w in warnings)


# --- Validación -----------------------------------------------------------------------


def test_planilla_de_prueba_valida():
    assert validate(demo_roster()) == []


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        (
            lambda r: replace(r, rotations=(replace(r.rotations[0], pattern=("L", "X")),)),
            "no existen: X",
        ),
        (
            lambda r: replace(r, rotations=(replace(r.rotations[0], pattern=("-", "-")),)),
            "ningún turno",
        ),
        (
            lambda r: replace(r, teams=r.teams + (Team("e", "E", "otro", 0),)),
            "patrón que no existe",
        ),
        (lambda r: replace(r, teams=(replace(r.teams[0], offset=4),) + r.teams[1:]), "desfase"),
        (lambda r: replace(r, teams=r.teams + (r.teams[0],)), "equipo repetido"),
        (
            lambda r: replace(
                r, shift_types=r.shift_types + (ShiftType("X", "x", time(8), time(8)),)
            ),
            "misma hora",
        ),
        (
            lambda r: replace(
                r, staff=r.staff + (StaffMember("z", "z", "Zoe", ShiftRole.STAFF, "zz"),)
            ),
            "equipo que no existe",
        ),
        (
            lambda r: replace(r, staff=r.staff + (replace(r.staff[0], id="otro"),)),
            "persona repetido",
        ),
    ],
)
def test_validacion(change, fragment):
    problems = validate(change(demo_roster()))
    assert any(fragment in p for p in problems), problems


def test_zona_horaria_distinta():
    roster = replace(demo_roster(), tz=ZoneInfo("Europe/Madrid"))
    largo = expand(roster, date(2026, 12, 17), date(2026, 12, 17))[0]
    assert largo.starts_at == datetime(2026, 12, 17, 7, tzinfo=UTC)


def test_patron_semanal_de_lunes_a_viernes():
    roster = demo_roster()
    diurno = ShiftType("D", "Diurno", time(8), time(17))
    semana = Rotation(
        "semana", "Lunes a viernes", ("D", "D", "D", "D", "D", "-", "-"), date(2026, 12, 14)
    )
    roster = replace(
        roster,
        shift_types=roster.shift_types + (diurno,),
        rotations=roster.rotations + (semana,),
        teams=roster.teams + (Team("dia", "Diurno", "semana", 0),),
    )
    codes = {
        i.day.weekday()
        for i in expand(roster, date(2026, 12, 14), date(2026, 12, 27))
        if i.shift.code == "D"
    }
    assert codes == {0, 1, 2, 3, 4}


def test_turnos_contiguos_siguen_contiguos_en_la_hora_que_no_existe():
    tarde = ShiftType("T", "Tarde", time(16), time(0, 30))
    madrugada = ShiftType("M", "Madrugada", time(0, 30), time(8))
    end = local_instant(date(2027, 9, 5), tarde.ends, SANTIAGO)
    start = local_instant(date(2027, 9, 5), madrugada.starts, SANTIAGO)
    assert end == start == datetime(2027, 9, 5, 4, tzinfo=UTC)  # 01:00 de Santiago


def test_reemplazo_de_alguien_ausente_no_cuenta():
    roster = demo_roster()
    member = next(s for s in roster.staff if s.team_id == "b")
    roster = replace(
        roster,
        extras=(ExtraShift("e", member.id, date(2026, 12, 1), "L", ShiftRole.STAFF),),
        absences=(Absence("x", member.id, "licencia", date(2026, 12, 1), date(2026, 12, 1)),),
    )
    largo = expand(roster, date(2026, 12, 1), date(2026, 12, 1))[0]
    assert member.name not in names(largo.people)
    assert member.name in [m.name for m, _ in largo.absent]
