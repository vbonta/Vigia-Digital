"""PIN personales y credenciales de las estaciones.

PIN: 6 dígitos, con hash scrypt (resistente a fuerza bruta con hardware especializado) y
una "pimienta": un secreto que vive fuera de la base de datos. Con solo un millón de PIN
posibles, ningún hash los protege si alguien se lleva la base y el secreto; por eso la
defensa principal es el bloqueo tras 5 intentos fallidos, y la pimienta hace que una
copia robada de la base no sirva sola.

Estaciones: un token aleatorio de 256 bits en una cookie HttpOnly. En la base se guarda
solo su SHA-256: un token con esa entropía no necesita un hash lento.
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

PIN_LENGTH = 6
_PIN = re.compile(rf"^\d{{{PIN_LENGTH}}}$")

# PIN de 6 dígitos más usados en filtraciones públicas, además de los que el chequeo
# rechaza por patrón (todos iguales, secuencias).
_COMMON_PINS = frozenset(
    {
        "121212", "123123", "112233", "102030", "111222", "123321", "159753", "147258",
        "131313", "101010", "202020", "696969", "520520", "789456", "147852", "258456",
        "112358", "121314", "100200", "200000", "100000", "999000", "123654", "456123",
    }
)


class WeakPinError(ValueError):
    """El PIN es fácil de adivinar o no tiene el formato correcto."""


def check_pin_strength(pin: str) -> None:
    if not _PIN.match(pin):
        raise WeakPinError(f"El PIN debe tener exactamente {PIN_LENGTH} dígitos")
    if len(set(pin)) == 1:
        raise WeakPinError("El PIN no puede repetir un mismo dígito")
    steps = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:], strict=False)}
    if steps in ({1}, {9}):
        raise WeakPinError("El PIN no puede ser una secuencia como 123456 o 654321")
    if pin in _COMMON_PINS or pin[:3] == pin[3:] or pin[:2] * 3 == pin:
        raise WeakPinError("Ese PIN es de los más usados; elige otro")


@dataclass(frozen=True, slots=True)
class PinHasher:
    pepper: bytes
    log2_n: int = 15
    """Costo de scrypt: 2^15 con r=8 usa 32 MiB y ~0,1 s por intento."""
    r: int = 8
    p: int = 1

    def hash(self, pin: str) -> str:
        salt = secrets.token_bytes(16)
        digest = self._derive(pin, salt, self.log2_n, self.r, self.p)
        return "$".join(
            ("scrypt", str(self.log2_n), str(self.r), str(self.p), _b64(salt), _b64(digest))
        )

    def verify(self, pin: str, stored: str) -> bool:
        try:
            scheme, log2_n, r, p, salt, digest = stored.split("$")
            if scheme != "scrypt":
                return False
            candidate = self._derive(pin, _unb64(salt), int(log2_n), int(r), int(p))
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(candidate, _unb64(digest))

    def needs_rehash(self, stored: str) -> bool:
        """Si el hash se hizo con otro costo (p. ej., tras subirlo), conviene rehacerlo."""
        return not stored.startswith(f"scrypt${self.log2_n}${self.r}${self.p}$")

    def _derive(self, pin: str, salt: bytes, log2_n: int, r: int, p: int) -> bytes:
        peppered = hmac.new(self.pepper, pin.encode(), hashlib.sha256).digest()
        maxmem = 256 * r * (2**log2_n) + 1024 * 1024
        return hashlib.scrypt(peppered, salt=salt, n=2**log2_n, r=r, p=p, maxmem=maxmem, dklen=32)


def load_or_create_pepper(path: Path) -> bytes:
    """Lee la pimienta o la crea la primera vez (32 bytes aleatorios, solo para el dueño)."""
    if path.exists():
        pepper = bytes.fromhex(path.read_text(encoding="ascii").strip())
        if len(pepper) < 32:
            raise ValueError(f"{path} no contiene una pimienta válida de 32 bytes")
        return pepper
    path.parent.mkdir(parents=True, exist_ok=True)
    pepper = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(pepper.hex())
    return pepper


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)
