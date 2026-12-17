"""Utilidades compartidas por las pruebas del maestro (nombre único: no chocar con el
conftest del nodo cuando pytest corre todo junto)."""

from datetime import UTC, datetime, timedelta

GOOD_PIN = "482915"
OTHER_PIN = "730264"


class FakeClock:
    """Reloj que solo avanza cuando la prueba lo pide."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 17, 4, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
