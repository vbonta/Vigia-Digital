"""El cliente MQTT del maestro, con una versión falsa de paho (sin broker)."""

import asyncio
import sys
import threading
import types

import pytest

from vigia_master.config import MqttConfig
from vigia_master.ingest import MqttSubscriber


class FakeReason:
    def __init__(self, failure: bool = False) -> None:
        self.is_failure = failure


class FakeClient:
    instances: list["FakeClient"] = []

    def __init__(self, callback_api_version, client_id, clean_session):  # noqa: ANN001
        self.client_id, self.clean_session = client_id, clean_session
        self.subscribed = None
        self.credentials = None
        self.connected_to = None
        FakeClient.instances.append(self)

    def username_pw_set(self, user, password):  # noqa: ANN001
        self.credentials = (user, password)

    def reconnect_delay_set(self, min_delay, max_delay):  # noqa: ANN001
        pass

    def connect_async(self, host, port, keepalive):  # noqa: ANN001
        self.connected_to = (host, port)

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def subscribe(self, topics):  # noqa: ANN001
        self.subscribed = topics


@pytest.fixture
def fake_paho(monkeypatch):
    client_module = types.SimpleNamespace(
        Client=FakeClient, CallbackAPIVersion=types.SimpleNamespace(VERSION2=2)
    )
    mqtt = types.SimpleNamespace(client=client_module)
    monkeypatch.setitem(sys.modules, "paho", types.SimpleNamespace(mqtt=mqtt))
    monkeypatch.setitem(sys.modules, "paho.mqtt", mqtt)
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", client_module)
    FakeClient.instances.clear()
    return FakeClient


def test_subscribes_with_qos1_and_persistent_session(fake_paho):
    async def scenario():
        queue: asyncio.Queue = asyncio.Queue()
        config = MqttConfig(username="maestro", password="clave")
        subscriber = MqttSubscriber(config, "maestro-u", ["a/+/events", "a/+/heartbeat"],
                                    asyncio.get_running_loop(), queue)
        subscriber.start()
        client = fake_paho.instances[0]
        assert client.clean_session is False and client.client_id == "maestro-u"
        assert client.credentials == ("maestro", "clave")
        assert not subscriber.connected

        client.on_connect(client, None, None, FakeReason(), None)
        assert client.subscribed == [("a/+/events", 1), ("a/+/heartbeat", 1)]
        assert subscriber.connected

        # paho entrega los mensajes desde su propio hilo.
        message = types.SimpleNamespace(topic="a/n/events", payload=bytearray(b"{}"))
        thread = threading.Thread(target=client.on_message, args=(client, None, message))
        thread.start()
        thread.join()
        assert await asyncio.wait_for(queue.get(), 1) == ("a/n/events", b"{}")

        client.on_disconnect(client, None, None, FakeReason(True), None)
        assert not subscriber.connected

    asyncio.run(scenario())


def test_rejected_connection_is_not_connected(fake_paho):
    async def scenario():
        subscriber = MqttSubscriber(MqttConfig(), "m", ["t"], asyncio.get_running_loop(),
                                    asyncio.Queue())
        subscriber.start()
        client = fake_paho.instances[0]
        client.on_connect(client, None, None, FakeReason(failure=True), None)
        assert not subscriber.connected and client.subscribed is None

    asyncio.run(scenario())


def test_full_queue_drops_without_crashing(fake_paho):
    async def scenario():
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        subscriber = MqttSubscriber(MqttConfig(), "m", ["t"], asyncio.get_running_loop(), queue)
        subscriber._enqueue("t", b"1")
        subscriber._enqueue("t", b"2")  # cola llena: se descarta y se registra
        assert queue.qsize() == 1

    asyncio.run(scenario())
