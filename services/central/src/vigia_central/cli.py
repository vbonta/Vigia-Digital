"""Línea de comandos del servidor central: `vigia-central`.

    vigia-central --config config.yaml servir       inicia la API y el panel de gestión
    vigia-central --config config.yaml comprobar    revisa la conexión con Keycloak
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml
from pydantic import ValidationError

from vigia_central.auth import JwksCache, TokenVerifier, fetch_jwks
from vigia_central.config import CentralConfig, load_config

ENV_CONFIG = "VIGIA_CENTRAL_CONFIG"


def build_verifier(config: CentralConfig) -> TokenVerifier:
    oidc = config.oidc
    return TokenVerifier(
        issuer=oidc.issuer.rstrip("/"),
        audience=oidc.audience,
        clients=oidc.clients,
        keys=JwksCache(fetch_jwks(oidc.certs_url)),
        leeway_s=oidc.leeway_s,
    )


def cmd_serve(config: CentralConfig, args: argparse.Namespace) -> int:
    import uvicorn

    from vigia_central.web import create_app

    verifier = build_verifier(config)
    if not verifier.keys.ensure_loaded():
        logging.getLogger(__name__).warning(
            "Keycloak no responde en %s (%s). El panel funcionará cuando responda.",
            config.oidc.certs_url, verifier.keys.last_error,
        )
    print(f"Panel de gestión: {config.web.public_url}")
    uvicorn.run(create_app(config, verifier), host=config.web.host, port=config.web.port,
                log_level="info", server_header=False)
    return 0


def cmd_check(config: CentralConfig, args: argparse.Namespace) -> int:
    """Lo mismo que hará el servidor al recibir el primer token, paso a paso."""
    oidc = config.oidc
    print(f"Emisor esperado:   {oidc.issuer}")
    print(f"Audiencia:         {oidc.audience}")
    print(f"Aplicaciones:      {', '.join(oidc.clients)}")
    print(f"Claves (JWKS):     {oidc.certs_url}")
    try:
        data = fetch_jwks(oidc.certs_url)()
    except Exception as exc:  # noqa: BLE001 - se informa cualquier falla de red
        print(f"\nNo se pudo leer el JWKS: {exc}", file=sys.stderr)
        print("¿Está corriendo Keycloak? docker compose -f infra/dev/docker-compose.yml ps",
              file=sys.stderr)
        return 1
    cache = JwksCache(lambda: data)
    if not cache.ensure_loaded():
        print(f"\nEl JWKS no sirve: {cache.last_error}", file=sys.stderr)
        return 1
    usable = [k for k in data.get("keys", []) if k.get("use", "sig") == "sig"]
    print(f"\nClaves de firma:   {len(usable)}")
    for key in usable:
        print(f"  - {key.get('alg', '?')}  kid={key.get('kid')}")
    print("\nTodo en orden: el servidor central puede verificar los tokens de Keycloak.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vigia-central", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(ENV_CONFIG),
                        help=f"Ruta a config.yaml (o la variable {ENV_CONFIG})")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("servir", help="Inicia la API y el panel de gestión").set_defaults(run=cmd_serve)
    sub.add_parser("comprobar", help="Revisa la conexión con Keycloak").set_defaults(run=cmd_check)
    sub.add_parser("configuracion", help="Muestra la configuración validada").set_defaults(
        run=lambda config, args: print(json.dumps(config.model_dump(), indent=2,
                                                  ensure_ascii=False)) or 0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    if not args.config:
        print(f"Falta --config (o la variable de entorno {ENV_CONFIG})", file=sys.stderr)
        return 2
    try:
        config = load_config(Path(args.config))
    except FileNotFoundError:
        print(f"No existe {args.config}. Copia config.example.yaml como config.yaml.",
              file=sys.stderr)
        return 2
    except ValidationError as exc:
        print("La configuración tiene errores:", file=sys.stderr)
        for error in exc.errors(include_input=False, include_url=False):
            where = ".".join(map(str, error["loc"])) or "(general)"
            print(f"  {where}: {error['msg']}", file=sys.stderr)
        return 2
    except (ValueError, yaml.YAMLError) as exc:
        print(f"Error en la configuración: {exc}", file=sys.stderr)
        return 2
    return args.run(config, args)


if __name__ == "__main__":
    sys.exit(main())
