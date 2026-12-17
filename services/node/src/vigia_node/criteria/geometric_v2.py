"""Criterio geométrico v2: episodios horizontales por cámara, tolerantes a cortes del detector.

Qué corrige del v1, a partir del diagnóstico de los clips de UR Fall:

1. Cortes del detector. Durante el movimiento de una caída, el detector suele perder a la
   persona por algunas décimas de segundo y, al reencontrarla, el seguimiento le asigna
   otro identificador. El v1 reiniciaba el conteo en ambos casos. El v2 lleva un solo
   episodio horizontal por cámara, que sobrevive a cortes más breves que `max_gap_s`.

2. Transición. Una caída va de "de pie" a "en el suelo" en poco tiempo. Si alguien estuvo
   de pie hasta `transition_window_s` antes de que empiece el episodio, se confirma en
   `confirm_after_transition_s`. Si no hubo transición (alguien que ya estaba acostado,
   o que se recostó despacio pasando por estar sentado), se exige más tiempo:
   `confirm_without_transition_s`.

Por cámara y no por persona: en una sala de salud mental suele haber una persona por
cámara; con varias, basta con que una esté horizontal. Que otra persona esté de pie al
lado (por ejemplo, alguien del personal) no cancela el episodio.
"""

from dataclasses import dataclass, field

from vigia_common import EventType
from vigia_node.config import CriterionConfig
from vigia_node.criteria.base import Decision
from vigia_node.detection import Person

_EPS = 1e-6
"""Tolerancia para comparar tiempos (0,4 - 0,1 no da exactamente 0,3 en coma flotante)."""


@dataclass(frozen=True, slots=True)
class EpisodeState:
    """Lo que el criterio sabe de alguien horizontal ahora mismo.

    Sirve para explicar decisiones (tools/evaluar.py) y, más adelante, para que el panel
    muestre "persona en el suelo, confirmando" antes de que llegue la alerta.
    """

    started_at: float
    last_horizontal_at: float
    after_transition: bool
    required_s: float
    alerted: bool

    @property
    def horizontal_s(self) -> float:
        return self.last_horizontal_at - self.started_at


@dataclass(slots=True)
class _Episode:
    started_at: float
    last_horizontal_at: float
    after_transition: bool
    scores: list[float] = field(default_factory=list)
    alerted: bool = False


class GeometricFallCriterionV2:
    def __init__(self, config: CriterionConfig) -> None:
        self._config = config
        self._episode: _Episode | None = None
        self._last_upright_at: float | None = None
        self._last_alert_at: float | None = None
        self.name = config.name

    def update(self, persons: list[Person], now: float) -> list[Decision]:
        cfg = self._config
        persons = [p for p in persons if p.score >= cfg.min_score]
        horizontal = [p for p in persons if p.aspect_ratio >= cfg.min_aspect_ratio]

        if any(p.aspect_ratio <= cfg.upright_aspect_ratio for p in persons) and not horizontal:
            self._last_upright_at = now

        episode = self._episode
        if episode is not None and now - episode.last_horizontal_at > cfg.max_gap_s:
            episode = self._episode = None

        if not horizontal:
            return []

        best = max(horizontal, key=lambda p: p.score)
        if episode is None:
            transition = (
                self._last_upright_at is not None
                and now - self._last_upright_at <= cfg.transition_window_s
            )
            episode = self._episode = _Episode(
                started_at=now, last_horizontal_at=now, after_transition=transition
            )
        episode.last_horizontal_at = now
        episode.scores.append(best.score)

        confirmed = now - episode.started_at >= self._required(episode) - _EPS
        if episode.alerted or not confirmed or self._cooling_down(now):
            return []

        episode.alerted = True
        self._last_alert_at = now
        return [
            Decision(
                type=EventType.FALL,
                started_at=episode.started_at,
                confidence=sum(episode.scores) / len(episode.scores),
                person=best,
            )
        ]

    @property
    def episode(self) -> EpisodeState | None:
        """Episodio horizontal en curso, o None si no hay nadie horizontal."""
        episode = self._episode
        if episode is None:
            return None
        return EpisodeState(
            started_at=episode.started_at,
            last_horizontal_at=episode.last_horizontal_at,
            after_transition=episode.after_transition,
            required_s=self._required(episode),
            alerted=episode.alerted,
        )

    def _required(self, episode: _Episode) -> float:
        if episode.after_transition:
            return self._config.confirm_after_transition_s
        return self._config.confirm_without_transition_s

    def _cooling_down(self, now: float) -> bool:
        return (
            self._last_alert_at is not None
            and now - self._last_alert_at < self._config.cooldown_s
        )
