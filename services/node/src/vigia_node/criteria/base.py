from dataclasses import dataclass
from typing import Protocol

from vigia_common import EventType

from vigia_node.detection import Person


@dataclass(frozen=True, slots=True)
class Decision:
    """Lo que un criterio decidió: el tipo de evento, cuándo empezó y quién lo provocó."""

    type: EventType
    started_at: float
    """Instante (segundos, reloj monotónico) en que empezó la condición."""
    confidence: float
    person: Person


class FallCriterion(Protocol):
    """Un criterio por cámara. Recibe las personas de cada cuadro y su instante."""

    name: str

    def update(self, persons: list[Person], now: float) -> list[Decision]: ...
