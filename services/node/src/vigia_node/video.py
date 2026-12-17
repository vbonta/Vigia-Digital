"""Lectura de video desde cámaras (RTSP o USB) o archivos.

- Cámaras: un hilo lee sin pausa y guarda solo el cuadro más reciente. Así el análisis
  nunca se atrasa acumulando cuadros viejos, que es la causa típica de latencia en RTSP.
  Si la cámara se cae, reconecta con espera creciente.
- Archivos: se leen en orden y el tiempo se toma del propio video, para que las
  duraciones del criterio sean correctas aunque se procese más rápido que en vivo.
"""

import logging
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import datetime

import cv2
import numpy as np

from vigia_common import utcnow
from vigia_node.config import CameraConfig

log = logging.getLogger(__name__)

Frame = tuple[float, np.ndarray]
"""(instante en segundos, cuadro BGR)."""

_ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def open_capture(target: str | int) -> cv2.VideoCapture:
    """Abre una fuente de video.

    En Windows, las cámaras USB se abren con DirectShow: abre más rápido, ve las cámaras
    virtuales (DroidCam, OBS) y evita que OpenCV pruebe otros controladores, que llenan la
    consola de errores «obsensor» cuando la cámara no existe.
    """
    if isinstance(target, int) and sys.platform == "win32":
        return cv2.VideoCapture(target, cv2.CAP_DSHOW)
    return cv2.VideoCapture(target)


def rotate(frame: np.ndarray, degrees: int) -> np.ndarray:
    """Gira un cuadro en sentido horario (0, 90, 180 o 270 grados)."""
    return frame if degrees == 0 else cv2.rotate(frame, _ROTATIONS[degrees])


class FrameSampler:
    """Deja pasar como máximo `target_fps` cuadros por segundo."""

    def __init__(self, target_fps: float) -> None:
        self._interval = 1.0 / target_fps
        self._last: float | None = None

    def should_process(self, t: float) -> bool:
        if self._last is None or t - self._last >= self._interval * 0.999:
            self._last = t
            return True
        return False


class FpsMeter:
    """Cuadros por segundo efectivos en una ventana deslizante."""

    def __init__(self, window_s: float = 5.0) -> None:
        self._window = window_s
        self._ticks: deque[float] = deque()

    def tick(self, t: float) -> None:
        self._ticks.append(t)
        while self._ticks and t - self._ticks[0] > self._window:
            self._ticks.popleft()

    def fps(self, now: float) -> float:
        while self._ticks and now - self._ticks[0] > self._window:
            self._ticks.popleft()
        if len(self._ticks) < 2:
            return 0.0
        span = self._ticks[-1] - self._ticks[0]
        return (len(self._ticks) - 1) / span if span > 0 else 0.0


class VideoSource:
    def __init__(
        self,
        camera: CameraConfig,
        target_fps: float,
        open_capture: Callable[[str | int], cv2.VideoCapture] = open_capture,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._camera = camera
        self._target_fps = target_fps
        self._open = open_capture
        self._clock = clock
        self._sleep = sleep
        self.error: str | None = None
        self.last_frame_at: datetime | None = None

    def frames(self, stop: threading.Event) -> Iterator[Frame]:
        source = self._stream_frames(stop) if self._camera.is_stream else self._file_frames(stop)
        degrees = self._camera.rotate
        try:
            for t, frame in source:
                yield t, rotate(frame, degrees)
        finally:
            source.close()  # detiene el hilo lector de la cámara

    # --- Archivos -----------------------------------------------------------------

    def _file_frames(self, stop: threading.Event) -> Iterator[Frame]:
        sampler = FrameSampler(self._target_fps)
        start = self._clock()
        offset = 0.0
        while not stop.is_set():
            capture = self._open(self._camera.capture_target)
            if not capture.isOpened():
                self.error = f"No se pudo abrir {self._camera.safe_source}"
                log.error(self.error)
                return
            file_fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
            index = 0
            try:
                while not stop.is_set():
                    ok, frame = capture.read()
                    if not ok:
                        break
                    media_t = offset + index / file_fps
                    index += 1
                    if self._camera.realtime:
                        delay = start + media_t - self._clock()
                        if delay > 0:
                            self._sleep(delay)
                    if sampler.should_process(media_t):
                        self.error = None
                        self.last_frame_at = utcnow()
                        yield start + media_t, frame
            finally:
                capture.release()
            if not self._camera.loop:
                self.error = "Fin del archivo"
                return
            offset += index / file_fps

    # --- Cámaras ------------------------------------------------------------------

    def _stream_frames(self, stop: threading.Event) -> Iterator[Frame]:
        reader = _LatestFrameReader(self._camera, self._open, self._clock, self._sleep, stop)
        reader.start()
        sampler = FrameSampler(self._target_fps)
        last_seq = -1
        try:
            while not stop.is_set():
                got = reader.wait_newer(last_seq, timeout=1.0)
                self.error = reader.error
                if got is None:
                    continue
                last_seq, t, frame = got
                self.last_frame_at = reader.last_frame_at
                if sampler.should_process(t):
                    yield t, frame
        finally:
            reader.stop()


class _LatestFrameReader(threading.Thread):
    _MAX_BACKOFF_S = 30.0

    def __init__(
        self,
        camera: CameraConfig,
        open_capture: Callable[[str | int], cv2.VideoCapture],
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        stop: threading.Event,
    ) -> None:
        super().__init__(name=f"reader-{camera.id}", daemon=True)
        self._camera = camera
        self._open = open_capture
        self._clock = clock
        self._sleep = sleep
        self._outer_stop = stop
        self._own_stop = threading.Event()
        self._cond = threading.Condition()
        self._latest: tuple[int, float, np.ndarray] | None = None
        self._seq = 0
        self.error: str | None = None
        self.last_frame_at: datetime | None = None

    def stop(self) -> None:
        self._own_stop.set()

    def _should_stop(self) -> bool:
        return self._own_stop.is_set() or self._outer_stop.is_set()

    def wait_newer(self, last_seq: int, timeout: float) -> tuple[int, float, np.ndarray] | None:
        with self._cond:
            if self._latest is None or self._latest[0] <= last_seq:
                self._cond.wait(timeout)
            if self._latest is not None and self._latest[0] > last_seq:
                return self._latest
            return None

    def run(self) -> None:
        backoff = 1.0
        while not self._should_stop():
            capture = self._open(self._camera.capture_target)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not capture.isOpened():
                self.error = f"Sin conexión con {self._camera.safe_source}"
                log.warning("%s; reintento en %.0f s", self.error, backoff)
                capture.release()
                self._sleep(backoff)
                backoff = min(backoff * 2, self._MAX_BACKOFF_S)
                continue
            log.info("Cámara %s conectada", self._camera.id)
            backoff = 1.0
            try:
                while not self._should_stop():
                    ok, frame = capture.read()
                    if not ok:
                        self.error = f"Se perdió la señal de {self._camera.safe_source}"
                        log.warning(self.error)
                        break
                    self.error = None
                    self.last_frame_at = utcnow()
                    with self._cond:
                        self._seq += 1
                        self._latest = (self._seq, self._clock(), frame)
                        self._cond.notify_all()
            finally:
                capture.release()
