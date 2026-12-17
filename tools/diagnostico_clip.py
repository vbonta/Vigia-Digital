"""Diagnóstico: muestra qué ve el detector y qué decide el criterio, cuadro a cuadro.

Funciona con un archivo de video, una webcam o una cámara IP. Con --config usa la misma
configuración que el nodo (detector, criterio y zonas de cama de una cámara), así que
lo que se ve aquí es lo que decidiría el nodo.

Uso:
    python tools/diagnostico_clip.py ruta/al/clip.mp4
    python tools/diagnostico_clip.py ruta/al/clip.mp4 --ver
    python tools/diagnostico_clip.py webcam:0 --ver
    python tools/diagnostico_clip.py --config services/node/config.yaml --camara webcam --ver

En la ventana: verde = de pie o sentado, rojo = horizontal, gris = acostado en una cama
(ignorado), azul = zonas de cama. q para salir.
"""

import argparse
import sys
import time

import cv2

from vigia_node.config import (
    CameraConfig,
    CriterionConfig,
    DetectorConfig,
    expand_env,
    load_config,
)
from vigia_node.criteria import build_criterion
from vigia_node.criteria.geometric_v2 import GeometricFallCriterionV2
from vigia_node.detection import UltralyticsPoseTracker
from vigia_node.video import FrameSampler, open_capture, rotate
from vigia_node.zones import BedZones

GREEN, RED, GRAY, BLUE, WHITE = (0, 200, 0), (0, 0, 255), (150, 150, 150), (255, 140, 0), (255,) * 3
ALERT_BANNER_S = 3.0


def build(args: argparse.Namespace) -> tuple[CameraConfig, DetectorConfig, CriterionConfig]:
    """Combina, en este orden de prioridad: opciones de la línea de comandos, config.yaml
    y valores por defecto."""
    if args.config:
        node = load_config(args.config)
        cameras = {c.id: c for c in node.cameras}
        if args.camara not in cameras:
            raise SystemExit(f"--camara debe ser una de: {', '.join(cameras)}")
        camera, detector, criterion = cameras[args.camara], node.detector, node.criterion
    else:
        if not args.fuente:
            raise SystemExit("Indica una fuente (archivo, webcam:0 o URL) o --config y --camara")
        camera = CameraConfig(id="diagnostico", room_id="diagnostico", source="webcam:0")
        detector, criterion = DetectorConfig(), CriterionConfig()
    if args.fuente:
        camera = camera.model_copy(update={"source": expand_env(args.fuente)})
    if args.rotar is not None:
        camera = camera.model_copy(update={"rotate": args.rotar})
    camera = CameraConfig.model_validate(camera.model_dump())

    detector_overrides = {
        "model": args.modelo,
        "confidence": args.confianza,
        "tracking": True if args.seguimiento else None,
    }
    detector = detector.model_copy(
        update={k: v for k, v in detector_overrides.items() if v is not None}
    )

    overrides: dict[str, object] = {}
    if args.criterio:
        overrides["name"] = args.criterio
    if args.proporcion is not None:
        overrides["min_aspect_ratio"] = args.proporcion
        overrides["exit_aspect_ratio"] = min(criterion.exit_aspect_ratio, args.proporcion)
        overrides["upright_aspect_ratio"] = min(criterion.upright_aspect_ratio, args.proporcion / 2)
    if args.min_duracion is not None:
        overrides["min_duration_s"] = args.min_duracion
    criterion = CriterionConfig.model_validate({**criterion.model_dump(), **overrides})
    return camera, DetectorConfig.model_validate(detector.model_dump()), criterion


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnóstico cuadro a cuadro del detector")
    parser.add_argument("fuente", nargs="?", help="Archivo de video, webcam:0 o URL RTSP")
    parser.add_argument("--config", help="config.yaml del nodo, para usar su configuración")
    parser.add_argument("--camara", help="Con --config: id de la cámara")
    parser.add_argument("--criterio", choices=["geometric-v1", "geometric-v2"])
    parser.add_argument("--modelo")
    parser.add_argument("--confianza", type=float, help="Umbral del detector")
    parser.add_argument("--fps", type=float, default=10.0, help="Cuadros analizados por segundo")
    parser.add_argument("--proporcion", type=float, help="Umbral ancho/alto (en píxeles)")
    parser.add_argument("--min-duracion", type=float, help="(v1) segundos horizontal")
    parser.add_argument(
        "--con-seguimiento",
        dest="seguimiento",
        action="store_true",
        help="Usa seguimiento ByteTrack (por defecto se detecta cuadro a cuadro)",
    )
    parser.add_argument("--rotar", type=int, choices=[0, 90, 180, 270],
                        help="Grados en sentido horario (por defecto, los de config.yaml)")
    parser.add_argument("--ver", action="store_true", help="Muestra el video con los recuadros")
    args = parser.parse_args()

    camera, detector_config, criterion_config = build(args)
    tracker = UltralyticsPoseTracker(detector_config)
    criterion = build_criterion(criterion_config)
    beds = BedZones(
        camera.bed_zones, criterion_config.min_aspect_ratio, criterion_config.bed_overlap
    )

    capture = open_capture(camera.capture_target)
    if not capture.isOpened():
        print(f"No se pudo abrir {camera.safe_source}")
        return 1
    live = camera.is_stream
    file_fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    sampler = FrameSampler(args.fps)
    min_ratio = criterion_config.min_aspect_ratio

    print(f"Fuente {camera.safe_source} ({'en vivo' if live else f'{file_fps:.0f} cuadros/s'}); "
          f"detector {tracker.name}, criterio {criterion_config.name}, "
          f"{len(camera.bed_zones)} zona(s) de cama")
    print("En vivo solo se muestran los episodios y las alertas. Ctrl+C o q para salir.\n"
          if live else "  tiempo  personas (proporción ancho/alto en píxeles, confianza)")

    analyzed = without_person = horizontal = in_bed = falls = 0
    max_ratio = 0.0
    last_alert_t: float | None = None
    was_in_episode = False
    start = time.monotonic()
    index = 0
    try:
        while True:
            ok, frame = capture.read()
            if ok:
                frame = rotate(frame, camera.rotate)
            if not ok:
                if live:
                    print("Se perdió la señal de la cámara")
                break
            t = time.monotonic() - start if live else index / file_fps
            index += 1
            if not sampler.should_process(t):
                continue

            detected = tracker.update(frame)
            persons = beds.exclude_lying_in_bed(detected)
            ignored = {id(p) for p in detected} - {id(p) for p in persons}  # en cama
            decisions = criterion.update(persons, t)
            analyzed += 1
            without_person += not detected
            horizontal += any(p.aspect_ratio >= min_ratio for p in persons)
            in_bed += len(detected) - len(persons)
            max_ratio = max([max_ratio, *(p.aspect_ratio for p in detected)])
            if decisions:
                falls += len(decisions)
                last_alert_t = t

            episode = criterion.episode if isinstance(criterion, GeometricFallCriterionV2) else None
            if live:
                if episode and not was_in_episode:
                    kind = "con" if episode.after_transition else "sin"
                    print(f"{t:7.1f}s  alguien horizontal ({kind} transición); "
                          f"confirmando {episode.required_s:g} s…")
                if decisions:
                    print(f"{t:7.1f}s  <== CAÍDA")
            else:
                detail = ", ".join(
                    f"prop={p.aspect_ratio:.2f} conf={p.score:.2f}"
                    + (" (en cama)" if id(p) in ignored else "")
                    for p in detected
                )
                mark = "   <== CAÍDA" if decisions else ""
                print(f"{t:7.2f}s  {detail or 'sin personas'}{mark}")
            was_in_episode = episode is not None

            if args.ver:
                show(frame, detected, ignored, camera, min_ratio, t, last_alert_t, episode)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        capture.release()
        cv2.destroyAllWindows()

    print("\nResumen")
    print(f"  Cuadros analizados:          {analyzed}")
    print(f"  Cuadros sin personas:        {without_person}")
    print(f"  Cuadros con alguien horizontal fuera de cama (>= {min_ratio:g}): {horizontal}")
    print(f"  Detecciones acostadas en cama (ignoradas): {in_bed}")
    print(f"  Proporción máxima vista:     {max_ratio:.2f}")
    print(f"  Caídas detectadas:           {falls}")
    return 0


def show(frame, detected, ignored, camera, min_ratio, t, last_alert_t, episode) -> None:
    height, width = frame.shape[:2]
    for zone in camera.bed_zones:
        points = [(int(x * width), int(y * height)) for x, y in zone]
        for a, b in zip(points, points[1:] + points[:1], strict=True):
            cv2.line(frame, a, b, BLUE, 2, cv2.LINE_AA)
    for p in detected:
        x1, y1, x2, y2 = p.bbox
        lying = p.aspect_ratio >= min_ratio
        color = GRAY if id(p) in ignored else RED if lying else GREEN
        start, end = (int(x1 * width), int(y1 * height)), (int(x2 * width), int(y2 * height))
        cv2.rectangle(frame, start, end, color, 2)
        cv2.putText(frame, f"{p.aspect_ratio:.2f}", (start[0], max(14, start[1] - 6)), 0, 0.6,
                    color, 2)
    if last_alert_t is not None and t - last_alert_t < ALERT_BANNER_S:
        cv2.rectangle(frame, (0, 0), (width, 40), RED, -1)
        cv2.putText(frame, "CAIDA DETECTADA", (10, 28), 0, 0.9, WHITE, 2, cv2.LINE_AA)
    elif episode is not None:
        progress = f"confirmando {t - episode.started_at:.1f} / {episode.required_s:g} s"
        cv2.putText(frame, progress, (10, 28), 0, 0.7, RED, 2, cv2.LINE_AA)
    cv2.imshow("Diagnostico (q para salir)", frame)


if __name__ == "__main__":
    sys.exit(main())
