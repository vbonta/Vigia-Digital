"""Crea la clave con que GitHub Actions firma la app Android.

Uso:
    python tools/crear_firma_android.py                      # la deja en ~/.vigia
    python tools/crear_firma_android.py --carpeta D:/respaldo

Android instala un APK encima de otro solo si los dos están firmados con la misma clave.
GitHub Actions no conserva nada entre una compilación y otra, así que la clave vive en
dos secretos del repositorio (Settings → Secrets and variables → Actions):

    ANDROID_FIRMA_BASE64   el archivo .p12, en base64
    ANDROID_FIRMA_CLAVE    su contraseña

Es una clave de desarrollo: firma las compilaciones de prueba. La versión que se instale
en los teléfonos del hospital usará otra clave, que nunca firma compilaciones de
depuración. Ninguna de las dos va al repositorio: este script se niega a dejarla dentro.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

REPO = Path(__file__).resolve().parents[1]
DEFAULT_FOLDER = Path.home() / ".vigia"
ALIAS = "vigia"
STEM = "firma-android-desarrollo"
VALID_YEARS = 30


@dataclass(frozen=True)
class Created:
    keystore: Path
    base64_file: Path
    password_file: Path
    fingerprint: str


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def _write_private(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    if os.name == "posix":
        path.chmod(0o600)


def fingerprint(cert: x509.Certificate) -> str:
    digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def create(folder: Path, replace: bool = False, now: dt.datetime | None = None) -> Created:
    """Crea la clave, su certificado y el .p12 (con su base64 y su contraseña) en `folder`."""
    if _inside(folder, REPO):
        raise ValueError(f"La clave no puede quedar dentro del repositorio ({REPO}): "
                         "elige una carpeta fuera de él")
    keystore = folder / f"{STEM}.p12"
    base64_file = folder / f"{STEM}.p12.base64.txt"
    password_file = folder / f"{STEM}.clave.txt"
    if keystore.exists() and not replace:
        raise FileExistsError(
            f"Ya existe {keystore}. Si la reemplazas, cada teléfono tendrá que desinstalar la "
            "app una vez. Para hacerlo de todos modos: --reemplazar")

    now = now or dt.datetime.now(dt.UTC)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "Vigía Digital (desarrollo)"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Vigía Digital"),
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CL"),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365 * VALID_YEARS))
        .sign(key, hashes.SHA256())
    )
    password = secrets.token_urlsafe(24)
    data = pkcs12.serialize_key_and_certificates(
        ALIAS.encode(), key, cert, None,
        serialization.BestAvailableEncryption(password.encode()),
    )

    folder.mkdir(parents=True, exist_ok=True)
    _write_private(keystore, data)
    _write_private(base64_file, base64.b64encode(data))
    _write_private(password_file, password.encode())
    return Created(keystore, base64_file, password_file, fingerprint(cert))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--carpeta", type=Path, default=DEFAULT_FOLDER,
                        help=f"Dónde guardarla (por defecto {DEFAULT_FOLDER})")
    parser.add_argument("--reemplazar", action="store_true",
                        help="Crea una nueva aunque ya exista (obliga a reinstalar la app)")
    args = parser.parse_args(argv)
    try:
        created = create(args.carpeta, replace=args.reemplazar)
    except (ValueError, FileExistsError) as exc:
        print(exc, file=sys.stderr)
        return 1

    print(f"Clave de firma creada en {created.keystore.parent}")
    print(f"  Huella SHA-256: {created.fingerprint}\n")
    print("En GitHub: el repositorio → Settings → Secrets and variables → Actions →")
    print("New repository secret. Crea estos dos; cada comando copia el valor al portapapeles:\n")
    print("  Nombre: ANDROID_FIRMA_BASE64")
    print(f'  Set-Clipboard -Value (Get-Content -Raw "{created.base64_file}")\n')
    print("  Nombre: ANDROID_FIRMA_CLAVE")
    print(f'  Set-Clipboard -Value (Get-Content -Raw "{created.password_file}")\n')
    print("Guarda una copia de esta carpeta en un lugar seguro y no la subas a ningún lado.")
    print("Si se pierde, hay que crear otra y desinstalar la app de cada teléfono una vez.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
