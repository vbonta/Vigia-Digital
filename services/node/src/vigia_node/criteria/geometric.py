"""Criterio geométrico: una persona que queda más ancha que alta durante un tiempo mínimo.

Es el criterio que mejor resultó en la evaluación del prototipo (26 de 30 caídas).
Mejoras respecto del prototipo:
- Histéresis: entra a "horizontal" sobre `min_aspect_ratio` y sale solo bajo
  `exit_aspect_ratio`, para no parpadear cuando el recuadro oscila cerca de 1.
- Enfriamiento por cámara, no por persona: cuando alguien cae, el seguimiento suele
  cambiarle el identificador; así un mismo evento no genera dos alertas.

Limitación conocida (la misma del prototipo): si el detector deja de ver a la persona
en el suelo antes de `min_duration_s`, no hay alerta. Se ataca en la etapa 5,
reentrenando el detector con personas en el suelo.
"""

from dataclasses import dataclass, field

from vigia_common import EventType
from vigia_node.config import CriterionConfig
from vigia_node.criteria.base import Decision
from vigia_node.detection import Person

_NO_TRACK = -1
_EPS = 1e-6


@dataclass(slots=True)
class _TrackState:
    horizontal_since: float | None = None
    last_seen: float = 0.0
    scores: list[float] = field(default_factory=list)


class GeometricFallCriterion:
    def __init__(self, config: CriterionConfig) -> None:
        self._config = config
        self._tracks: dict[int, _TrackState] = {}
        self._last_alert_at: float | None = None
        self.name = config.name

    def update(self, persons: list[Person], now: float) -> list[Decision]:
        cfg = self._config
        decisions: list[Decision] = []

        for person in (p for p in persons if p.score >= cfg.min_score):
            key = person.track_id if person.track_id is not None else _NO_TRACK
            state = self._tracks.setdefault(key, _TrackState())
            state.last_seen = now
            ratio = person.aspect_ratio

            if state.horizontal_since is None:
                if ratio >= cfg.min_aspect_ratio:
                    state.horizontal_since = now
                    state.scores = [person.score]
                continue

            if ratio < cfg.exit_aspect_ratio:
                state.horizontal_since = None
                state.scores = []
                continue

            state.scores.append(person.score)
            held = now - state.horizontal_since
            if held >= cfg.min_duration_s - _EPS and not self._cooling_down(now):
                decisions.append(
                    Decision(
                        type=EventType.FALL,
                        started_at=state.horizontal_since,
                        confidence=sum(state.scores) / len(state.scores),
                        person=person,
                    )
                )
                self._last_alert_at = now
                state.horizontal_since = None
                state.scores = []

        self._forget_stale(now)
        return decisions

    def _cooling_down(self, now: float) -> bool:
        return (
            self._last_alert_at is not None
            and now - self._last_alert_at < self._config.cooldown_s
        )

    def _forget_stale(self, now: float) -> None:
        ttl = self._config.track_ttl_s
        for key in [k for k, s in self._tracks.items() if now - s.last_seen > ttl]:
            del self._tracks[key]
