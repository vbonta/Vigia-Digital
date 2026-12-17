"""Detección de personas y su pose, con seguimiento entre cuadros.

El resto del nodo depende solo de `PoseTracker` y `Person`. Cambiar YOLO26 por RTMPose,
o por un modelo ONNX propio, significa escribir otra clase con el mismo método `update`.
"""

from dataclasses import dataclass
from typing import Protocol

import numpy as np

from vigia_node.config import DetectorConfig


@dataclass(frozen=True, slots=True)
class Person:
    """Una persona detectada en un cuadro. Coordenadas normalizadas (0 a 1)."""

    bbox: tuple[float, float, float, float]
    """x1, y1, x2, y2."""
    score: float
    track_id: int | None = None
    keypoints: np.ndarray | None = None
    """17 puntos COCO, forma (17, 3): x, y, confianza."""
    frame_aspect: float = 1.0
    """Ancho/alto de la imagen en píxeles (4/3 en 640×480, 16/9 en 1280×720)."""

    @property
    def aspect_ratio(self) -> float:
        """Ancho/alto de la caja en píxeles.

        Las coordenadas normalizadas estiran la imagen a un cuadrado, así que su cociente
        depende del formato de la cámara. Se corrige con `frame_aspect` para que los
        umbrales del criterio signifiquen lo mismo en una cámara 4:3 y en una 16:9.
        """
        x1, y1, x2, y2 = self.bbox
        height = y2 - y1
        return (x2 - x1) / height * self.frame_aspect if height > 0 else 0.0


class PoseTracker(Protocol):
    """Recibe un cuadro BGR y devuelve las personas con su identificador de seguimiento."""

    name: str

    def update(self, frame: np.ndarray) -> list[Person]: ...


class UltralyticsPoseTracker:
    """Modelos YOLO de Ultralytics, con seguimiento ByteTrack opcional.

    Funciona con modelos de pose (personas con puntos clave) y de detección (solo
    recuadros). Se crea una instancia por cámara: el seguimiento guarda estado entre
    cuadros y no debe mezclar personas de cámaras distintas.
    """

    def __init__(self, config: DetectorConfig) -> None:
        try:
            from ultralytics import YOLO
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise RuntimeError(
                "Falta ultralytics. Instala el nodo con: pip install -e \"services/node[detector]\""
            ) from exc
        self._model = YOLO(config.model)
        self._config = config
        self.name = config.model.rsplit("/", 1)[-1].removesuffix(".pt").removesuffix(".onnx")

    def update(self, frame: np.ndarray) -> list[Person]:
        options = {
            "classes": [0],
            "conf": self._config.confidence,
            "imgsz": self._config.image_size,
            "device": self._config.device,
            "verbose": False,
        }
        if self._config.tracking:
            result = self._model.track(frame, persist=True, tracker="bytetrack.yaml", **options)
        else:
            result = self._model.predict(frame, **options)
        return _to_persons(result[0])


def _to_persons(result) -> list[Person]:  # noqa: ANN001 - objeto de ultralytics
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return []
    xyxyn = boxes.xyxyn.cpu().numpy()
    scores = boxes.conf.cpu().numpy()
    ids = boxes.id.int().cpu().numpy() if boxes.id is not None else None
    keypoints = None
    if result.keypoints is not None and result.keypoints.xyn is not None:
        xy = result.keypoints.xyn.cpu().numpy()
        conf = result.keypoints.conf
        conf = conf.cpu().numpy() if conf is not None else np.ones(xy.shape[:2])
        keypoints = np.concatenate([xy, conf[..., None]], axis=-1)

    image_height, image_width = result.orig_shape[:2]
    frame_aspect = image_width / image_height if image_height else 1.0
    persons = []
    for i in range(len(xyxyn)):
        x1, y1, x2, y2 = (float(np.clip(v, 0.0, 1.0)) for v in xyxyn[i])
        if x2 <= x1 or y2 <= y1:
            continue
        persons.append(
            Person(
                bbox=(x1, y1, x2, y2),
                score=float(scores[i]),
                track_id=int(ids[i]) if ids is not None else None,
                keypoints=keypoints[i] if keypoints is not None else None,
                frame_aspect=frame_aspect,
            )
        )
    return persons
