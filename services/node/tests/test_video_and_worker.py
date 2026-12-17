import threading

import cv2
import numpy as np
import pytest
from node_support import LYING, STANDING, person
from pydantic import ValidationError

from vigia_common import CameraState, DetectionEvent
from vigia_node import video as video_module
from vigia_node.config import CameraConfig
from vigia_node.criteria import GeometricFallCriterion
from vigia_node.publisher import EventPublisher, Spool
from vigia_node.video import FpsMeter, FrameSampler, VideoSource
from vigia_node.worker import CameraWorker


def write_video(path, frames: int, fps: float) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (64, 48))
    if not writer.isOpened():
        pytest.skip("Este OpenCV no puede escribir video MJPG")
    for i in range(frames):
        writer.write(np.full((48, 64, 3), i % 255, dtype=np.uint8))
    writer.release()


def test_sampler_limits_rate():
    sampler = FrameSampler(target_fps=10)
    times = [i * 0.05 for i in range(20)]  # 20 cuadros/s durante 1 s
    assert sum(sampler.should_process(t) for t in times) == 10


def test_fps_meter():
    meter = FpsMeter(window_s=5)
    for i in range(11):
        meter.tick(i * 0.1)
    assert meter.fps(1.0) == pytest.approx(10.0)
    assert meter.fps(100.0) == 0.0


def test_file_source_uses_media_time(tmp_path):
    path = tmp_path / "video.avi"
    write_video(path, frames=40, fps=20)
    camera = CameraConfig(id="cam", room_id="sala", source=str(path), realtime=False)
    source = VideoSource(camera, target_fps=10)
    times = [t for t, _ in source.frames(threading.Event())]
    assert len(times) == 20
    assert times[1] - times[0] == pytest.approx(0.1)
    assert source.error == "Fin del archivo"


class ScriptedTracker:
    """Detector falso: de pie los primeros cuadros y luego en el suelo."""

    name = "detector-de-prueba"

    def __init__(self, standing_frames: int) -> None:
        self._standing = standing_frames
        self._count = 0

    def update(self, frame):
        self._count += 1
        return [person(*(STANDING if self._count <= self._standing else LYING))]


class RecordingTransport:
    def __init__(self) -> None:
        self.sent = []

    def start(self, on_connected) -> None:
        on_connected()

    def stop(self) -> None:
        pass

    def is_connected(self) -> bool:
        return True

    def publish(self, topic, payload, qos=1) -> bool:
        self.sent.append((topic, payload))
        return True


def run_worker(tmp_path, node_config, criterion_config, **camera_options):
    path = tmp_path / "video.avi"
    write_video(path, frames=40, fps=10)  # 4 s de video
    camera = CameraConfig(
        id="cam-prueba", room_id="sala-prueba", source=str(path), realtime=False, **camera_options
    )
    transport = RecordingTransport()
    publisher = EventPublisher(transport, Spool(tmp_path / "spool"))
    publisher.start()
    worker = CameraWorker(
        camera=camera,
        config=node_config,
        tracker_factory=lambda: ScriptedTracker(standing_frames=15),
        criterion_factory=lambda: GeometricFallCriterion(criterion_config),
        publisher=publisher,
        stop=threading.Event(),
    )
    worker.start()
    worker.join(timeout=10)
    return worker, transport


def test_worker_detects_fall_end_to_end(tmp_path, node_config, criterion_config):
    worker, transport = run_worker(tmp_path, node_config, criterion_config)

    assert worker.events_published == 1
    _, payload = transport.sent[0]
    event = DetectionEvent.model_validate_json(payload)
    assert event.room_id == "sala-prueba"
    assert event.detector == "detector-de-prueba"
    assert event.bbox is not None and event.bbox.aspect_ratio > 1
    # Terminado el archivo, la cámara se informa fuera de línea.
    assert worker.status().state is CameraState.OFFLINE


def test_worker_ignores_person_lying_in_a_bed_zone(tmp_path, node_config, criterion_config):
    # La persona acostada del detector falso ocupa (0,1, 0,1)-(0,6, 0,25): dentro de la cama.
    bed = [(0.05, 0.05), (0.7, 0.05), (0.7, 0.3), (0.05, 0.3)]
    worker, _ = run_worker(tmp_path, node_config, criterion_config, bed_zones=[bed])
    assert worker.events_published == 0


def test_rotation_straightens_frames(tmp_path):
    path = tmp_path / "video.avi"
    write_video(path, frames=5, fps=10)  # 64 de ancho × 48 de alto
    camera = CameraConfig(id="cam", room_id="sala", source=str(path), realtime=False, rotate=90)
    stop = threading.Event()
    frames = VideoSource(camera, target_fps=10).frames(stop)
    _, frame = next(frames)
    frames.close()
    assert frame.shape[:2] == (64, 48)  # ahora más alto que ancho


@pytest.mark.parametrize("degrees", [45, -90, 360])
def test_rotation_only_in_right_angles(degrees):
    with pytest.raises(ValidationError):
        CameraConfig(id="cam", room_id="sala", source="clip.mp4", rotate=degrees)


def test_webcams_open_with_directshow_on_windows(monkeypatch):
    calls = []
    monkeypatch.setattr(video_module.cv2, "VideoCapture", lambda *args: calls.append(args))
    monkeypatch.setattr(video_module.sys, "platform", "win32")
    video_module.open_capture(0)
    video_module.open_capture("rtsp://camara")
    assert calls == [(0, video_module.cv2.CAP_DSHOW), ("rtsp://camara",)]
