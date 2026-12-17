"""Un hilo por cámara: lee video, detecta, aplica el criterio y publica eventos."""

import logging
import threading
from collections.abc import Callable
from datetime import timedelta

from vigia_common import BBox, CameraState, CameraStatus, DetectionEvent, utcnow
from vigia_node.config import CameraConfig, NodeConfig
from vigia_node.criteria import Decision, FallCriterion
from vigia_node.detection import PoseTracker
from vigia_node.publisher import EventPublisher
from vigia_node.video import FpsMeter, VideoSource
from vigia_node.zones import BedZones

log = logging.getLogger(__name__)

STALE_AFTER_S = 5.0
"""Sin cuadros durante este tiempo, la cámara se reporta fuera de línea."""


class CameraWorker(threading.Thread):
    def __init__(
        self,
        camera: CameraConfig,
        config: NodeConfig,
        tracker_factory: Callable[[], PoseTracker],
        criterion_factory: Callable[[], FallCriterion],
        publisher: EventPublisher,
        stop: threading.Event,
        source_factory: Callable[[CameraConfig, float], VideoSource] = VideoSource,
    ) -> None:
        super().__init__(name=f"camera-{camera.id}", daemon=True)
        self.camera = camera
        self._config = config
        self._tracker_factory = tracker_factory
        self._criterion_factory = criterion_factory
        self._publisher = publisher
        self._stop_event = stop
        self._source_factory = source_factory
        self._fps = FpsMeter()
        self._last_frame_t: float | None = None
        self._source: VideoSource | None = None
        self.events_published = 0

    def run(self) -> None:
        try:
            tracker = self._tracker_factory()
            criterion = self._criterion_factory()
            beds = BedZones(
                self.camera.bed_zones,
                self._config.criterion.min_aspect_ratio,
                self._config.criterion.bed_overlap,
            )
            self._source = self._source_factory(self.camera, self._config.processing.target_fps)
            log.info("Vigilando %s (%s)", self.camera.id, self.camera.safe_source)
            for t, frame in self._source.frames(self._stop_event):
                self._fps.tick(t)
                self._last_frame_t = t
                try:
                    persons = beds.exclude_lying_in_bed(tracker.update(frame))
                except Exception:
                    log.exception("Error del detector en %s; se omite el cuadro", self.camera.id)
                    continue
                for decision in criterion.update(persons, t):
                    self._emit(decision, t, tracker.name, criterion.name)
        except Exception:
            log.exception("La cámara %s se detuvo por un error", self.camera.id)
        finally:
            log.info("Cámara %s detenida", self.camera.id)

    def _emit(self, decision: Decision, now_t: float, detector: str, criterion: str) -> None:
        occurred_at = utcnow() - timedelta(seconds=max(0.0, now_t - decision.started_at))
        x1, y1, x2, y2 = decision.person.bbox
        event = DetectionEvent(
            type=decision.type,
            hospital_id=self._config.hospital_id,
            unit_id=self._config.unit_id,
            node_id=self._config.node_id,
            camera_id=self.camera.id,
            room_id=self.camera.room_id,
            bed_id=self.camera.bed_id,
            occurred_at=occurred_at,
            confidence=min(1.0, max(0.0, decision.confidence)),
            track_id=decision.person.track_id,
            bbox=BBox(x1=x1, y1=y1, x2=x2, y2=y2),
            detector=detector,
            criterion=criterion,
        )
        log.warning(
            "%s en %s (sala %s), confianza %.2f",
            event.type.value.upper(),
            self.camera.id,
            self.camera.room_id,
            event.confidence,
        )
        self._publisher.publish_event(event)
        self.events_published += 1

    def status(self) -> CameraStatus:
        source = self._source
        error = source.error if source else None
        last_frame_at = source.last_frame_at if source else None
        fps = self._fps.fps(self._last_frame_t) if self._last_frame_t is not None else 0.0

        stale = last_frame_at is None or (utcnow() - last_frame_at).total_seconds() > STALE_AFTER_S
        if not self.is_alive() or stale:
            state = CameraState.OFFLINE
            fps = 0.0
        elif fps < self._config.processing.degraded_fps:
            state = CameraState.DEGRADED
        else:
            state = CameraState.ONLINE
        return CameraStatus(
            camera_id=self.camera.id,
            room_id=self.camera.room_id,
            bed_id=self.camera.bed_id,
            state=state,
            fps=round(fps, 1),
            last_frame_at=last_frame_at,
            error=error[:200] if error else None,
        )
