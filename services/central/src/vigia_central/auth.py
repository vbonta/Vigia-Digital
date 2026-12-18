"""Verificación de los tokens que entrega Keycloak.

Cada petición a la API trae un token de acceso (JWT) firmado por Keycloak. Antes de
confiar en él se comprueba todo lo que un atacante podría falsificar o reutilizar:

- la firma, con las claves públicas del reino (JWKS), y solo con algoritmos asimétricos:
  nunca "none" ni HS256, que permitirían firmar con la clave pública como si fuera secreta;
- el emisor (iss), para no aceptar tokens de otro reino u otro servidor;
- la audiencia (aud), para no aceptar tokens emitidos para otra aplicación;
- la vigencia (exp, iat, nbf), con una tolerancia pequeña de reloj;
- el tipo (typ = Bearer), para no aceptar un ID token como si fuera de acceso;
- la aplicación que lo pidió (azp), que debe ser una de las nuestras.

Si llega un token firmado con una clave que no conocemos (Keycloak rota sus claves), se
vuelve a pedir el JWKS, como máximo una vez por minuto para no amplificar ataques. Si
Keycloak se cae, los tokens firmados con claves ya conocidas se siguen aceptando.
"""

import json
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import jwt

ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "ES256", "ES384")
UNIT_PREFIX = "/unidades/"


class Role(StrEnum):
    STAFF = "personal"
    SHIFT_LEAD = "jefatura"
    COORDINATION = "coordinacion"
    QUALITY = "calidad"
    IT = "informatica"


ROLE_LABELS = {
    Role.STAFF: "Personal",
    Role.SHIFT_LEAD: "Jefatura",
    Role.COORDINATION: "Coordinación",
    Role.QUALITY: "Calidad",
    Role.IT: "Informática",
}


class InvalidToken(Exception):
    """El token no es válido. El mensaje es para los registros, no para el cliente."""


class KeysUnavailable(Exception):
    """No se pudieron obtener las claves de Keycloak y no hay una copia que sirva."""


@dataclass(frozen=True, slots=True)
class Principal:
    """Quién hace la petición, según un token ya verificado."""

    subject: str
    username: str
    name: str
    email: str | None
    roles: frozenset[Role]
    units: tuple[str, ...]
    client: str
    expires_at: int

    def has_any(self, *roles: Role) -> bool:
        return bool(self.roles.intersection(roles))


class JwksCache:
    """Claves públicas del reino, con recarga cuando aparece una clave desconocida."""

    def __init__(
        self,
        fetch: Callable[[], dict[str, Any]],
        min_refresh_s: float = 60.0,
        retry_after_error_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._min_refresh_s = min_refresh_s
        self._retry_after_error_s = retry_after_error_s
        self._clock = clock
        self._keys: dict[str | None, jwt.PyJWK] = {}
        self._next_fetch_at: float | None = None
        self._last_error: str | None = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return bool(self._keys)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def key_for(self, kid: str | None) -> jwt.PyJWK:
        with self._lock:
            if kid not in self._keys and self._can_refresh():
                self._load()
            key = self._keys.get(kid)
            if key is None and kid is None and len(self._keys) == 1:
                key = next(iter(self._keys.values()))
            if key is None and not self._keys and self._last_error:
                raise KeysUnavailable(self._last_error)
        if key is None:
            raise InvalidToken(f"Clave de firma desconocida: {kid}")
        return key

    def ensure_loaded(self) -> bool:
        """Intenta cargar las claves si aún no hay ninguna. Devuelve si hay claves."""
        with self._lock:
            if not self._keys and self._can_refresh():
                self._load()
            return bool(self._keys)

    def _can_refresh(self) -> bool:
        return self._next_fetch_at is None or self._clock() >= self._next_fetch_at

    def _load(self) -> None:
        try:
            data = self._fetch()
        except Exception as exc:  # red caída, Keycloak apagado, respuesta inválida
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._next_fetch_at = self._clock() + self._retry_after_error_s
            return
        self._last_error = None
        self._next_fetch_at = self._clock() + self._min_refresh_s
        keys = {}
        for jwk in data.get("keys", []):
            if jwk.get("use", "sig") != "sig" or jwk.get("alg", "RS256") not in ALLOWED_ALGORITHMS:
                continue
            try:
                keys[jwk.get("kid")] = jwt.PyJWK(jwk)
            except jwt.PyJWKError:
                continue
        if keys:
            self._keys = keys
        else:
            self._last_error = "El JWKS no trae claves de firma utilizables"


def fetch_jwks(url: str, timeout_s: float = 5.0) -> Callable[[], dict[str, Any]]:
    def fetch() -> dict[str, Any]:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:  # noqa: S310 - URL de config
            return json.load(response)

    return fetch


class TokenVerifier:
    def __init__(
        self,
        issuer: str,
        audience: str,
        clients: list[str],
        keys: JwksCache,
        leeway_s: int = 30,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._clients = frozenset(clients)
        self.keys = keys
        self._leeway = leeway_s

    @property
    def leeway_s(self) -> int:
        return self._leeway

    def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidToken(f"Token mal formado: {exc}") from exc
        algorithm = header.get("alg")
        if algorithm not in ALLOWED_ALGORITHMS:
            raise InvalidToken(f"Algoritmo no permitido: {algorithm}")
        key = self.keys.key_for(header.get("kid"))
        try:
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=[algorithm],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidToken(str(exc)) from exc

        if claims.get("typ", "Bearer") != "Bearer":
            raise InvalidToken(f"No es un token de acceso: typ={claims.get('typ')}")
        client = claims.get("azp")
        if client not in self._clients:
            raise InvalidToken(f"Aplicación no permitida: {client}")

        realm_roles = claims.get("realm_access", {}).get("roles", [])
        roles = frozenset(Role(r) for r in realm_roles if r in Role._value2member_map_)
        units = tuple(
            sorted(
                group[len(UNIT_PREFIX):]
                for group in claims.get("groups", [])
                if isinstance(group, str) and group.startswith(UNIT_PREFIX)
                and "/" not in group[len(UNIT_PREFIX):] and group != UNIT_PREFIX
            )
        )
        username = claims.get("preferred_username") or claims["sub"]
        return Principal(
            subject=claims["sub"],
            username=username,
            name=claims.get("name") or username,
            email=claims.get("email"),
            roles=roles,
            units=units,
            client=client,
            expires_at=int(claims["exp"]),
        )
