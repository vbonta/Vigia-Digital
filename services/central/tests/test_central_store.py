from dataclasses import replace
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest
from roster_support import SANTIAGO, local

from vigia_central import audit
from vigia_central.db import applied_migrations, migrate, pending_migrations, sqlstate
from vigia_central.planilla_file import load_planilla
from vigia_central.roster import ShiftRole, ShiftType, expand, on_duty
from vigia_central.store import Conflict, Invalid, NotFound, RosterStore, StaffSpec

DEMO = Path(__file__).parents[1] / "planilla-demo.yaml"
UNIT = "salud-mental"
OTHER = "psiquiatria"
ACTOR = "keycloak:victor"
FIXED = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)


@pytest.fixture
def store(database):
    store = RosterStore(database, SANTIAGO, clock=lambda: FIXED)
    store.sync_units([(UNIT, "Salud Mental Adultos"), (OTHER, "Psiquiatría")])
    store.apply_setup(UNIT, load_planilla(DEMO).to_setup(), "cli:prueba")
    return store


def member(store, code, unit=UNIT):
    roster = store.load(unit, date(2026, 12, 1), date(2026, 12, 1))
    return next(s for s in roster.staff if s.code == code)


# --- Migraciones ----------------------------------------------------------------------


def test_migrar_dos_veces_no_hace_nada(database):
    assert pending_migrations(database) == []
    assert migrate(database) == []
    assert applied_migrations(database) == {1, 2}


# --- Planilla -------------------------------------------------------------------------


def test_cargar_y_leer_la_planilla(store):
    roster = store.load(UNIT, date(2026, 12, 17), date(2026, 12, 18))
    assert [s.code for s in roster.shift_types] == ["L", "N"]
    assert roster.shift_types[1].starts == time(20)
    assert roster.rotations[0].pattern == ("L", "N", "-", "-")
    assert [t.offset for t in roster.teams] == [0, 1, 2, 3]
    assert len(roster.staff) == 17
    assert roster.settings.min_staff == 3
    now = on_duty(roster, local(2026, 12, 17, 15))
    assert [t.id for i in now.current for t in i.teams] == ["a"]
    assert now.leads[0].member.name == "Ana Torres"


def test_volver_a_cargar_actualiza_y_desactiva(store):
    setup = load_planilla(DEMO).to_setup()
    staff = tuple(
        replace(s, name="Bruno Díaz Pérez") if s.code == "bruno-diaz" else s
        for s in setup.staff
        if s.code != "diego-rojas"
    ) + (StaffSpec("sofia-mora", "Sofía Mora", ShiftRole.STAFF, "a"),)
    result = store.apply_setup(UNIT, replace(setup, staff=staff), ACTOR)
    assert result.added == ["sofia-mora"]
    assert result.deactivated == ["diego-rojas"]
    assert "bruno-diaz" in result.updated
    roster = store.load(UNIT, date(2026, 12, 1), date(2026, 12, 1))
    by_code = {s.code: s for s in roster.staff}
    assert by_code["diego-rojas"].active is False
    assert by_code["diego-rojas"].team_id is None
    assert by_code["bruno-diaz"].name == "Bruno Díaz Pérez"
    # Quien vuelve a la planilla se reactiva con la misma identidad.
    again = store.apply_setup(UNIT, setup, ACTOR)
    assert "diego-rojas" in again.updated
    assert member(store, "diego-rojas").id == by_code["diego-rojas"].id


def test_planilla_invalida_no_toca_la_base(store):
    setup = load_planilla(DEMO).to_setup()
    bad = replace(setup, rotations=(replace(setup.rotations[0], pattern=("L", "X")),))
    with pytest.raises(Invalid, match="no existen: X"):
        store.apply_setup(UNIT, bad, ACTOR)
    assert store.load(UNIT, date(2026, 12, 1), date(2026, 12, 1)).rotations[0].pattern == (
        "L",
        "N",
        "-",
        "-",
    )


def test_unidad_inexistente(store):
    with pytest.raises(NotFound):
        store.load("no-existe", date(2026, 12, 1), date(2026, 12, 1))
    with pytest.raises(NotFound):
        store.apply_setup("no-existe", load_planilla(DEMO).to_setup(), ACTOR)


def test_quitar_un_turno_con_reemplazos_se_rechaza_entero(store):
    rosa = member(store, "rosa-campos")
    store.add_extra(UNIT, rosa.id, date(2026, 12, 20), "N", ShiftRole.STAFF, ACTOR)
    setup = load_planilla(DEMO).to_setup()
    only_day = replace(
        setup,
        shift_types=tuple(s for s in setup.shift_types if s.code == "L"),
        rotations=(replace(setup.rotations[0], pattern=("L", "-", "-", "-")),),
        staff=setup.staff[:-1],
    )
    with pytest.raises(Conflict, match="reemplazos"):
        store.apply_setup(UNIT, only_day, ACTOR)
    roster = store.load(UNIT, date(2026, 12, 20), date(2026, 12, 20))
    assert [s.code for s in roster.shift_types] == ["L", "N"]
    assert member(store, "rosa-campos").active  # la transacción se deshizo completa


# --- Ausencias ------------------------------------------------------------------------


def test_ausencia_y_su_efecto(store):
    ana = member(store, "ana-torres")
    view = store.add_absence(
        UNIT, ana.id, "licencia", date(2026, 12, 17), date(2026, 12, 19), ACTOR
    )
    assert view.member.name == "Ana Torres"
    roster = store.load(UNIT, date(2026, 12, 17), date(2026, 12, 17))
    now = on_duty(roster, local(2026, 12, 17, 15))
    assert "Ana Torres" not in [a.member.name for a in now.people]
    assert now.leads == ()
    [listed] = store.absences(UNIT, date(2026, 12, 1), date(2026, 12, 31))
    assert listed.absence.id == view.absence.id


def test_ausencias_que_se_traslapan_se_rechazan(store):
    ana = member(store, "ana-torres")
    store.add_absence(UNIT, ana.id, "licencia", date(2026, 12, 17), date(2026, 12, 19), ACTOR)
    with pytest.raises(Conflict, match="ya tiene una ausencia"):
        store.add_absence(UNIT, ana.id, "permiso", date(2026, 12, 19), date(2026, 12, 20), ACTOR)
    store.add_absence(UNIT, ana.id, "permiso", date(2026, 12, 20), date(2026, 12, 20), ACTOR)


@pytest.mark.parametrize(
    ("kind", "first", "last", "error"),
    [
        ("vacaciones", date(2026, 12, 1), date(2026, 12, 1), Invalid),
        ("licencia", date(2026, 12, 5), date(2026, 12, 1), Invalid),
        ("licencia", date(2026, 1, 1), date(2027, 6, 1), Invalid),
    ],
)
def test_ausencia_invalida(store, kind, first, last, error):
    with pytest.raises(error):
        store.add_absence(UNIT, member(store, "ana-torres").id, kind, first, last, ACTOR)


def test_ausencia_de_alguien_de_otra_unidad_o_inexistente(store):
    ana = member(store, "ana-torres")
    with pytest.raises(NotFound):
        store.add_absence(OTHER, ana.id, "licencia", date(2026, 12, 1), date(2026, 12, 1), ACTOR)
    with pytest.raises(NotFound):
        store.add_absence(
            UNIT, "no-es-un-uuid", "licencia", date(2026, 12, 1), date(2026, 12, 1), ACTOR
        )
    with pytest.raises(NotFound):
        store.add_absence(
            UNIT,
            "00000000-0000-4000-8000-000000000000",
            "licencia",
            date(2026, 12, 1),
            date(2026, 12, 1),
            ACTOR,
        )


def test_quitar_ausencia(store):
    ana = member(store, "ana-torres")
    view = store.add_absence(UNIT, ana.id, "feriado", date(2026, 12, 17), date(2026, 12, 17), ACTOR)
    with pytest.raises(NotFound):
        store.remove_absence(OTHER, view.absence.id, ACTOR)  # no se borra desde otra unidad
    removed = store.remove_absence(UNIT, view.absence.id, ACTOR)
    assert removed.absence.kind == "feriado"
    with pytest.raises(NotFound):
        store.remove_absence(UNIT, view.absence.id, ACTOR)
    assert store.absences(UNIT, date(2026, 12, 1), date(2026, 12, 31)) == []


# --- Reemplazos -----------------------------------------------------------------------


def test_reemplazo_cubre_una_ausencia(store):
    ana = member(store, "ana-torres")
    elena = member(store, "elena-soto")  # jefatura del equipo B, libre... no: B hace Largo el 18
    rosa = member(store, "rosa-campos")
    store.add_absence(UNIT, ana.id, "licencia", date(2026, 12, 17), date(2026, 12, 17), ACTOR)
    extra, who = store.add_extra(UNIT, rosa.id, date(2026, 12, 17), "L", ShiftRole.LEAD, ACTOR)
    assert who.name == "Rosa Campos"
    roster = store.load(UNIT, date(2026, 12, 17), date(2026, 12, 17))
    largo = next(
        i for i in expand(roster, date(2026, 12, 17), date(2026, 12, 17)) if i.shift.code == "L"
    )
    assert [a.member.name for a in largo.leads] == ["Rosa Campos"]
    assert largo.leads[0].extra_id == extra.id
    assert elena.team_id == "b"


def test_reemplazo_repetido_ausente_o_ya_en_el_turno(store):
    rosa = member(store, "rosa-campos")
    bruno = member(store, "bruno-diaz")
    store.add_extra(UNIT, rosa.id, date(2026, 12, 17), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(Conflict, match="ya está registrado"):
        store.add_extra(UNIT, rosa.id, date(2026, 12, 17), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(Conflict, match="por la planilla"):
        store.add_extra(UNIT, bruno.id, date(2026, 12, 17), "L", ShiftRole.STAFF, ACTOR)
    store.add_absence(UNIT, bruno.id, "permiso", date(2026, 12, 18), date(2026, 12, 18), ACTOR)
    with pytest.raises(Conflict, match="ausente"):
        store.add_extra(UNIT, bruno.id, date(2026, 12, 18), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(Invalid, match="no existe"):
        store.add_extra(UNIT, rosa.id, date(2026, 12, 18), "X", ShiftRole.STAFF, ACTOR)


def test_ausencia_sobre_un_reemplazo_se_rechaza(store):
    rosa = member(store, "rosa-campos")
    store.add_extra(UNIT, rosa.id, date(2026, 12, 20), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(Conflict, match="tiene un reemplazo el 20-12"):
        store.add_absence(UNIT, rosa.id, "licencia", date(2026, 12, 19), date(2026, 12, 21), ACTOR)


def test_quitar_reemplazo(store):
    rosa = member(store, "rosa-campos")
    extra, _ = store.add_extra(UNIT, rosa.id, date(2026, 12, 20), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(NotFound):
        store.remove_extra(OTHER, extra.id, ACTOR)
    assert store.remove_extra(UNIT, extra.id, ACTOR).day == date(2026, 12, 20)
    with pytest.raises(NotFound):
        store.remove_extra(UNIT, extra.id, ACTOR)


# --- Auditoría ------------------------------------------------------------------------


def test_cada_cambio_queda_en_la_auditoria(store, database):
    ana = member(store, "ana-torres")
    view = store.add_absence(
        UNIT, ana.id, "licencia", date(2026, 12, 17), date(2026, 12, 17), ACTOR
    )
    store.remove_absence(UNIT, view.absence.id, ACTOR)
    entries = audit.recent(database)
    assert [e.action for e in entries] == [
        "ausencia.eliminada",
        "ausencia.creada",
        "planilla.cargada",
    ]
    assert entries[0].actor == ACTOR
    assert entries[1].detail == {
        "persona": "ana-torres",
        "tipo": "licencia",
        "desde": "2026-12-17",
        "hasta": "2026-12-17",
    }
    assert entries[2].detail["nuevas"][:2] == ["ana-torres", "bruno-diaz"]
    assert audit.verify(database) == (3, None)
    assert [e.unit_id for e in audit.recent(database, unit_id=OTHER)] == []


def test_un_cambio_rechazado_no_deja_auditoria(store, database):
    rosa = member(store, "rosa-campos")
    store.add_extra(UNIT, rosa.id, date(2026, 12, 20), "N", ShiftRole.STAFF, ACTOR)
    with pytest.raises(Conflict):
        store.add_extra(UNIT, rosa.id, date(2026, 12, 20), "N", ShiftRole.STAFF, ACTOR)
    assert [e.action for e in audit.recent(database)] == ["reemplazo.creado", "planilla.cargada"]


def test_la_base_no_deja_modificar_la_auditoria(store, database):
    for statement in (
        "UPDATE audit_log SET actor = 'otro'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ):
        with pytest.raises(Exception) as caught, database.transaction() as conn:
            conn.execute(statement)
        assert sqlstate(caught.value) == "42501"


def test_la_cadena_detecta_una_entrada_alterada(store, database):
    ana = member(store, "ana-torres")
    store.add_absence(UNIT, ana.id, "licencia", date(2026, 12, 17), date(2026, 12, 17), ACTOR)
    with database.transaction() as conn:
        # Alguien con permisos de dueño desactiva los triggers y edita a mano.
        conn.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        conn.execute("UPDATE audit_log SET detail = '{}' WHERE seq = 1")
        conn.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
    assert audit.verify(database) == (2, 1)


def test_cambiar_un_tipo_de_turno(store):
    setup = load_planilla(DEMO).to_setup()
    longer = replace(
        setup,
        shift_types=(
            ShiftType("L", "Largo", time(8, 30), time(20, 30)),
            ShiftType("N", "Noche", time(20, 30), time(8, 30)),
        ),
    )
    store.apply_setup(UNIT, longer, ACTOR)
    roster = store.load(UNIT, date(2026, 12, 17), date(2026, 12, 17))
    now = on_duty(roster, local(2026, 12, 17, 8, 20))
    assert [i.shift.code for i in now.current] == ["N"]  # la noche del 16 sigue hasta 08:30
