"""Punto de entrada del nodo: `vigia-node --config config.yaml`."""

import argparse
import logging
import os
import sys
import threading
import time
from functools import partial

import yaml
from pydantic import ValidationError
from vigia_common import Heartbeat, utcnow

from vigia_node import __version__
from vigia_node.config import NodeConfig, load_config
from vigia_node.criteria import GeometricFallCriterion
from vigia_node.detection import UltralyticsPoseTracker
from vigia_node.publisher import ConsoleTransport, EventPublisher, MqttTransport, Spool
from vigia_node.worker import CameraWorker

log = logging.getLogger("vigia_node")


def _cpu_percent() -> float | None:
    try:
        import psutil
    except ImportError:
        return None
    return psutil.cpu_percent(interval=None)


def build_heartbeat(config: NodeConfig, workers: list[CameraWorker], started: float) -> Heartbeat:
    return Heartbeat(
        hospital_id=config.hospital_id,
        unit_id=config.unit_id,
        node_id=config.node_id,
        sent_at=utcnow(),
        interval_s=config.heartbeat_interval_s,
        software_version=__version__,
        uptime_s=round(time.monotonic() - started, 1),
        cameras=tuple(worker.status() for worker in workers),
        cpu_percent=_cpu_percent(),
    )


def run(config: NodeConfig, console: bool) -> int:
    # RTSP por TCP: más estable que UDP en redes con pérdida de paquetes.
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

    transport = (
        ConsoleTransport()
        if console
        else MqttTransport(config.mqtt, client_id=f"{config.hospital_id}-{config.node_id}")
    )
    publisher = EventPublisher(transport, Spool(config.spool_dir))
    publisher.start()

    stop = threading.Event()
    workers = [
        CameraWorker(
            camera=camera,
            config=config,
            tracker_factory=partial(UltralyticsPoseTracker, config.detector),
            criterion_factory=partial(GeometricFallCriterion, config.criterion),
            publisher=publisher,
            stop=stop,
        )
        for camera in config.cameras
    ]
    for worker in workers:
        worker.start()

    started = time.monotonic()
    log.info(
        "Nodo %s en marcha: %d cámaras, unidad %s",
        config.node_id,
        len(workers),
        config.unit_id,
    )
    try:
        while any(worker.is_alive() for worker in workers):
            publisher.publish_heartbeat(build_heartbeat(config, workers, started))
            stop.wait(config.heartbeat_interval_s)
    except KeyboardInterrupt:
        log.info("Deteniendo el nodo…")
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)
        publisher.publish_heartbeat(build_heartbeat(config, workers, started))
        publisher.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vigia-node", description="Nodo de detección")
    parser.add_argument("--config", required=True, help="Ruta a config.yaml")
    parser.add_argument(
        "--console",
        action="store_true",
        help="Imprime los eventos en pantalla en vez de enviarlos por MQTT",
    )
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING"])
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        config = load_config(args.config)
    except ValidationError as exc:
        # Sin los valores ingresados: podrían incluir claves de cámaras.
        for error in exc.errors(include_input=False, include_url=False):
            where = ".".join(str(part) for part in error["loc"]) or "(raíz)"
            log.error("Configuración inválida en %s: %s", where, error["msg"])
        return 2
    except (OSError, ValueError, yaml.YAMLError) as exc:
        log.error("Configuración inválida: %s", exc)
        return 2
    return run(config, console=args.console)


if __name__ == "__main__":
    sys.exit(main())
