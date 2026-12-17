"""Evaluación de criterios sobre clips etiquetados, con las mismas métricas de la tesis.

Separa las dos partes que cuestan distinto:
- Detectar (lento): el modelo recorre cada clip una vez y las personas detectadas en cada
  cuadro se guardan en caché.
- Decidir (instantáneo): el criterio se vuelve a correr sobre la caché las veces que haga
  falta, con otros parámetros o con otro criterio.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import cv2

from vigia_node.config import CriterionConfig
from vigia_node.criteria import build_criterion
from vigia_node.criteria.geometric_v2 import EpisodeState, GeometricFallCriterionV2
from vigia_node.detection import Person, PoseTracker
from vigia_node.video import FrameSampler

DetectedFrames = list[tuple[float, list[Person]]]
"""(instante en segundos desde el inicio del clip, personas detectadas)."""

THESIS_BASELINE = {"falls_detected": 26, "falls_total": 30, "false_alarms": 7, "adl_total": 40}
"""Resultado del criterio geométrico en la tesis, sobre los mismos 70 clips."""


def cache_dir_for(
    root: Path, model: str, confidence: float, image_size: int, fps: float, tracking: bool
) -> Path:
    """Carpeta de caché para una combinación de detector. Cambiar cualquiera de estos
    valores cambia lo detectado, así que cada combinación tiene su propia caché."""
    tag = f"{Path(model).stem}_c{confidence}_i{image_size}_f{fps}"
    return root / (tag if tracking else f"{tag}_sinseg")


def label_from_name(path: Path) -> bool | None:
    """True si el clip es de caída, False si es una actividad cotidiana, None si no se sabe."""
    name = path.stem.lower()
    if "-fall-" in name or name.startswith("fall-"):
        return True
    if "-adl-" in name or name.startswith("adl-"):
        return False
    return None


def detect_clip(path: Path, tracker: PoseTracker, fps: float) -> DetectedFrames:
    """Recorre un clip con el detector, a `fps` cuadros por segundo de tiempo del video."""
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise OSError(f"No se pudo abrir {path}")
    file_fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    sampler = FrameSampler(fps)
    frames: DetectedFrames = []
    index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            t = index / file_fps
            index += 1
            if sampler.should_process(t):
                frames.append((t, tracker.update(frame)))
    finally:
        capture.release()
    return frames


def video_aspect(path: Path) -> float | None:
    """Ancho/alto del video en píxeles, leído de su cabecera (sin decodificar cuadros)."""
    capture = cv2.VideoCapture(str(path))
    try:
        width = capture.get(cv2.CAP_PROP_FRAME_WIDTH)
        height = capture.get(cv2.CAP_PROP_FRAME_HEIGHT)
    finally:
        capture.release()
    return width / height if width > 0 and height > 0 else None


def save_frames(path: Path, frames: DetectedFrames, frame_aspect: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 2,
        "frame_aspect": frame_aspect,
        "frames": [
            [round(t, 4), [[*(round(v, 5) for v in p.bbox), round(p.score, 4), p.track_id]
                           for p in persons]]
            for t, persons in frames
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def load_frames(path: Path, frame_aspect: float | None = None) -> DetectedFrames:
    """Lee una caché de detecciones.

    Las cachés nuevas guardan el formato de la imagen. Las de la primera versión (una
    lista, sin formato) lo toman de `frame_aspect`, que se lee del video con
    `video_aspect`: así no hay que volver a correr el detector.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        frame_aspect, rows = data["frame_aspect"], data["frames"]
    elif frame_aspect is None:
        raise ValueError(f"{path.name}: caché antigua sin formato de imagen; indica frame_aspect")
    else:
        rows = data
    return [
        (t, [Person(bbox=tuple(row[:4]), score=row[4], track_id=row[5],
                    frame_aspect=frame_aspect) for row in persons])
        for t, persons in rows
    ]


def alert_times(frames: DetectedFrames, config: CriterionConfig) -> list[float]:
    """Instantes en que el criterio habría alertado en este clip."""
    criterion = build_criterion(config)
    return [t for t, persons in frames if criterion.update(persons, t)]


@dataclass(frozen=True, slots=True)
class ClipResult:
    name: str
    is_fall: bool
    alerts: tuple[float, ...]
    duration_s: float

    @property
    def alerted(self) -> bool:
        return bool(self.alerts)

    @property
    def first_alert_s(self) -> float | None:
        return self.alerts[0] if self.alerts else None


@dataclass(frozen=True, slots=True)
class Summary:
    falls_total: int
    falls_detected: int
    adl_total: int
    false_alarms: int

    @property
    def sensitivity(self) -> float:
        return self.falls_detected / self.falls_total if self.falls_total else 0.0

    @property
    def precision(self) -> float:
        alerts = self.falls_detected + self.false_alarms
        return self.falls_detected / alerts if alerts else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.sensitivity
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def false_alarm_rate(self) -> float:
        return self.false_alarms / self.adl_total if self.adl_total else 0.0


def summarize(results: Iterable[ClipResult]) -> Summary:
    results = list(results)
    falls = [r for r in results if r.is_fall]
    adl = [r for r in results if not r.is_fall]
    return Summary(
        falls_total=len(falls),
        falls_detected=sum(r.alerted for r in falls),
        adl_total=len(adl),
        false_alarms=sum(r.alerted for r in adl),
    )


MISSED_CAUSES = {
    "nunca_horizontal": "nunca se ve a nadie horizontal",
    "clip_corto": "el clip termina antes de poder confirmar",
    "interrumpido": "el episodio se corta antes de confirmar",
}


@dataclass(frozen=True, slots=True)
class Explanation:
    cause: str
    """Una clave de MISSED_CAUSES, o "alerta" si el criterio alertó."""
    text: str


def explain_v2(frames: DetectedFrames, config: CriterionConfig) -> Explanation:
    """Explica en una línea qué vio geometric-v2 en un clip.

    Separa tres orígenes de una caída perdida, que se arreglan de formas distintas:
    el detector o la geometría (nunca hay alguien horizontal), la duración del clip (no
    alcanza el tiempo de confirmación; en una cámara real la persona seguiría en el
    suelo) y el criterio (el episodio se corta antes de confirmar).
    """
    criterion = GeometricFallCriterionV2(config)
    longest: EpisodeState | None = None
    max_ratio = 0.0
    for t, persons in frames:
        decided = criterion.update(persons, t)
        max_ratio = max(
            [max_ratio] + [p.aspect_ratio for p in persons if p.score >= config.min_score]
        )
        state = criterion.episode
        if decided and state is not None:
            transition = "con" if state.after_transition else "sin"
            return Explanation(
                "alerta",
                f"alerta a {t:.1f} s; horizontal desde {state.started_at:.1f} s, "
                f"{transition} transición",
            )
        if state is not None and (longest is None or state.horizontal_s >= longest.horizontal_s):
            longest = state

    end = frames[-1][0] if frames else 0.0
    if longest is None:
        return Explanation(
            "nunca_horizontal",
            f"nunca horizontal (proporción máxima {max_ratio:.2f}; clip de {end:.1f} s)",
        )
    transition = "con" if longest.after_transition else "sin"
    cause = (
        "clip_corto" if longest.started_at + longest.required_s > end else "interrumpido"
    )
    return Explanation(
        cause,
        f"horizontal {longest.horizontal_s:.1f} s desde {longest.started_at:.1f} s, "
        f"{transition} transición (pide {longest.required_s:g} s); "
        f"el clip termina a {end:.1f} s",
    )
