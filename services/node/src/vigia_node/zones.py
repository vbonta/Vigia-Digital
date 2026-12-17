"""Zonas de cama.

En una sala de hospitalización, estar acostado en la cama es lo normal. Sin zonas, un
paciente durmiendo se ve igual que alguien en el suelo: una caja más ancha que alta.

Cada cámara puede tener polígonos que marcan los colchones, en coordenadas normalizadas
de la imagen (0 a 1). Una persona horizontal cuya caja cae mayormente dentro de una
cama no cuenta para el criterio de caídas. Quien se cae de la cama queda en el suelo,
fuera de la zona, y sí cuenta. Por eso el polígono se ajusta al colchón, no al piso que
lo rodea.

Las personas que no están horizontales no se filtran: alguien de pie junto a la cama
sigue sirviendo para reconocer la transición de una caída.
"""

from collections.abc import Sequence

from vigia_node.detection import Person

Point = tuple[float, float]
Polygon = Sequence[Point]

_GRID = 6
"""Puntos por lado con que se mide qué fracción de la caja cae dentro de una zona."""


def contains(polygon: Polygon, x: float, y: float) -> bool:
    """Si el punto está dentro del polígono (algoritmo del rayo)."""
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < xi + (y - yi) * (xj - xi) / (yj - yi):
            inside = not inside
        j = i
    return inside


def overlap(bbox: tuple[float, float, float, float], polygon: Polygon) -> float:
    """Fracción aproximada de la caja que cae dentro del polígono (0 a 1)."""
    x1, y1, x2, y2 = bbox
    hits = sum(
        contains(polygon, x1 + (i + 0.5) * (x2 - x1) / _GRID, y1 + (j + 0.5) * (y2 - y1) / _GRID)
        for i in range(_GRID)
        for j in range(_GRID)
    )
    return hits / (_GRID * _GRID)


class BedZones:
    def __init__(
        self, zones: Sequence[Polygon], min_aspect_ratio: float, min_overlap: float
    ) -> None:
        self._zones = [list(zone) for zone in zones]
        self._min_aspect_ratio = min_aspect_ratio
        self._min_overlap = min_overlap

    def in_bed(self, person: Person) -> bool:
        """Si la persona está acostada dentro de una cama."""
        return person.aspect_ratio >= self._min_aspect_ratio and any(
            overlap(person.bbox, zone) >= self._min_overlap for zone in self._zones
        )

    def exclude_lying_in_bed(self, persons: list[Person]) -> list[Person]:
        if not self._zones:
            return persons
        return [p for p in persons if not self.in_bed(p)]


def zones_yaml(polygons: Sequence[Polygon], indent: int = 4) -> str:
    """Las zonas como bloque YAML listo para pegar dentro de una cámara de config.yaml."""
    pad = " " * indent
    lines = [f"{pad}bed_zones:"]
    for polygon in polygons:
        points = ", ".join(f"[{x:.3f}, {y:.3f}]" for x, y in polygon)
        lines.append(f"{pad}  - [{points}]")
    return "\n".join(lines)
