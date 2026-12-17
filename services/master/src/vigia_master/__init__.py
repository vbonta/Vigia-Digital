"""Nodo maestro de Vigía Digital.

Uno por unidad. Recibe los eventos y latidos de los nodos de detección, abre las alertas,
hace sonar el panel de la estación y la baliza, y registra quién toma y cierra cada alerta
con su PIN. Funciona solo, sin internet y sin el servidor central.
"""

__version__ = "0.1.0"
