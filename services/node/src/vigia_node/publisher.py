"""Envío de eventos y latidos al nodo maestro.

Un evento de caída nunca se pierde: si el maestro no responde, se guarda en una cola
local en disco y se reenvía, en orden, apenas vuelve la conexión. Los latidos no se
guardan: uno atrasado ya no dice nada útil.
"""

import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from vigia_common import DetectionEvent, Heartbeat, topics
from vigia_node.config import MqttConfig

log = logging.getLogger(__name__)


class Transport(Protocol):
    def start(self, on_connected: Callable[[], None]) -> None: ...
    def stop(self) -> None: ...
    def is_connected(self) -> bool: ...
    def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        """True si el mensaje quedó aceptado para entrega."""
        ...


class Spool:
    """Cola local, en un archivo de líneas JSON, que sobrevive a reinicios."""

    def __init__(self, directory: Path, max_entries: int = 50_000) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self._path = directory / "pending.jsonl"
        self._max = max_entries
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._read())

    def append(self, topic: str, payload: str) -> None:
        line = json.dumps({"topic": topic, "payload": payload}, ensure_ascii=False)
        with self._lock:
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            entries = self._read()
            if len(entries) > self._max:
                dropped = len(entries) - self._max
                log.error("Cola local llena: se descartan los %d eventos más antiguos", dropped)
                self._write(entries[dropped:])

    def drain(self, publish: Callable[[str, str], bool]) -> int:
        """Publica en orden. Se detiene en el primer fallo y conserva lo pendiente."""
        with self._lock:
            entries = self._read()
            sent = 0
            for entry in entries:
                if not publish(entry["topic"], entry["payload"]):
                    break
                sent += 1
            if sent:
                self._write(entries[sent:])
            return sent

    def _read(self) -> list[dict[str, str]]:
        if not self._path.exists():
            return []
        entries = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    log.error("Línea dañada en la cola local; se omite")
        return entries

    def _write(self, entries: list[dict[str, str]]) -> None:
        tmp = self._path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(self._path)


class EventPublisher:
    def __init__(self, transport: Transport, spool: Spool) -> None:
        self._transport = transport
        self._spool = spool

    def start(self) -> None:
        self._transport.start(on_connected=self.flush)

    def stop(self) -> None:
        self._transport.stop()

    def publish_event(self, event: DetectionEvent) -> None:
        topic = topics.node_events(event.hospital_id, event.unit_id, event.node_id)
        payload = event.model_dump_json()
        can_send_now = len(self._spool) == 0 and self._transport.is_connected()
        if can_send_now and self._transport.publish(topic, payload):
            return
        log.warning("Maestro no disponible: evento %s guardado en cola local", event.event_id)
        self._spool.append(topic, payload)
        if self._transport.is_connected():
            self.flush()

    def publish_heartbeat(self, beat: Heartbeat) -> None:
        if self._transport.is_connected():
            topic = topics.node_heartbeat(beat.hospital_id, beat.unit_id, beat.node_id)
            # QoS 0: un latido viejo no sirve. Con QoS 1 el broker los acumularía mientras
            # el maestro está caído y, al volver, harían parecer vivo a un nodo que ya no lo está.
            self._transport.publish(topic, beat.model_dump_json(), qos=0)

    def flush(self) -> None:
        sent = self._spool.drain(self._transport.publish)
        if sent:
            log.info("Reenviados %d eventos de la cola local", sent)


class ConsoleTransport:
    """Imprime los mensajes en la consola. Para probar el nodo sin broker MQTT."""

    def start(self, on_connected: Callable[[], None]) -> None:
        on_connected()

    def stop(self) -> None:
        pass

    def is_connected(self) -> bool:
        return True

    def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        if topic.endswith("/events"):
            print(f"[EVENTO] {topic}\n{payload}", flush=True)
        return True


class MqttTransport:
    """MQTT con QoS 1 y sesión persistente: el broker confirma cada evento recibido."""

    def __init__(self, config: MqttConfig, client_id: str) -> None:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise RuntimeError(
                "Falta paho-mqtt. Instala el nodo con: pip install -e \"services/node[mqtt]\""
            ) from exc
        self._mqtt = mqtt
        self._config = config
        self._connected = threading.Event()
        self._on_connected: Callable[[], None] = lambda: None
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=False,
        )
        if config.username:
            self._client.username_pw_set(config.username, config.password)
        if config.tls:
            self._client.tls_set(
                ca_certs=str(config.ca_file),
                certfile=str(config.cert_file),
                keyfile=str(config.key_file),
            )
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)

    def start(self, on_connected: Callable[[], None]) -> None:
        self._on_connected = on_connected
        self._client.connect_async(self._config.host, self._config.port, self._config.keepalive_s)
        self._client.loop_start()

    def stop(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        info = self._client.publish(topic, payload, qos=qos)
        return info.rc == self._mqtt.MQTT_ERR_SUCCESS

    def _handle_connect(self, client, userdata, flags, reason_code, properties) -> None:  # noqa: ANN001
        if reason_code.is_failure:
            log.error("El broker rechazó la conexión: %s", reason_code)
            return
        log.info("Conectado al broker %s:%s", self._config.host, self._config.port)
        self._connected.set()
        threading.Thread(target=self._on_connected, name="spool-flush", daemon=True).start()

    def _handle_disconnect(self, client, userdata, flags, reason_code, properties) -> None:  # noqa: ANN001
        self._connected.clear()
        log.warning("Desconectado del broker (%s); reintentando", reason_code)
