"""Línea de comandos del nodo maestro: `vigia-master`.

En la etapa 1, Informática y coordinación administran la unidad desde aquí: personal y
PIN, estaciones, baliza y auditoría. En la etapa 2 esto pasa al panel de administración,
con inicio de sesión y doble factor.

Cada cambio queda en la auditoría a nombre del usuario del sistema operativo que lo hizo.
"""

import argparse
import asyncio
import getpass
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from vigia_common import utcnow
from vigia_master.audit import AuditLog
from vigia_master.beacon import HttpRelay, Relay
from vigia_master.config import MasterConfig, load_config
from vigia_master.coverage import CoverageTracker
from vigia_master.db import connect
from vigia_master.security import PinHasher, WeakPinError, check_pin_strength, load_or_create_pepper
from vigia_master.staff import Role, StaffDirectory
from vigia_master.stations import EnrollmentError, StationRegistry

ENV_CONFIG = "VIGIA_MASTER_CONFIG"


class CliError(Exception):
    """Error que se muestra tal cual, sin traza."""


def actor() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - algunos entornos no tienen usuario
        user = "desconocido"
    return f"cli:{user}"


def read_pin(prompt: Callable[[str], str] = getpass.getpass) -> str:
    """Pide el PIN dos veces sin mostrarlo en pantalla."""
    pin = prompt("PIN de 6 dígitos (no se muestra): ")
    try:
        check_pin_strength(pin)
    except WeakPinError as exc:
        raise CliError(str(exc)) from exc
    if prompt("Repite el PIN: ") != pin:
        raise CliError("Los PIN no coinciden")
    return pin


def build_relay(config: MasterConfig) -> Relay | None:
    beacon = config.beacon
    if beacon.kind == "http":
        return HttpRelay(beacon.on_url, beacon.off_url, beacon.timeout_s)  # type: ignore[arg-type]
    return None


class Context:
    def __init__(self, config: MasterConfig, pin_prompt: Callable[[str], str]) -> None:
        self.config = config
        self.conn = connect(config.database)
        pepper = load_or_create_pepper(config.security.pin_pepper_file)
        self.audit = AuditLog(self.conn)
        security = config.security
        self.staff = StaffDirectory(self.conn, PinHasher(pepper), self.audit,
                                    max_attempts=security.pin_max_attempts,
                                    lockout_s=security.pin_lockout_s)
        self.stations = StationRegistry(self.conn, self.audit,
                                        enrollment_ttl_s=security.enrollment_ttl_s)
        self.pin_prompt = pin_prompt


# --- Comandos -------------------------------------------------------------------------


def cmd_serve(config: MasterConfig, args: argparse.Namespace) -> int:  # pragma: no cover
    import uvicorn

    from vigia_master.app import Master
    from vigia_master.ingest import MqttSubscriber
    from vigia_master.web import create_app

    conn = connect(config.database)
    pepper = load_or_create_pepper(config.security.pin_pepper_file)
    master = Master(config, conn, PinHasher(pepper), relay=build_relay(config))
    if config.central:
        from vigia_master.central_link import CentralLink

        master.central_link = CentralLink(master, config.central)
        logging.info("Enlace con el servidor central: %s", config.central.url)

    def start_mqtt(queue: asyncio.Queue) -> Callable[[], None]:
        subscriber = MqttSubscriber(config.mqtt, config.mqtt_client_id,
                                    master.router.subscriptions, asyncio.get_running_loop(), queue)
        master.mqtt_connected = lambda: subscriber.connected
        subscriber.start()
        return subscriber.stop

    if config.web.host not in ("127.0.0.1", "localhost") and not config.web.cookie_secure:
        logging.warning("El panel atiende por la red sin TLS (cookie_secure: false). Solo para "
                        "el laboratorio: en un hospital va detrás de TLS (etapa 2).")
    if not master.staff.list():
        logging.warning("No hay personal registrado: nadie podrá tomar alertas. Agrega personas "
                        "con «vigia-master personal agregar».")
    uvicorn.run(create_app(master, start_mqtt=start_mqtt), host=config.web.host,
                port=config.web.port, log_level="info", server_header=False,
                timeout_graceful_shutdown=3)
    return 0


def cmd_staff_add(ctx: Context, args: argparse.Namespace) -> int:
    pin = read_pin(ctx.pin_prompt)
    member = ctx.staff.add(args.nombre, Role(args.rol), pin, actor=actor(),
                           username=args.usuario)
    account = f" · usuario {member.username}" if member.username else ""
    print(f"Agregada: {member.display_name} ({member.role.value}) · id {member.id[:8]}{account}")
    return 0


def cmd_staff_username(ctx: Context, args: argparse.Namespace) -> int:
    member = ctx.staff.find(args.id)
    username = None if args.quitar else args.usuario
    if not args.quitar and not username:
        raise ValueError("Indica el usuario de Keycloak o usa --quitar")
    ctx.staff.set_username(member.id, username, actor=actor())
    if username:
        print(f"{member.display_name} ahora puede actuar desde la app como «{username}».")
    else:
        print(f"{member.display_name} ya no está vinculada a una cuenta de Keycloak.")
    return 0


def cmd_staff_list(ctx: Context, args: argparse.Namespace) -> int:
    members = ctx.staff.list(include_inactive=args.todos)
    if not members:
        print("No hay personal registrado.")
        return 0
    now = utcnow()
    print(f"{'ID':<10}{'NOMBRE':<32}{'ROL':<14}{'USUARIO':<16}ESTADO")
    for member in members:
        state = "activa" if member.active else "inactiva"
        if member.is_locked(now):
            state += f", bloqueada hasta {member.locked_until:%H:%M} UTC"
        print(f"{member.id[:8]:<10}{member.display_name:<32}{member.role.value:<14}"
              f"{member.username or '-':<16}{state}")
    return 0


def _staff_action(method: str, message: str) -> Callable[[Context, argparse.Namespace], int]:
    def run(ctx: Context, args: argparse.Namespace) -> int:
        member = ctx.staff.find(args.id)
        getattr(ctx.staff, method)(member.id, actor=actor())
        print(message.format(nombre=member.display_name))
        return 0

    return run


def cmd_staff_pin(ctx: Context, args: argparse.Namespace) -> int:
    member = ctx.staff.find(args.id)
    print(f"Nuevo PIN para {member.display_name}.")
    ctx.staff.set_pin(member.id, read_pin(ctx.pin_prompt), actor=actor())
    print("PIN cambiado.")
    return 0


def cmd_station_register(ctx: Context, args: argparse.Namespace) -> int:
    station, code = ctx.stations.create_enrollment(args.nombre, actor=actor())
    _print_link(ctx, station.name, code)
    return 0


def cmd_station_renew(ctx: Context, args: argparse.Namespace) -> int:
    station = ctx.stations.find(args.id)
    try:
        code = ctx.stations.renew_enrollment(station.id, actor=actor())
    except EnrollmentError as exc:
        raise CliError(str(exc)) from exc
    _print_link(ctx, station.name, code)
    return 0


def _print_link(ctx: Context, name: str, code: str) -> None:
    minutes = ctx.config.security.enrollment_ttl_s // 60
    base = ctx.config.web.public_url.rstrip("/")
    print(f"Abre este enlace en el navegador de «{name}» antes de {minutes} minutos.")
    print("Sirve una sola vez; no lo compartas:\n")
    print(f"  {base}/estacion/registro?codigo={code}\n")


def cmd_station_list(ctx: Context, args: argparse.Namespace) -> int:
    stations = ctx.stations.list()
    if not stations:
        print("No hay estaciones.")
        return 0
    print(f"{'ID':<10}{'NOMBRE':<32}ESTADO")
    for station in stations:
        if station.revoked_at:
            state = "revocada"
        elif station.enrolled_at:
            seen = station.last_seen_at
            state = f"activa, vista {seen:%Y-%m-%d %H:%M} UTC" if seen else "activa"
        else:
            state = "esperando registro"
        print(f"{station.id[:8]:<10}{station.name:<32}{state}")
    return 0


def cmd_station_revoke(ctx: Context, args: argparse.Namespace) -> int:
    station = ctx.stations.find(args.id)
    ctx.stations.revoke(station.id, actor=actor())
    print(f"Estación «{station.name}» revocada. Su pantalla se desconecta en segundos.")
    return 0


def cmd_beacon_test(ctx: Context, args: argparse.Namespace) -> int:
    relay = build_relay(ctx.config)
    if relay is None:
        raise CliError("No hay baliza configurada (beacon.kind: ninguna)")
    ctx.audit.append(actor(), "baliza.prueba", None, {"segundos": args.segundos})
    print("Encendiendo la baliza…")
    relay.set(True)
    time.sleep(args.segundos)
    relay.set(False)
    print("Apagada. Si no se encendió, revisa la URL y la red del relé.")
    return 0


def cmd_audit_verify(ctx: Context, args: argparse.Namespace) -> int:
    broken = ctx.audit.verify()
    if broken is not None:
        print(f"ALTERADA: la cadena de auditoría se rompe en la entrada {broken}.")
        return 3
    count = ctx.conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    print(f"Auditoría íntegra: {count} entradas encadenadas.")
    return 0


_UUID = re.compile(r"\b([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def short_ids(text: str) -> str:
    """Acorta los identificadores a sus primeros 8 caracteres, como en los listados."""
    return _UUID.sub(r"\1", text)


def local_time(iso: str) -> str:
    """Hora de la base (UTC) en la hora local de este equipo."""
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def cmd_audit_show(ctx: Context, args: argparse.Namespace) -> int:
    print(f"{'N°':>6}  {'HORA LOCAL':<19}  {'QUIÉN':<20} {'ACCIÓN':<22} {'SOBRE':<9} DETALLE")
    for entry in reversed(ctx.audit.recent(args.n)):
        detail = short_ids(", ".join(f"{k}={v}" for k, v in entry.detail.items()))
        print(f"{entry.seq:>6}  {local_time(entry.at)}  {short_ids(entry.actor):<20} "
              f"{entry.action:<22} {(entry.target or '')[:8]:<9} {detail}")
    return 0


def cmd_node_list(ctx: Context, args: argparse.Namespace) -> int:
    coverage = CoverageTracker(ctx.conn, ctx.config.rooms).snapshot()
    if not coverage.nodes:
        print("Ningún nodo ha informado todavía.")
        return 0
    cameras: dict[str, list[str]] = {}
    for room in coverage.rooms:
        for camera in room.cameras:
            cameras.setdefault(camera.node_id, []).append(f"{camera.id} ({room.id})")
    print(f"{'NODO':<16}{'ESTADO':<12}{'ÚLTIMO LATIDO':<22}{'VERSIÓN':<12}CÁMARAS")
    for node in coverage.nodes:
        state = "en línea" if node.alive else "no responde"
        seen = local_time(node.last_heartbeat_at.isoformat())
        listed = ", ".join(cameras.get(node.id, [])) or "—"
        print(f"{node.id:<16}{state:<12}{seen:<22}{node.software_version:<12}{listed}")
    return 0


def cmd_node_forget(ctx: Context, args: argparse.Namespace) -> int:
    if not CoverageTracker(ctx.conn, ctx.config.rooms).forget_node(args.id):
        raise CliError(f"No hay un nodo {args.id}")
    ctx.audit.append(actor(), "nodo.retiro", args.id)
    print(f"Nodo {args.id} y sus cámaras olvidados. Si vuelve a latir, reaparece solo.")
    return 0


def cmd_camera_forget(ctx: Context, args: argparse.Namespace) -> int:
    if not CoverageTracker(ctx.conn, ctx.config.rooms).forget_camera(args.id):
        raise CliError(f"No hay una cámara {args.id}")
    ctx.audit.append(actor(), "camara.retiro", args.id)
    print(f"Cámara {args.id} olvidada: su sala ya no la cuenta.")
    return 0


# --- Argumentos -----------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vigia-master",
                                     description="Nodo maestro de Vigía Digital")
    parser.add_argument("--config", default=os.environ.get(ENV_CONFIG),
                        help=f"Ruta a config.yaml (o la variable {ENV_CONFIG})")
    sub = parser.add_subparsers(dest="command", required=True, metavar="comando")

    serve = sub.add_parser("servir", help="Inicia el servidor: panel, API y MQTT")
    serve.set_defaults(run=cmd_serve)

    staff = sub.add_parser("personal", help="Personal de la unidad y sus PIN")
    staff_sub = staff.add_subparsers(dest="action", required=True, metavar="acción")
    add = staff_sub.add_parser("agregar", help="Agrega una persona (pide su PIN)")
    add.add_argument("--nombre", required=True)
    add.add_argument("--rol", choices=[role.value for role in Role], default=Role.STAFF.value)
    add.add_argument("--usuario", help="Su cuenta de Keycloak, para actuar desde la app")
    add.set_defaults(run=cmd_staff_add)
    listing = staff_sub.add_parser("listar", help="Lista el personal")
    listing.add_argument("--todos", action="store_true", help="Incluye personas inactivas")
    listing.set_defaults(run=cmd_staff_list)
    for name, method, message, help_text in (
        ("pin", None, None, "Cambia el PIN de una persona"),
        ("desactivar", "deactivate", "{nombre} ya no puede usar su PIN.",
         "Da de baja a una persona"),
        ("reactivar", "activate", "{nombre} puede volver a usar su PIN.", "Reactiva a una persona"),
        ("desbloquear", "unlock", "{nombre} desbloqueada.", "Quita el bloqueo por PIN fallidos"),
    ):
        action = staff_sub.add_parser(name, help=help_text)
        action.add_argument("id", help="Identificador (bastan los primeros caracteres)")
        action.set_defaults(run=cmd_staff_pin if method is None else _staff_action(method, message))
    account = staff_sub.add_parser("usuario", help="Vincula su cuenta de Keycloak (para la app)")
    account.add_argument("id", help="Identificador (bastan los primeros caracteres)")
    account.add_argument("usuario", nargs="?", help="Usuario de Keycloak, p. ej. victor")
    account.add_argument("--quitar", action="store_true", help="Quita la vinculación")
    account.set_defaults(run=cmd_staff_username)

    station = sub.add_parser("estacion", help="Estaciones de enfermería (pantallas del panel)")
    station_sub = station.add_subparsers(dest="action", required=True, metavar="acción")
    register = station_sub.add_parser("registrar", help="Crea una estación y su enlace de registro")
    register.add_argument("--nombre", required=True)
    register.set_defaults(run=cmd_station_register)
    renew = station_sub.add_parser("nuevo-enlace", help="Nuevo enlace para una estación existente")
    renew.add_argument("id")
    renew.set_defaults(run=cmd_station_renew)
    station_sub.add_parser("listar", help="Lista las estaciones").set_defaults(run=cmd_station_list)
    revoke = station_sub.add_parser("revocar", help="Revoca una estación al instante")
    revoke.add_argument("id")
    revoke.set_defaults(run=cmd_station_revoke)

    beacon = sub.add_parser("baliza", help="Baliza de pasillo")
    beacon_sub = beacon.add_subparsers(dest="action", required=True, metavar="acción")
    test = beacon_sub.add_parser("probar", help="Enciende la baliza unos segundos")
    test.add_argument("--segundos", type=float, default=5.0)
    test.set_defaults(run=cmd_beacon_test)

    audit = sub.add_parser("auditoria", help="Registro de auditoría")
    audit_sub = audit.add_subparsers(dest="action", required=True, metavar="acción")
    audit_sub.add_parser("verificar", help="Comprueba que nadie alteró el registro").set_defaults(
        run=cmd_audit_verify)
    show = audit_sub.add_parser("ver", help="Muestra las últimas entradas")
    show.add_argument("-n", type=int, default=30)
    show.set_defaults(run=cmd_audit_show)

    node = sub.add_parser("nodo", help="Nodos de detección que informan al maestro")
    node_sub = node.add_subparsers(dest="action", required=True, metavar="acción")
    node_sub.add_parser("listar", help="Lista los nodos y sus cámaras").set_defaults(
        run=cmd_node_list)
    forget_node = node_sub.add_parser("olvidar", help="Quita un nodo retirado y sus cámaras")
    forget_node.add_argument("id", help="Identificador del nodo (p. ej., nodo-sim)")
    forget_node.set_defaults(run=cmd_node_forget)

    camera = sub.add_parser("camara", help="Cámaras informadas por los nodos")
    camera_sub = camera.add_subparsers(dest="action", required=True, metavar="acción")
    forget = camera_sub.add_parser("olvidar", help="Quita una cámara retirada")
    forget.add_argument("id")
    forget.set_defaults(run=cmd_camera_forget)
    return parser


def main(
    argv: Sequence[str] | None = None, pin_prompt: Callable[[str], str] = getpass.getpass
) -> int:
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
    except (ValueError, yaml.YAMLError) as exc:  # variable faltante o YAML mal escrito
        print(f"Error en la configuración: {exc}", file=sys.stderr)
        return 2

    if args.run is cmd_serve:
        return cmd_serve(config, args)
    ctx = Context(config, pin_prompt)
    try:
        return args.run(ctx, args)
    except (CliError, KeyError, ValueError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(f"Error: {message}", file=sys.stderr)
        return 1
    finally:
        ctx.conn.close()


if __name__ == "__main__":
    sys.exit(main())
