"""Tópicos MQTT del sistema.

Esquema: vigia/v1/{hospital}/{unidad}/node/{nodo}/{tipo}

Cada segmento se valida como slug antes de armar el tópico, así ningún identificador
puede colar comodines o niveles extra.
"""

from vigia_common.ids import validate_slug

ROOT = "vigia/v1"


def _unit(hospital_id: str, unit_id: str) -> str:
    return f"{ROOT}/{validate_slug(hospital_id)}/{validate_slug(unit_id)}"


def node_events(hospital_id: str, unit_id: str, node_id: str) -> str:
    """Donde un nodo publica sus eventos de detección."""
    return f"{_unit(hospital_id, unit_id)}/node/{validate_slug(node_id)}/events"


def node_heartbeat(hospital_id: str, unit_id: str, node_id: str) -> str:
    """Donde un nodo publica sus latidos."""
    return f"{_unit(hospital_id, unit_id)}/node/{validate_slug(node_id)}/heartbeat"


def unit_events_subscription(hospital_id: str, unit_id: str) -> str:
    """Suscripción del nodo maestro a los eventos de todos los nodos de su unidad."""
    return f"{_unit(hospital_id, unit_id)}/node/+/events"


def unit_heartbeat_subscription(hospital_id: str, unit_id: str) -> str:
    """Suscripción del nodo maestro a los latidos de todos los nodos de su unidad."""
    return f"{_unit(hospital_id, unit_id)}/node/+/heartbeat"
