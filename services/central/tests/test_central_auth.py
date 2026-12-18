import base64
import hashlib
import hmac
import json
import time

import jwt
import pytest
from central_support import (
    AUDIENCE,
    ISSUER,
    FakeClock,
    FakeIdentityProvider,
    SigningKey,
    make_config,
    make_verifier,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import ValidationError

from vigia_central.access import (
    can_manage_roster,
    can_see_clinical,
    can_see_unit,
    visible_units,
)
from vigia_central.auth import InvalidToken, KeysUnavailable, Role

HOSPITAL = ["salud-mental", "psiquiatria-infantil"]


@pytest.fixture
def idp() -> FakeIdentityProvider:
    return FakeIdentityProvider()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def verifier(idp, clock):
    return make_verifier(idp, clock)


# --- Lo que debe aceptar ---------------------------------------------------------------


def test_token_de_keycloak_valido(verifier, idp):
    who = verifier.verify(idp.token())
    assert who.username == "victor"
    assert who.name == "Victor Bonta"
    assert who.email == "victor@example.org"
    assert who.roles == {Role.SHIFT_LEAD}  # los roles por defecto de Keycloak se ignoran
    assert who.units == ("salud-mental",)
    assert who.client == "vigia-panel"


def test_audiencia_como_texto_y_no_lista(verifier, idp):
    assert verifier.verify(idp.token(aud=AUDIENCE)).username == "victor"


def test_tolera_unos_segundos_de_diferencia_de_reloj(verifier, idp):
    now = int(time.time())
    assert verifier.verify(idp.token(exp=now - 10, iat=now - 310)).username == "victor"


def test_varias_unidades_y_grupos_ajenos(verifier, idp):
    groups = ["/unidades/salud-mental", "/unidades/psiquiatria-infantil", "/unidades",
              "/unidades/x/sub", "/otros/finanzas", "salud-mental"]
    who = verifier.verify(idp.token(groups=groups))
    assert who.units == ("psiquiatria-infantil", "salud-mental")


def test_sin_nombre_usa_el_usuario(verifier, idp):
    who = verifier.verify(idp.token(name=None, email=None))
    assert who.name == "victor"
    assert who.email is None


def test_acepta_claves_de_curva_eliptica(idp, clock):
    idp.keys = [SigningKey("ec-1", "ES256")]
    assert make_verifier(idp, clock).verify(idp.token()).username == "victor"


# --- Lo que debe rechazar --------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"exp": int(time.time()) - 120}, "vencido"),
        ({"iss": "http://localhost:8080/realms/master"}, "otro reino"),
        ({"iss": "https://atacante.example/realms/vigia"}, "otro servidor"),
        ({"aud": "account"}, "otra audiencia"),
        ({"aud": None}, "sin audiencia"),
        ({"typ": "ID"}, "ID token"),
        ({"typ": "Refresh"}, "refresh token"),
        ({"azp": "otra-app"}, "otra aplicación"),
        ({"azp": None}, "sin aplicación"),
        ({"sub": None}, "sin sujeto"),
        ({"iat": int(time.time()) + 3600}, "emitido en el futuro"),
        ({"nbf": int(time.time()) + 3600}, "aún no válido"),
    ],
)
def test_rechaza(verifier, idp, overrides, reason):
    with pytest.raises(InvalidToken):
        verifier.verify(idp.token(**overrides))


def test_rechaza_firma_de_otra_clave_con_el_mismo_kid(verifier, idp):
    impostor = SigningKey(idp.current.kid)
    with pytest.raises(InvalidToken):
        verifier.verify(impostor.sign(idp.claims()))


def test_rechaza_token_alterado(verifier, idp):
    header, payload, signature = idp.token().split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["realm_access"]["roles"] = ["informatica", "calidad"]
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    with pytest.raises(InvalidToken):
        verifier.verify(f"{header}.{forged}.{signature}")


def test_rechaza_alg_none(verifier, idp):
    unsigned = jwt.encode(idp.claims(), key=None, algorithm="none",
                          headers={"kid": idp.current.kid})
    with pytest.raises(InvalidToken, match="Algoritmo"):
        verifier.verify(unsigned)


def test_rechaza_hs256_firmado_con_la_clave_publica(verifier, idp):
    """El ataque clásico de confusión de algoritmos: usar la clave pública como secreto."""
    public_pem = idp.current.private.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "HS256", "typ": "JWT", "kid": idp.current.kid}).encode()
    ).rstrip(b"=")
    payload = base64.urlsafe_b64encode(json.dumps(idp.claims()).encode()).rstrip(b"=")
    signature = base64.urlsafe_b64encode(
        hmac.new(public_pem, header + b"." + payload, hashlib.sha256).digest()
    ).rstrip(b"=")
    with pytest.raises(InvalidToken, match="Algoritmo"):
        verifier.verify(b".".join([header, payload, signature]).decode())


@pytest.mark.parametrize("garbage", ["", "abc", "a.b", "a.b.c", "x" * 50])
def test_rechaza_basura(verifier, garbage):
    with pytest.raises(InvalidToken):
        verifier.verify(garbage)


def test_kid_desconocido_se_rechaza(verifier, idp):
    stranger = SigningKey("clave-ajena")
    with pytest.raises(InvalidToken, match="desconocida"):
        verifier.verify(stranger.sign(idp.claims()))


# --- Claves de Keycloak ----------------------------------------------------------------


def test_las_claves_se_piden_una_vez(verifier, idp):
    for _ in range(5):
        verifier.verify(idp.token())
    assert idp.fetches == 1


def test_rotacion_de_claves(verifier, idp, clock):
    verifier.verify(idp.token())
    clock.advance(61)
    new_key = idp.rotate("clave-2")
    assert verifier.verify(idp.token(key=new_key)).username == "victor"
    assert idp.fetches == 2


def test_kids_inventados_no_amplifican_consultas(verifier, idp, clock):
    verifier.verify(idp.token())
    stranger = SigningKey("inventada")
    for _ in range(20):
        with pytest.raises(InvalidToken):
            verifier.verify(stranger.sign(idp.claims()))
    assert idp.fetches == 1  # dentro del minuto no se vuelve a preguntar
    clock.advance(61)
    with pytest.raises(InvalidToken):
        verifier.verify(stranger.sign(idp.claims()))
    assert idp.fetches == 2


def test_keycloak_caido_al_arrancar(verifier, idp, clock):
    idp.down = True
    with pytest.raises(KeysUnavailable):
        verifier.verify(idp.token())
    assert verifier.keys.last_error
    idp.down = False
    with pytest.raises(KeysUnavailable):  # todavía no toca reintentar
        verifier.verify(idp.token())
    clock.advance(6)
    assert verifier.verify(idp.token()).username == "victor"


def test_keycloak_caido_despues_sigue_aceptando_claves_conocidas(verifier, idp, clock):
    verifier.verify(idp.token())
    idp.down = True
    clock.advance(3600)
    assert verifier.verify(idp.token()).username == "victor"


def test_jwks_sin_claves_de_firma(idp, clock):
    idp.keys[0].public_jwk["use"] = "enc"
    verifier = make_verifier(idp, clock)
    with pytest.raises(KeysUnavailable, match="utilizables"):
        verifier.verify(idp.token())


# --- Quién ve qué ----------------------------------------------------------------------


def who(idp, verifier, roles, groups=("/unidades/salud-mental",)):
    return verifier.verify(idp.token(realm_access={"roles": roles}, groups=list(groups)))


def test_jefatura_ve_solo_su_unidad(idp, verifier):
    boss = who(idp, verifier, ["jefatura"])
    assert visible_units(boss, HOSPITAL) == ["salud-mental"]
    assert can_see_unit(boss, "salud-mental", HOSPITAL)
    assert not can_see_unit(boss, "psiquiatria-infantil", HOSPITAL)
    assert can_manage_roster(boss, "salud-mental")
    assert not can_manage_roster(boss, "psiquiatria-infantil")
    assert can_see_clinical(boss, "salud-mental", HOSPITAL)


def test_personal_no_maneja_la_planilla(idp, verifier):
    nurse = who(idp, verifier, ["personal"])
    assert visible_units(nurse, HOSPITAL) == ["salud-mental"]
    assert not can_manage_roster(nurse, "salud-mental")
    assert can_see_clinical(nurse, "salud-mental", HOSPITAL)


def test_calidad_ve_todo_el_hospital(idp, verifier):
    quality = who(idp, verifier, ["calidad"], groups=())
    assert visible_units(quality, HOSPITAL) == HOSPITAL
    assert can_see_clinical(quality, "psiquiatria-infantil", HOSPITAL)
    assert not can_manage_roster(quality, "salud-mental")


def test_informatica_ve_equipos_pero_no_datos_clinicos(idp, verifier):
    it = who(idp, verifier, ["informatica"])
    assert visible_units(it, HOSPITAL) == HOSPITAL
    assert not can_see_clinical(it, "salud-mental", HOSPITAL)


def test_sin_rol_no_ve_nada(idp, verifier):
    nobody = who(idp, verifier, ["default-roles-vigia"])
    assert visible_units(nobody, HOSPITAL) == []
    assert not can_see_clinical(nobody, "salud-mental", HOSPITAL)


def test_rol_de_unidad_sin_unidad_no_ve_nada(idp, verifier):
    boss = who(idp, verifier, ["jefatura"], groups=())
    assert visible_units(boss, HOSPITAL) == []


def test_unidad_que_el_hospital_no_tiene(idp, verifier):
    boss = who(idp, verifier, ["jefatura"], groups=["/unidades/urgencia"])
    assert visible_units(boss, HOSPITAL) == []
    assert not can_see_clinical(boss, "urgencia", HOSPITAL)


# --- Configuración ---------------------------------------------------------------------


def test_configuracion_de_ejemplo_es_valida():
    from pathlib import Path

    from vigia_central.config import load_config

    example = Path(__file__).parents[1] / "config.example.yaml"
    config = load_config(example, environ={"CENTRAL_DB_PASSWORD": "clave-de-prueba"})
    assert config.database.password == "clave-de-prueba"
    assert config.tz.key == "America/Santiago"
    assert config.oidc.issuer == ISSUER
    assert config.oidc.certs_url == f"{ISSUER}/protocol/openid-connect/certs"
    assert config.unit_name("salud-mental") == "Salud Mental Adultos"


def test_emisor_sin_https_fuera_de_localhost():
    with pytest.raises(ValidationError, match="HTTPS"):
        make_config(oidc={"issuer": "http://keycloak.hospital.cl/realms/vigia"})
    assert make_config(oidc={"issuer": "https://sso.hospital.cl/realms/vigia"})


def test_unidades_repetidas():
    with pytest.raises(ValidationError, match="repetidas"):
        make_config(units=[{"id": "a", "name": "A"}, {"id": "a", "name": "B"}])


def test_el_panel_debe_ser_una_aplicacion_permitida():
    with pytest.raises(ValidationError, match="panel_client_id"):
        make_config(oidc={"clients": ["app-android"]})


def test_campos_desconocidos_se_rechazan():
    with pytest.raises(ValidationError):
        make_config(oidc={"isuer": ISSUER})  # error de tipeo


def test_la_clave_de_la_base_sale_del_entorno():
    from pathlib import Path

    from vigia_central.config import load_config

    example = Path(__file__).parents[1] / "config.example.yaml"
    with pytest.raises(ValueError, match="CENTRAL_DB_PASSWORD"):
        load_config(example, environ={})


def test_zona_horaria_desconocida():
    with pytest.raises(ValidationError, match="Zona horaria"):
        make_config(timezone="America/Atlantida")
