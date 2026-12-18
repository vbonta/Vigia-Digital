"""Un "Keycloak de bolsillo" para las pruebas: claves propias y tokens con la misma forma
que los del reino vigia."""

import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from vigia_central.auth import JwksCache, TokenVerifier
from vigia_central.config import CentralConfig

ISSUER = "http://localhost:8080/realms/vigia"
AUDIENCE = "vigia-api"
PANEL = "vigia-panel"


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SigningKey:
    def __init__(self, kid: str, algorithm: str = "RS256") -> None:
        self.kid = kid
        self.algorithm = algorithm
        if algorithm.startswith("ES"):
            self.private = ec.generate_private_key(ec.SECP256R1())
            jwk = ECAlgorithm.to_jwk(self.private.public_key(), as_dict=True)
        else:
            self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            jwk = RSAAlgorithm.to_jwk(self.private.public_key(), as_dict=True)
        self.public_jwk = {**jwk, "kid": kid, "use": "sig", "alg": algorithm}

    def sign(self, claims: dict[str, Any], headers: dict[str, Any] | None = None) -> str:
        return jwt.encode(claims, self.private, algorithm=self.algorithm,
                          headers={"kid": self.kid, **(headers or {})})


class FakeIdentityProvider:
    """Entrega el JWKS y cuenta cuántas veces se lo pidieron."""

    def __init__(self) -> None:
        self.keys = [SigningKey("clave-1")]
        self.fetches = 0
        self.down = False

    @property
    def current(self) -> SigningKey:
        return self.keys[-1]

    def rotate(self, kid: str) -> SigningKey:
        self.keys.append(SigningKey(kid))
        return self.current

    def jwks(self) -> dict[str, Any]:
        self.fetches += 1
        if self.down:
            raise ConnectionRefusedError("Keycloak no responde")
        return {"keys": [key.public_jwk for key in self.keys]}

    def claims(self, **overrides: Any) -> dict[str, Any]:
        now = int(time.time())
        claims: dict[str, Any] = {
            "exp": now + 300,
            "iat": now,
            "jti": "onrtac:prueba",
            "iss": ISSUER,
            "aud": [AUDIENCE, "account"],
            "sub": "5c7b1c1e-0000-4000-8000-000000000001",
            "typ": "Bearer",
            "azp": PANEL,
            "sid": "sesion-1",
            "acr": "1",
            "realm_access": {"roles": ["jefatura", "default-roles-vigia", "offline_access"]},
            "scope": "openid profile email",
            "email_verified": True,
            "name": "Victor Bonta",
            "preferred_username": "victor",
            "given_name": "Victor",
            "family_name": "Bonta",
            "email": "victor@example.org",
            "groups": ["/unidades/salud-mental"],
        }
        claims.update(overrides)
        return {k: v for k, v in claims.items() if v is not None}

    def token(self, key: SigningKey | None = None, **overrides: Any) -> str:
        return (key or self.current).sign(self.claims(**overrides))


def make_verifier(idp: FakeIdentityProvider, clock: FakeClock | None = None) -> TokenVerifier:
    cache = JwksCache(idp.jwks, clock=clock or FakeClock())
    return TokenVerifier(issuer=ISSUER, audience=AUDIENCE, clients=[PANEL, "vigia-app"], keys=cache)


class _OkCursor:
    def fetchone(self) -> dict[str, Any]:
        return {"ok": 1}

    def fetchall(self) -> list[dict[str, Any]]:
        return [{"ok": 1}]


class FakeConnection:
    """Una base que responde a todo con una fila: para las pruebas que no la usan."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def execute(self, query: str, params: Any = None) -> _OkCursor:
        if self.fail:
            raise ConnectionRefusedError("PostgreSQL no responde")
        return _OkCursor()

    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


def make_config(**overrides: Any) -> CentralConfig:
    raw: dict[str, Any] = {
        "hospital_id": "hospital-demo",
        "hospital_name": "Hospital de demostración",
        "database": {"password": "no-se-usa"},
        "units": [
            {"id": "salud-mental", "name": "Salud Mental Adultos"},
            {"id": "psiquiatria-infantil", "name": "Psiquiatría Infanto-juvenil"},
        ],
    }
    raw.update(overrides)
    return CentralConfig.model_validate(raw)
