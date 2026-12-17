"""Reparto del estado a las pantallas conectadas por WebSocket.

Cada mensaje es el estado completo de la unidad, no un cambio. Así una pantalla que se
perdió un mensaje se corrige sola con el siguiente, y si una pantalla va lenta solo
recibe el estado más reciente: los intermedios ya no importan.
"""

import asyncio
from dataclasses import dataclass, field


@dataclass(eq=False)
class Subscriber:
    station_id: str
    closed: bool = False
    _queue: "asyncio.Queue[str | None]" = field(default_factory=lambda: asyncio.Queue(maxsize=1))

    def offer(self, message: str) -> None:
        """Deja solo el mensaje más reciente. Tras `close`, no acepta más."""
        if not self.closed:
            self._replace(message)

    def close(self) -> None:
        """Pide cerrar la conexión. Ningún mensaje posterior puede reemplazar este aviso."""
        self.closed = True
        self._replace(None)

    def _replace(self, message: str | None) -> None:
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(message)

    async def next(self) -> str | None:
        """El siguiente mensaje, o None si hay que cerrar."""
        return None if self.closed and self._queue.empty() else await self._queue.get()


class Hub:
    def __init__(self) -> None:
        self._subscribers: set[Subscriber] = set()

    def register(self, station_id: str) -> Subscriber:
        subscriber = Subscriber(station_id)
        self._subscribers.add(subscriber)
        return subscriber

    def unregister(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    def broadcast(self, message: str) -> None:
        for subscriber in self._subscribers:
            subscriber.offer(message)

    def disconnect_station(self, station_id: str) -> None:
        for subscriber in self._subscribers:
            if subscriber.station_id == station_id:
                subscriber.close()

    def station_ids(self) -> set[str]:
        return {subscriber.station_id for subscriber in self._subscribers}

    def __len__(self) -> int:
        return len(self._subscribers)
