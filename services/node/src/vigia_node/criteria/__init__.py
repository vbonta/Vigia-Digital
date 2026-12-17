"""Criterios que deciden, a partir de las personas detectadas, si hay una caída o un riesgo."""

from vigia_node.criteria.base import Decision, FallCriterion
from vigia_node.criteria.geometric import GeometricFallCriterion

__all__ = ["Decision", "FallCriterion", "GeometricFallCriterion"]
