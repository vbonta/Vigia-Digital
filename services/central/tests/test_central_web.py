import pytest
from central_support import (
    ISSUER,
    FakeClock,
    FakeConnection,
    FakeIdentityProvider,
    make_config,
    make_verifier,
)
from roster_support import SANTIAGO
from starlette.testclient import TestClient

from vigia_central.db import Database
from vigia_central.store import RosterStore
from vigia_central.web import create_app


@pytest.fixture
def idp() -> FakeIdentityProvider:
    return FakeIdentityProvider()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db_state():
    return {"fail": False}


@pytest.fixture
def client(idp, clock, db_state):
    store = RosterStore(Database(lambda: FakeConnection(db_state["fail"])), SANTIAGO)
    app = create_app(make_config(), make_verifier(idp, clock), store)
    with TestClient(app, base_url="http://localhost:8100") as test_client:
        yield test_client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_yo_con_token_valido(client, idp):
    response = client.get("/api/yo", headers=bearer(idp.token()))
    assert response.status_code == 200
    body = response.json()
    assert body["usuario"] == "victor"
    assert body["nombre"] == "Victor Bonta"
    assert body["roles"] == [{"id": "jefatura", "nombre": "Jefatura"}]
    assert body["unidades"] == [{"id": "salud-mental", "nombre": "Salud Mental Adultos"}]
    assert body["unidades_visibles"] == body["unidades"]
    assert body["hospital"] == "Hospital de demostración"
    assert body["ve_planilla"] == ["salud-mental"]
    assert body["gestiona_planilla"] == ["salud-mental"]
    assert body["ve_cambios"] == ["salud-mental"]
    assert response.headers["cache-control"] == "no-store"


def test_roles_en_orden_fijo(client, idp):
    token = idp.token(realm_access={"roles": ["informatica", "personal", "calidad"]})
    roles = [r["id"] for r in client.get("/api/yo", headers=bearer(token)).json()["roles"]]
    assert roles == ["personal", "calidad", "informatica"]


def test_unidad_desconocida_se_informa_aparte(client, idp):
    token = idp.token(groups=["/unidades/salud-mental", "/unidades/urgencia"])
    body = client.get("/api/yo", headers=bearer(token)).json()
    assert [u["id"] for u in body["unidades"]] == ["salud-mental"]
    assert body["unidades_desconocidas"] == ["urgencia"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic dXNlcjpwYXNz"}, {"Authorization": "Bearer"},
     {"Authorization": "Bearer " + "x" * 20_000}],
)
def test_sin_token_401(client, headers):
    response = client.get("/api/yo", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer realm="vigia"'


def test_token_invalido_401_sin_detalles(client, idp):
    response = client.get("/api/yo", headers=bearer(idp.token(aud="account")))
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]
    assert "audience" not in response.text.lower()  # el motivo va al registro, no al cliente


def test_esquema_bearer_sin_importar_mayusculas(client, idp):
    response = client.get("/api/yo", headers={"Authorization": f"bearer {idp.token()}"})
    assert response.status_code == 200


def test_keycloak_caido_503(client, idp):
    idp.down = True
    response = client.get("/api/yo", headers=bearer(idp.token()))
    assert response.status_code == 503
    assert client.get("/api/salud").status_code == 503


def test_salud(client):
    response = client.get("/api/salud")
    assert response.status_code == 200
    assert response.json() == {"estado": "ok", "identidad": "ok", "base": "ok"}


def test_salud_sin_base(client, db_state):
    db_state["fail"] = True
    response = client.get("/api/salud")
    assert response.status_code == 503
    assert response.json()["base"] == "sin conexión"


def test_configuracion_publica(client):
    body = client.get("/api/configuracion").json()
    assert body["issuer"] == ISSUER
    assert body["client_id"] == "vigia-panel"
    assert body["authorization_endpoint"] == f"{ISSUER}/protocol/openid-connect/auth"
    assert body["token_endpoint"] == f"{ISSUER}/protocol/openid-connect/token"
    assert body["end_session_endpoint"] == f"{ISSUER}/protocol/openid-connect/logout"
    assert body["redirect_uri"] == "http://localhost:8100/"
    assert body["idle_logout_min"] == 15
    assert body["zona_horaria"] == "America/Santiago"
    assert "secret" not in str(body).lower()


def test_unidades_segun_rol(client, idp):
    boss = idp.token()
    assert [u["id"] for u in client.get("/api/unidades", headers=bearer(boss)).json()] == [
        "salud-mental"
    ]
    quality = idp.token(realm_access={"roles": ["calidad"]}, groups=[])
    assert [u["id"] for u in client.get("/api/unidades", headers=bearer(quality)).json()] == [
        "salud-mental", "psiquiatria-infantil"
    ]


def test_unidad_ajena_403(client, idp):
    token = idp.token()
    assert client.get("/api/unidades/salud-mental", headers=bearer(token)).status_code == 200
    other = client.get("/api/unidades/psiquiatria-infantil", headers=bearer(token))
    assert other.status_code == 403
    assert 'error="insufficient_scope"' in other.headers["www-authenticate"]
    # Una unidad inexistente responde igual que una ajena: no se revela qué existe.
    assert client.get("/api/unidades/no-existe", headers=bearer(token)).status_code == 403


def test_unidad_sin_token_401(client):
    assert client.get("/api/unidades/salud-mental").status_code == 401


def test_ruta_de_api_inexistente_es_json(client):
    response = client.get("/api/nada")
    assert response.status_code == 404
    assert response.json() == {"error": "No existe"}


def test_cabeceras_de_seguridad(client):
    response = client.get("/")
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "connect-src 'self' http://localhost:8080" in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_archivos_del_panel(client):
    for path, kind in [("/static/app.js", "javascript"), ("/static/oidc.js", "javascript"),
                       ("/static/gestion.css", "css"), ("/static/favicon.svg", "svg")]:
        response = client.get(path)
        assert response.status_code == 200, path
        assert kind in response.headers["content-type"]
        assert response.headers["cache-control"] == "no-cache"


def test_post_no_permitido(client, idp):
    assert client.post("/api/yo", headers=bearer(idp.token())).status_code == 405
