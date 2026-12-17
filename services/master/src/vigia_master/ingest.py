"""Entrada de los mensajes de los nodos por MQTT.

Dos partes separadas:
- `MessageRouter` valida tópico y contenido y decide qué es cada mensaje. No sabe nada de
  MQTT, así que se prueba sola.
- `MqttSubscriber` es el cliente paho. Corre en su propio hilo y solo pasa cada mensaje al
  bucle principal; nunca toca la base de datos.

Sesión persistente (clean_session=False) con un identificador estable: si el maestro se
reinicia, el broker le guarda los eventos (QoS 1) y se los entrega al volver. Los latidos
viajan con QoS 0 y no se guardan, porque uno viejo no dice nada del presente.
"""

import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass

from pydantic import ValidationError

from vigia_common import DetectionEvent, Heartbeat, topics
from vigia_master.config import MasterConfig, MqttConfig

log = logging.getLogger(__name__)

MAX_PAYLOAD = 64 * 1024
_TOPIC = re.compile(
    r"^vigia/v1/(?P<hospital>[a-z0-9-]+)/(?P<unit>[a-z0-9-]+)/node/(?P<node>[a-z0-9-]+)/"
    r"(?P<kind>events|heartbeat)$"
)


@dataclass(frozen=True, slots=True)
class Rejected:
    reason: str


class MessageRouter:
    def __init__(self, config: MasterConfig) -> None:
        self._hospital = config.hospital_id
        self._unit = config.unit_id
        self.rejected: Counter[str] = Counter()

    @property
    def subscriptions(self) -> list[str]:
        return [
            topics.unit_events_subscription(self._hospital, self._unit),
            topics.unit_heartbeat_subscription(self._hospital, self._unit),
        ]

    def parse(self, topic: str, payload: bytes) -> DetectionEvent | Heartbeat | Rejected:
        result = self._parse(topic, payload)
        if isinstance(result, Rejected):
            self.rejected[result.reason] += 1
            log.warning("Mensaje descartado en %s: %s", topic, result.reason)
        return result

    def _parse(self, topic: str, payload: bytes) -> DetectionEvent | Heartbeat | Rejected:
        match = _TOPIC.match(topic)
        if not match:
            return Rejected("tópico desconocido")
        if (match["hospital"], match["unit"]) != (self._hospital, self._unit):
            return Rejected("tópico de otra unidad")
        if len(payload) > MAX_PAYLOAD:
            return Rejected("mensaje demasiado grande")
        model = DetectionEvent if match["kind"] == "events" else Heartbeat
        try:
            message = model.model_validate_json(payload)
        except ValidationError as exc:
            return Rejected(f"contenido inválido ({exc.error_count()} errores)")
        if (message.hospital_id, message.unit_id, message.node_id) != (
            self._hospital, self._unit, match["node"]
        ):
            # Un nodo no puede publicar a nombre de otro (en el laboratorio, además, el
            # ACL del broker solo le deja escribir en sus propios tópicos).
            return Rejected("el contenido no coincide con el tópico")
        return message


class MqttSubscriber:
    def __init__(
        self,
        config: MqttConfig,
        client_id: str,
        subscriptions: list[str],
        loop: asyncio.AbstractEventLoop,
        queue: "asyncio.Queue[tuple[str, bytes]]",
    ) -> None:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise RuntimeError("Falta paho-mqtt: pip install -e services/master") from exc
        self._config = config
        self._subscriptions = subscriptions
        self._loop = loop
        self._queue = queue
        self.connected = False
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
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.reconnect_delay_set(min_delay=1, max_delay=15)

    def start(self) -> None:
        self._client.connect_async(self._config.host, self._config.port, self._config.keepalive_s)
        self._client.loop_start()

    def stop(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()

    # Estos métodos corren en el hilo de paho.

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:  # noqa: ANN001
        if reason_code.is_failure:
            log.error("El broker rechazó la conexión: %s", reason_code)
            return
        client.subscribe([(topic, 1) for topic in self._subscriptions])
        self.connected = True
        log.info("Conectado al broker %s:%s", self._config.host, self._config.port)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:  # noqa: ANN001
        if self.connected:
            log.warning("Desconectado del broker (%s); reintentando", reason_code)
        self.connected = False

    def _on_message(self, client, userdata, message) -> None:  # noqa: ANN001
        self._loop.call_soon_threadsafe(self._enqueue, message.topic, bytes(message.payload))

    def _enqueue(self, topic: str, payload: bytes) -> None:
        try:
            self._queue.put_nowait((topic, payload))
        except asyncio.QueueFull:
            log.error("Cola de mensajes llena; se descarta un mensaje de %s", topic)
