"""Línea de comandos del servidor central: `vigia-central`.

    vigia-central --config config.yaml comprobar                revisa Keycloak y la base
    vigia-central --config config.yaml base migrar              crea o actualiza las tablas
    vigia-central --config config.yaml planilla cargar archivo  carga la planilla de una unidad
    vigia-central --config config.yaml planilla turno           quién está de turno ahora
    vigia-central --config config.yaml planilla calendario      los próximos turnos
    vigia-central --config config.yaml maestro enlazar          token para el nodo maestro
    vigia-central --config config.yaml auditoria verificar      revisa la cadena de auditoría
    vigia-central --config config.yaml servir                   inicia la API y el panel

Los cambios hechos desde aquí quedan en la auditoría a nombre del usuario del sistema.
"""

import argparse
import getpass
import json
import logging
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import yaml
from pydantic import ValidationError

from vigia_central import audit
from vigia_central.auth import JwksCache, TokenVerifier, fetch_jwks
from vigia_central.config import CentralConfig, load_config
from vigia_central.db import Database, migrate, pending_migrations, psycopg_connector
from vigia_central.roster import ShiftRole, expand, on_duty
from vigia_central.store import RosterStore, StoreError

ENV_CONFIG = "VIGIA_CENTRAL_CONFIG"


class CliError(Exception):
    """Error que se muestra tal cual, sin traza."""


def actor() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - algunos entornos no tienen usuario
        user = "desconocido"
    return f"cli:{user}"


def build_verifier(config: CentralConfig) -> TokenVerifier:
    oidc = config.oidc
    return TokenVerifier(
        issuer=oidc.issuer.rstrip("/"),
        audience=oidc.audience,
        clients=oidc.clients,
        keys=JwksCache(fetch_jwks(oidc.certs_url)),
        leeway_s=oidc.leeway_s,
    )


def build_store(config: CentralConfig, db: Database | None = None) -> RosterStore:
    return RosterStore(db or Database(psycopg_connector(config.database)), config.tz)


def _ready_store(config: CentralConfig, args: argparse.Namespace) -> RosterStore:
    store = args.store_factory(config)
    try:
        pending = pending_migrations(store.db)
    except Exception as exc:  # noqa: BLE001 - se informa cualquier falla de conexión
        raise CliError(_db_hint(config, exc)) from exc
    if pending:
        raise CliError(
            f"Faltan migraciones de la base ({', '.join(pending)}). Ejecuta:\n"
            f"  vigia-central --config {args.config} base migrar")
    store.sync_units((u.id, u.name) for u in config.units)
    return store


def _db_hint(config: CentralConfig, exc: Exception) -> str:
    db = config.database
    first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return (f"No se pudo usar la base {db.name} en {db.host}:{db.port} como {db.user}: {first}\n"
            "¿Está corriendo PostgreSQL? docker compose -f infra/dev/docker-compose.yml ps\n"
            "¿Definiste la clave? Ver «Base de datos» en services/central/README.md")


def _unit(config: CentralConfig, requested: str | None) -> str:
    ids = [u.id for u in config.units]
    if requested:
        if requested not in ids:
            raise CliError(f"La unidad {requested} no está en config.yaml ({', '.join(ids)})")
        return requested
    if len(ids) == 1:
        return ids[0]
    raise CliError(f"Indica la unidad con --unidad ({', '.join(ids)})")


def _local(moment: datetime, config: CentralConfig) -> str:
    return moment.astimezone(config.tz).strftime("%d-%m %H:%M")


# --- Comandos -------------------------------------------------------------------------


APP_NOT_ALLOWED = ("la app del celular (%s) no está en oidc.clients de config.yaml: "
                   "los celulares se conectan y el servidor los rechaza")


def cmd_serve(config: CentralConfig, args: argparse.Namespace) -> int:
    import uvicorn

    from vigia_central.web import create_app

    store = _ready_store(config, args)
    verifier = build_verifier(config)
    if not verifier.keys.ensure_loaded():
        logging.getLogger(__name__).warning(
            "Keycloak no responde en %s (%s). El panel funcionará cuando responda.",
            config.oidc.certs_url, verifier.keys.last_error,
        )
    if not config.oidc.app_allowed:
        logging.getLogger(__name__).warning(APP_NOT_ALLOWED, config.oidc.app_client_id)
    print(f"Panel de gestión: {config.web.public_url}")
    # Con celulares y maestros conectados, Ctrl+C no espera a que ellos cierren.
    uvicorn.run(create_app(config, verifier, store), host=config.web.host,
                port=config.web.port, log_level="info", server_header=False,
                timeout_graceful_shutdown=3)
    return 0


def cmd_check(config: CentralConfig, args: argparse.Namespace) -> int:
    """Lo que hará el servidor al arrancar y al recibir el primer token, paso a paso."""
    oidc = config.oidc
    print(f"Emisor esperado:   {oidc.issuer}")
    print(f"Audiencia:         {oidc.audience}")
    print(f"Aplicaciones:      {', '.join(oidc.clients)}")
    if not oidc.app_allowed:
        print("  Aviso: " + APP_NOT_ALLOWED % oidc.app_client_id)
    print(f"Claves (JWKS):     {oidc.certs_url}")
    ok = True
    try:
        data = args.jwks_fetcher(oidc.certs_url)()
        cache = JwksCache(lambda: data)
        if not cache.ensure_loaded():
            raise ValueError(cache.last_error)
        usable = [k for k in data.get("keys", []) if k.get("use", "sig") == "sig"]
        print(f"Claves de firma:   {len(usable)}")
        for key in usable:
            print(f"  - {key.get('alg', '?')}  kid={key.get('kid')}")
    except Exception as exc:  # noqa: BLE001 - se informa cualquier falla
        ok = False
        print(f"\nNo se pudo leer el JWKS: {exc}", file=sys.stderr)
        print("¿Está corriendo Keycloak? docker compose -f infra/dev/docker-compose.yml ps",
              file=sys.stderr)

    db = config.database
    print(f"\nBase de datos:     {db.user}@{db.host}:{db.port}/{db.name}")
    try:
        store = args.store_factory(config)
        pending = pending_migrations(store.db)
        print("Migraciones:       " + (f"faltan {', '.join(pending)}" if pending else "al día"))
        if pending:
            ok = False
            print(f"  Ejecuta: vigia-central --config {args.config} base migrar")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(_db_hint(config, exc), file=sys.stderr)

    if ok:
        print("\nTodo en orden: el servidor central puede arrancar.")
    return 0 if ok else 1


def cmd_migrate(config: CentralConfig, args: argparse.Namespace) -> int:
    store = args.store_factory(config)
    try:
        done = migrate(store.db)
    except Exception as exc:  # noqa: BLE001
        raise CliError(_db_hint(config, exc)) from exc
    print("Migraciones aplicadas: " + ", ".join(done) if done else "La base ya estaba al día.")
    return 0


def cmd_db_status(config: CentralConfig, args: argparse.Namespace) -> int:
    store = args.store_factory(config)
    try:
        pending = pending_migrations(store.db)
    except Exception as exc:  # noqa: BLE001
        raise CliError(_db_hint(config, exc)) from exc
    print(f"Faltan: {', '.join(pending)}" if pending else "La base está al día.")
    return 1 if pending else 0


def cmd_roster_load(config: CentralConfig, args: argparse.Namespace) -> int:
    from vigia_central.planilla_file import load_planilla

    try:
        planilla = load_planilla(args.archivo)
    except FileNotFoundError as exc:
        raise CliError(f"No existe {args.archivo}") from exc
    except ValidationError as exc:
        lines = [f"  {'.'.join(map(str, e['loc']))}: {e['msg']}"
                 for e in exc.errors(include_input=False, include_url=False)]
        raise CliError("La planilla tiene errores:\n" + "\n".join(lines)) from exc
    unit = _unit(config, planilla.unidad)
    store = _ready_store(config, args)
    result = store.apply_setup(unit, planilla.to_setup(), actor())
    print(f"Planilla de {config.unit_name(unit)} cargada:")
    print(f"  {len(planilla.turnos)} tipos de turno, {len(planilla.patrones)} patrones, "
          f"{len(planilla.equipos)} equipos, {len(planilla.personal)} personas")
    if result.added:
        print(f"  Nuevas: {', '.join(result.added)}")
    if result.deactivated:
        print(f"  Quedan inactivas: {', '.join(result.deactivated)}")
    print(f"  Actualizadas: {len(result.updated)}")
    return 0


def _parse_moment(value: str | None, config: CentralConfig) -> datetime:
    if not value:
        return datetime.now(UTC)
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CliError("Escribe la fecha y hora así: 2026-12-18 03:00") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=config.tz)
    return moment.astimezone(UTC)


def cmd_roster_now(config: CentralConfig, args: argparse.Namespace) -> int:
    unit = _unit(config, args.unidad)
    store = _ready_store(config, args)
    at = _parse_moment(args.en, config)
    day = at.astimezone(config.tz).date()
    duty = on_duty(store.load(unit, day - timedelta(days=2), day + timedelta(days=2)), at)
    print(f"{config.unit_name(unit)} · {_local(at, config)}")
    if not duty.current and not duty.handing_over:
        print("  Nadie de turno (¿cargaste la planilla?)")
    for label, instances in (("De turno", duty.current), ("En entrega", duty.handing_over)):
        for instance in instances:
            teams = ", ".join(t.name for t in instance.teams) or "reemplazos"
            print(f"  {label}: {instance.shift.name} ({_local(instance.starts_at, config)} a "
                  f"{_local(instance.ends_at, config)}) · {teams}")
            for person in instance.people:
                tag = " [jefatura]" if person.role == ShiftRole.LEAD else ""
                extra = " (reemplazo)" if person.extra_id else ""
                print(f"    - {person.member.name}{tag}{extra}")
    if duty.next_change:
        print(f"  Próximo cambio: {_local(duty.next_change, config)}")
    return 0


def cmd_roster_calendar(config: CentralConfig, args: argparse.Namespace) -> int:
    unit = _unit(config, args.unidad)
    store = _ready_store(config, args)
    first = date.fromisoformat(args.desde) if args.desde else datetime.now(config.tz).date()
    last = first + timedelta(days=args.dias - 1)
    roster = store.load(unit, first, last)
    for instance in expand(roster, first, last):
        teams = ", ".join(t.name for t in instance.teams) or "reemplazos"
        flags = []
        if not instance.leads:
            flags.append("SIN JEFATURA")
        if len(instance.people) < roster.settings.min_staff:
            flags.append(f"{len(instance.people)} de {roster.settings.min_staff} personas")
        print(f"{instance.day:%a %d-%m}  {instance.shift.code}  {teams:<12} "
              f"{len(instance.people)} personas  {'  '.join(flags)}")
    return 0


def cmd_master_link(config: CentralConfig, args: argparse.Namespace) -> int:
    from vigia_central.live import MasterLinks

    unit = _unit(config, args.unidad)
    store = _ready_store(config, args)
    token = MasterLinks(store.db).create(unit, actor())
    print(f"Token del nodo maestro de {config.unit_name(unit)} (se muestra una sola vez):\n")
    print(f"  {token}\n")
    print("En la PowerShell del nodo maestro, antes de «vigia-master servir»:")
    print(f'  $env:VIGIA_MAESTRO_TOKEN = "{token}"')
    print("Si ya había un token, dejó de servir: el maestro debe usar este.")
    return 0


def cmd_master_list(config: CentralConfig, args: argparse.Namespace) -> int:
    from vigia_central.live import MasterLinks

    store = _ready_store(config, args)
    for row in MasterLinks(store.db).listing():
        when = (f"enlazado el {_local(row['created_at'], config)} por {row['created_by']}"
                if row["created_at"] else "sin enlazar")
        print(f"{row['id']:<24} {row['name']:<28} {when}")
    return 0


def cmd_audit_verify(config: CentralConfig, args: argparse.Namespace) -> int:
    store = _ready_store(config, args)
    count, broken = audit.verify(store.db)
    if broken is None:
        print(f"Cadena intacta: {count} entradas.")
        return 0
    print(f"La cadena está ALTERADA desde la entrada {broken} (de {count}).", file=sys.stderr)
    return 1


def cmd_audit_show(config: CentralConfig, args: argparse.Namespace) -> int:
    store = _ready_store(config, args)
    for entry in reversed(audit.recent(store.db, args.limite, args.unidad)):
        detail = json.dumps(entry.detail, ensure_ascii=False)
        print(f"{entry.seq:>5}  {_local(entry.at, config)}  {entry.actor:<20} "
              f"{entry.action:<20} {entry.unit_id or '-':<14} {detail}")
    return 0


# --- Argumentos -----------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vigia-central", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(ENV_CONFIG),
                        help=f"Ruta a config.yaml (o la variable {ENV_CONFIG})")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("servir", help="Inicia la API y el panel de gestión").set_defaults(run=cmd_serve)
    sub.add_parser("comprobar", help="Revisa Keycloak y la base").set_defaults(run=cmd_check)
    sub.add_parser("configuracion", help="Muestra la configuración validada").set_defaults(
        run=lambda config, args: print(json.dumps(
            config.model_dump(exclude={"database": {"password"}}), indent=2,
            ensure_ascii=False, default=str)) or 0)

    base = sub.add_parser("base", help="Esquema de la base").add_subparsers(
        dest="base_command", required=True)
    base.add_parser("migrar", help="Crea o actualiza las tablas").set_defaults(run=cmd_migrate)
    base.add_parser("estado", help="Muestra si faltan migraciones").set_defaults(
        run=cmd_db_status)

    roster = sub.add_parser("planilla", help="Planilla y turnos").add_subparsers(
        dest="roster_command", required=True)
    load = roster.add_parser("cargar", help="Carga la planilla de una unidad desde un YAML")
    load.add_argument("archivo")
    load.set_defaults(run=cmd_roster_load)
    now = roster.add_parser("turno", help="Quién está de turno")
    now.add_argument("--unidad")
    now.add_argument("--en", help="Otra fecha y hora, en hora del hospital: 2026-12-18 03:00")
    now.set_defaults(run=cmd_roster_now)
    cal = roster.add_parser("calendario", help="Los próximos turnos")
    cal.add_argument("--unidad")
    cal.add_argument("--desde", help="AAAA-MM-DD (por defecto, hoy)")
    cal.add_argument("--dias", type=int, default=7, choices=range(1, 43), metavar="1-42")
    cal.set_defaults(run=cmd_roster_calendar)

    masters = sub.add_parser("maestro", help="Enlace de los nodos maestros").add_subparsers(
        dest="master_command", required=True)
    link = masters.add_parser("enlazar", help="Crea (o reemplaza) el token de una unidad")
    link.add_argument("--unidad")
    link.set_defaults(run=cmd_master_link)
    masters.add_parser("listar", help="Unidades y su enlace").set_defaults(run=cmd_master_list)

    trail = sub.add_parser("auditoria", help="Registro de cambios").add_subparsers(
        dest="audit_command", required=True)
    trail.add_parser("verificar", help="Revisa la cadena").set_defaults(run=cmd_audit_verify)
    show = trail.add_parser("ver", help="Últimas entradas")
    show.add_argument("--limite", type=int, default=30)
    show.add_argument("--unidad")
    show.set_defaults(run=cmd_audit_show)
    return parser


def main(argv: Sequence[str] | None = None, store_factory=build_store,
         jwks_fetcher=fetch_jwks) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    args.store_factory = store_factory
    args.jwks_fetcher = jwks_fetcher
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
    try:
        return args.run(config, args)
    except (CliError, StoreError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
