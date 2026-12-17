"""Criterios que deciden, a partir de las personas detectadas, si hay una caída o un riesgo."""

from vigia_node.config import CriterionConfig
from vigia_node.criteria.base import Decision, FallCriterion
from vigia_node.criteria.geometric import GeometricFallCriterion
from vigia_node.criteria.geometric_v2 import GeometricFallCriterionV2

_CRITERIA = {
    "geometric-v1": GeometricFallCriterion,
    "geometric-v2": GeometricFallCriterionV2,
}


def build_criterion(config: CriterionConfig) -> FallCriterion:
    """Crea el criterio indicado en `config.name`."""
    return _CRITERIA[config.name](config)


__all__ = [
    "Decision",
    "FallCriterion",
    "GeometricFallCriterion",
    "GeometricFallCriterionV2",
    "build_criterion",
]
