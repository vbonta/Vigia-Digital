from datetime import timedelta
from pathlib import Path

import pytest
from central_support import FakeClock, FakeIdentityProvider, make_config, make_verifier
from roster_support import SANTIAGO, local
from starlette.testclient import TestClient

from vigia_central.planilla_file import load_planilla
from vigia_central.store import RosterStore
from vigia_central.web import create_app

DEMO = Path(__file__).parents[1] / "planilla-demo.yaml"
UNIT = "salud-mental"
OTHER = "psiquiatria-infantil"


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def idp():
    return FakeIdentityProvider()


@pytest.fixture
def clock():
    return Clock(local(2026, 12, 17, 15))


@pytest.fixture
def store(database):
    config = make_config()
    store = RosterStore(database, SANTIAGO)
    store.sync_units((u.id, u.name) for u in config.units)
    store.apply_setup(UNIT, load_planilla(DEMO).to_setup(), "cli:prueba")
    return store


@pytest.fixture
def client(idp, clock, store):
    app = create_app(make_config(), make_verifier(idp, FakeClock()), store, clock=clock)
    with TestClient(app, base_url="http://localhost:8100") as test_client:
        yield test_client


def as_role(idp, *roles, groups=("/unidades/salud-mental",), user="victor"):
    token = idp.token(
        realm_access={"roles": list(roles)}, groups=list(groups), preferred_username=user
    )
    return {"Authorization": f"Bearer {token}"}


def staff_id(client, headers, name):
    people = client.get(f"/api/unidades/{UNIT}/personal", headers=headers).json()
    return next(p["id"] for p in people if p["nombre"] == name)


# --- Turno actual ---------------------------------------------------------------------


def test_turno_actual(client, idp):
    body = client.get(f"/api/unidades/{UNIT}/turno", headers=as_role(idp, "jefatura")).json()
    [largo] = body["turnos"]
    assert largo["turno"] == {
        "codigo": "L",
        "nombre": "Largo",
        "inicio": "08:00",
        "termino": "20:00",
    }
    assert largo["equipos"] == [{"id": "a", "nombre": "Equipo A"}]
    assert [p["nombre"] for p in largo["personas"]][0] == "Ana Torres"
    assert body["jefatura"][0]["rol_nombre"] == "Jefatura de turno"
    assert body["personas"] == 4
    assert body["proximo_cambio"] == "2026-12-17T23:00:00Z"  # 20:00 en Santiago
    assert body["entrega"] == [] and body["entrega_hasta"] is None
    assert body["otro_momento"] is False


def test_el_turno_cambia_solo_con_la_hora(client, idp, clock):
    headers = as_role(idp, "personal")
    clock.at = local(2026, 12, 17, 20, 5)
    body = client.get(f"/api/unidades/{UNIT}/turno", headers=headers).json()
    assert [t["turno"]["codigo"] for t in body["turnos"]] == ["N"]
    assert [t["turno"]["codigo"] for t in body["entrega"]] == ["L"]
    assert body["entrega_hasta"] == "2026-12-17T23:15:00Z"
    assert body["personas"] == 8
    assert [p["nombre"] for p in body["jefatura"]] == ["Marta Vidal", "Ana Torres"]
    clock.at = local(2026, 12, 17, 20, 15)
    body = client.get(f"/api/unidades/{UNIT}/turno", headers=headers).json()
    assert body["entrega"] == []
    assert body["proximo_cambio"] == "2026-12-18T11:00:00Z"


def test_turno_en_otro_momento(client, idp):
    headers = as_role(idp, "calidad", groups=())
    body = client.get(
        f"/api/unidades/{UNIT}/turno", params={"en": "2026-12-18T03:00"}, headers=headers
    ).json()
    assert body["otro_momento"] is True
    assert body["en"] == "2026-12-18T06:00:00Z"
    assert [t["dia"] for t in body["turnos"]] == ["2026-12-17"]
    bad = client.get(f"/api/unidades/{UNIT}/turno", params={"en": "ayer"}, headers=headers)
    assert bad.status_code == 400
    far = client.get(
        f"/api/unidades/{UNIT}/turno", params={"en": "2030-01-01T00:00"}, headers=headers
    )
    assert far.status_code == 400


def test_unidad_sin_planilla(client, idp):
    headers = as_role(idp, "calidad", groups=())
    body = client.get(f"/api/unidades/{OTHER}/turno", headers=headers).json()
    assert body["planilla_vacia"] is True
    assert body["turnos"] == []


# --- Permisos -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("roles", "groups", "status"),
    [
        (["personal"], ["/unidades/salud-mental"], 200),
        (["jefatura"], ["/unidades/salud-mental"], 200),
        (["coordinacion"], ["/unidades/salud-mental"], 200),
        (["calidad"], [], 200),
        (["informatica"], ["/unidades/salud-mental"], 403),
        (["jefatura"], ["/unidades/psiquiatria-infantil"], 403),
        (["default-roles-vigia"], ["/unidades/salud-mental"], 403),
    ],
)
def test_quien_ve_la_planilla(client, idp, roles, groups, status):
    response = client.get(
        f"/api/unidades/{UNIT}/turno", headers=as_role(idp, *roles, groups=groups)
    )
    assert response.status_code == status


def test_sin_token(client):
    assert client.get(f"/api/unidades/{UNIT}/turno").status_code == 401


def test_unidad_inexistente_403(client, idp):
    response = client.get("/api/unidades/no-existe/turno", headers=as_role(idp, "calidad"))
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("roles", "groups", "status"),
    [
        (["jefatura"], ["/unidades/salud-mental"], 201),
        (["coordinacion"], ["/unidades/salud-mental"], 201),
        (["personal"], ["/unidades/salud-mental"], 403),
        (["calidad"], [], 403),
        (["jefatura"], ["/unidades/psiquiatria-infantil"], 403),
    ],
)
def test_quien_marca_ausencias(client, idp, roles, groups, status):
    person = staff_id(client, as_role(idp, "calidad", groups=()), "Bruno Díaz")
    response = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        json={"persona": person, "tipo": "permiso", "desde": "2026-12-18", "hasta": "2026-12-18"},
        headers=as_role(idp, *roles, groups=groups),
    )
    assert response.status_code == status


# --- Ausencias y reemplazos -----------------------------------------------------------


def test_ausencia_cambia_quien_esta_de_turno(client, idp):
    headers = as_role(idp, "jefatura")
    ana = staff_id(client, headers, "Ana Torres")
    created = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={"persona": ana, "tipo": "licencia", "desde": "2026-12-17", "hasta": "2026-12-17"},
    )
    assert created.status_code == 201
    assert created.json()["persona"]["nombre"] == "Ana Torres"
    assert created.json()["tipo_nombre"] == "Licencia"
    body = client.get(f"/api/unidades/{UNIT}/turno", headers=headers).json()
    assert body["jefatura"] == []
    [largo] = body["turnos"]
    assert largo["sin_jefatura"] is True
    assert largo["ausentes"][0]["persona"]["nombre"] == "Ana Torres"
    # Y se puede quitar
    absence_id = created.json()["id"]
    assert (
        client.delete(f"/api/unidades/{UNIT}/ausencias/{absence_id}", headers=headers).status_code
        == 200
    )
    assert (
        client.delete(f"/api/unidades/{UNIT}/ausencias/{absence_id}", headers=headers).status_code
        == 404
    )


def test_ausencia_traslapada_409(client, idp):
    headers = as_role(idp, "jefatura")
    ana = staff_id(client, headers, "Ana Torres")
    body = {"persona": ana, "tipo": "licencia", "desde": "2026-12-17", "hasta": "2026-12-19"}
    assert (
        client.post(f"/api/unidades/{UNIT}/ausencias", json=body, headers=headers).status_code
        == 201
    )
    again = client.post(f"/api/unidades/{UNIT}/ausencias", json=body, headers=headers)
    assert again.status_code == 409
    assert "ya tiene una ausencia" in again.json()["error"]


@pytest.mark.parametrize(
    "body",
    [
        {"persona": "x", "tipo": "vacaciones", "desde": "2026-12-17", "hasta": "2026-12-17"},
        {"persona": "x", "tipo": "licencia", "desde": "17-12-2026", "hasta": "2026-12-17"},
        {"persona": "x", "tipo": "licencia", "desde": "2026-12-17"},
        {
            "persona": "x",
            "tipo": "licencia",
            "desde": "2026-12-17",
            "hasta": "2026-12-17",
            "nota": "diagnóstico",
        },
    ],
)
def test_ausencia_con_datos_invalidos(client, idp, body):
    response = client.post(
        f"/api/unidades/{UNIT}/ausencias", json=body, headers=as_role(idp, "jefatura")
    )
    assert response.status_code == 400


def test_ausencia_de_persona_inexistente_404(client, idp):
    response = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=as_role(idp, "jefatura"),
        json={
            "persona": "no-existe",
            "tipo": "licencia",
            "desde": "2026-12-17",
            "hasta": "2026-12-17",
        },
    )
    assert response.status_code == 404


def test_ausencia_muy_lejana_400(client, idp):
    headers = as_role(idp, "jefatura")
    ana = staff_id(client, headers, "Ana Torres")
    response = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={"persona": ana, "tipo": "licencia", "desde": "2029-01-01", "hasta": "2029-01-02"},
    )
    assert response.status_code == 400


def test_solo_json_y_cuerpo_pequeno(client, idp):
    headers = as_role(idp, "jefatura")
    response = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        content="persona=x",
    )
    assert response.status_code == 415
    big = client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={
            "persona": "x" * 5000,
            "tipo": "licencia",
            "desde": "2026-12-17",
            "hasta": "2026-12-17",
        },
    )
    assert big.status_code == 413


def test_reemplazo(client, idp):
    headers = as_role(idp, "jefatura")
    rosa = staff_id(client, headers, "Rosa Campos")
    created = client.post(
        f"/api/unidades/{UNIT}/reemplazos",
        headers=headers,
        json={"persona": rosa, "dia": "2026-12-17", "turno": "L", "rol": "personal"},
    )
    assert created.status_code == 201
    extra_id = created.json()["id"]
    [largo] = client.get(f"/api/unidades/{UNIT}/turno", headers=headers).json()["turnos"]
    rosa_row = next(p for p in largo["personas"] if p["nombre"] == "Rosa Campos")
    assert rosa_row["reemplazo"] == extra_id
    again = client.post(
        f"/api/unidades/{UNIT}/reemplazos",
        headers=headers,
        json={"persona": rosa, "dia": "2026-12-17", "turno": "L"},
    )
    assert again.status_code == 409
    assert (
        client.delete(f"/api/unidades/{UNIT}/reemplazos/{extra_id}", headers=headers).status_code
        == 200
    )


def test_reemplazo_turno_inexistente(client, idp):
    headers = as_role(idp, "jefatura")
    rosa = staff_id(client, headers, "Rosa Campos")
    response = client.post(
        f"/api/unidades/{UNIT}/reemplazos",
        headers=headers,
        json={"persona": rosa, "dia": "2026-12-17", "turno": "X"},
    )
    assert response.status_code == 400


# --- Calendario, cobertura y cambios --------------------------------------------------


def test_calendario(client, idp):
    headers = as_role(idp, "jefatura")
    body = client.get(
        f"/api/unidades/{UNIT}/calendario", params={"dias": 3}, headers=headers
    ).json()
    assert body["desde"] == "2026-12-17" and body["hasta"] == "2026-12-19"
    assert [t["codigo"] for t in body["tipos"]] == ["L", "N"]
    assert len(body["turnos"]) == 6
    assert body["puede_editar"] is True
    assert body["minimo_por_turno"] == 3
    readonly = client.get(
        f"/api/unidades/{UNIT}/calendario", headers=as_role(idp, "personal")
    ).json()
    assert readonly["puede_editar"] is False
    assert (
        client.get(
            f"/api/unidades/{UNIT}/calendario", params={"dias": 100}, headers=headers
        ).status_code
        == 400
    )


def test_cobertura_avisa_falta_de_jefatura(client, idp):
    headers = as_role(idp, "jefatura")
    elena = staff_id(client, headers, "Elena Soto")  # equipo B: Largo el 18
    client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={"persona": elena, "tipo": "feriado", "desde": "2026-12-18", "hasta": "2026-12-18"},
    )
    avisos = client.get(f"/api/unidades/{UNIT}/cobertura", headers=headers).json()["avisos"]
    # Quedan 3 personas, el mínimo de la planilla: falta la jefatura, no personal.
    assert [(a["tipo"], a["turno"]) for a in avisos] == [("sin-jefatura", "2026-12-18/L")]
    assert avisos[0]["mensaje"] == "Largo del 18-12: sin jefatura de turno"


def test_cambios_recientes(client, idp):
    headers = as_role(idp, "jefatura", user="jefa.salud")
    ana = staff_id(client, headers, "Ana Torres")
    client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={"persona": ana, "tipo": "licencia", "desde": "2026-12-17", "hasta": "2026-12-17"},
    )
    entries = client.get(f"/api/unidades/{UNIT}/cambios", headers=headers).json()
    assert entries[0]["quien"] == "jefa.salud"
    assert entries[0]["accion_nombre"] == "Marcó una ausencia"
    assert entries[1]["accion"] == "planilla.cargada"
    assert (
        client.get(f"/api/unidades/{UNIT}/cambios", headers=as_role(idp, "personal")).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/unidades/{UNIT}/cambios", headers=as_role(idp, "calidad", groups=())
        ).status_code
        == 200
    )


def test_personal_activo(client, idp):
    people = client.get(f"/api/unidades/{UNIT}/personal", headers=as_role(idp, "personal")).json()
    assert len(people) == 17
    rosa = next(p for p in people if p["nombre"] == "Rosa Campos")
    assert rosa["equipo"] is None and rosa["equipo_nombre"] is None
    ana = next(p for p in people if p["nombre"] == "Ana Torres")
    assert ana["equipo_nombre"] == "Equipo A"


def test_ausencias_listado(client, idp, clock):
    headers = as_role(idp, "jefatura")
    ana = staff_id(client, headers, "Ana Torres")
    client.post(
        f"/api/unidades/{UNIT}/ausencias",
        headers=headers,
        json={"persona": ana, "tipo": "capacitacion", "desde": "2026-12-20", "hasta": "2026-12-21"},
    )
    listed = client.get(f"/api/unidades/{UNIT}/ausencias", headers=headers).json()
    assert [(a["persona"]["nombre"], a["tipo_nombre"]) for a in listed] == [
        ("Ana Torres", "Capacitación")
    ]
    clock.at += timedelta(days=10)
    assert client.get(f"/api/unidades/{UNIT}/ausencias", headers=headers).json() == []
