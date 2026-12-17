"""Utilidades compartidas por las pruebas del nodo (nombre único: no chocar con el
conftest del maestro cuando pytest corre todo junto)."""

from vigia_node.detection import Person


def person(width: float, height: float, track_id: int | None = 1, score: float = 0.8) -> Person:
    """Persona con un recuadro de ancho y alto dados (normalizados), anclado en 0.1, 0.1."""
    return Person(bbox=(0.1, 0.1, 0.1 + width, 0.1 + height), score=score, track_id=track_id)


STANDING = (0.1, 0.5)  # ancho, alto: vertical
LYING = (0.5, 0.15)  # horizontal
