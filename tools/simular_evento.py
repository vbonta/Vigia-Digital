"""Simula un nodo de detección: publica latidos y alertas por MQTT, sin cámaras.

Sirve para probar el nodo maestro y el panel de la estación, o para una demo sin montar
cámaras. Usa exactamente el mismo contrato y los mismos tópicos que un nodo real.

Uso:
    python tools/simular_evento.py latidos --salas sala-1 sala-2 sala-3
    python tools/simular_evento.py caida --sala sala-2 --cama cama-3
    python tools/simular_evento.py riesgo --sala sala-1

`latidos` sigue publicando cada 5 s hasta Ctrl+C: déjalo corriendo en otra terminal para
que las salas aparezcan vigiladas. Si lo detienes, en unos 15 s el panel las marca sin
cobertura, tal como pasaría si se cae un nodo real.

En el laboratorio el broker exige usuario y clave: --usuario nodo-sim y la clave en la
variable VIGIA_MQTT_PASSWORD.
"""

import argparse
import os
import sys
import time
import uuid

from vigia_common import (
    CameraState,
    CameraStatus,
    DetectionEvent,
    EventType,
    Heartbeat,
    topics,
    utcnow,
)


def connect(args: argparse.Namespace):  # noqa: ANN201 - cliente de paho
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        sys.exit("Falta paho-mqtt: pip install paho-mqtt")
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"{args.nodo}-{uuid.uuid4().hex[:6]}")
    if args.usuario:
        client.username_pw_set(args.usuario, os.environ.get("VIGIA_MQTT_PASSWORD"))
    try:
        client.connect(args.broker, args.puerto, keepalive=30)
    except OSError as exc:
        sys.exit(f"No se pudo conectar al broker {args.broker}:{args.puerto}: {exc}")
    client.loop_start()
    return client


def publish(client, topic: str, payload: str, qos: int) -> None:  # noqa: ANN001
    info = client.publish(topic, payload, qos=qos)
    info.wait_for_publish(timeout=5)
    if not info.is_published():
        sys.exit("El broker no confirmó el mensaje (¿usuario, clave o permisos?)")


def camera_id(room: str) -> str:
    return f"cam-sim-{room}"


def heartbeats(args: argparse.Namespace) -> int:
    client = connect(args)
    topic = topics.node_heartbeat(args.hospital, args.unidad, args.nodo)
    started = time.monotonic()
    print(f"Publicando latidos de {args.nodo} para {', '.join(args.salas)} (Ctrl+C para parar)")
    try:
        while True:
            beat = Heartbeat(
                hospital_id=args.hospital, unit_id=args.unidad, node_id=args.nodo,
                sent_at=utcnow(), interval_s=5, software_version="simulador",
                uptime_s=round(time.monotonic() - started, 1),
                cameras=tuple(
                    CameraStatus(camera_id=camera_id(room), room_id=room,
                                 state=CameraState.ONLINE, fps=10, last_frame_at=utcnow())
                    for room in args.salas
                ),
            )
            publish(client, topic, beat.model_dump_json(), qos=0)
            time.sleep(5)
    except KeyboardInterrupt:
        print("\nLatidos detenidos: en unos 15 s las salas quedarán sin cobertura.")
    finally:
        client.loop_stop()
    return 0


def event(args: argparse.Namespace, kind: EventType) -> int:
    client = connect(args)
    message = DetectionEvent(
        type=kind, hospital_id=args.hospital, unit_id=args.unidad, node_id=args.nodo,
        camera_id=camera_id(args.sala), room_id=args.sala, bed_id=args.cama,
        occurred_at=utcnow(), confidence=0.75, detector="simulador", criterion="simulador",
    )
    publish(client, topics.node_events(args.hospital, args.unidad, args.nodo),
            message.model_dump_json(), qos=1)
    client.loop_stop()
    print(f"Publicado: {kind.value} en {args.sala}" + (f" / {args.cama}" if args.cama else ""))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Simula un nodo de detección por MQTT")
    parser.add_argument("--broker", default="localhost")
    parser.add_argument("--puerto", type=int, default=1883)
    parser.add_argument("--usuario", help="Usuario MQTT (la clave va en VIGIA_MQTT_PASSWORD)")
    parser.add_argument("--hospital", default="hospital-demo")
    parser.add_argument("--unidad", default="salud-mental")
    parser.add_argument("--nodo", default="nodo-sim")
    sub = parser.add_subparsers(dest="command", required=True)
    beats = sub.add_parser("latidos", help="Publica latidos cada 5 s hasta Ctrl+C")
    beats.add_argument("--salas", nargs="+", required=True)
    for name, help_text in (
        ("caida", "Publica una caída"),
        ("riesgo", "Publica un riesgo inminente"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--sala", required=True)
        command.add_argument("--cama")
    args = parser.parse_args()

    if args.command == "latidos":
        return heartbeats(args)
    return event(args, EventType.FALL if args.command == "caida" else EventType.IMMINENT_RISK)


if __name__ == "__main__":
    sys.exit(main())
