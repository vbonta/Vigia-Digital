"""Diagnóstico de un clip: muestra, cuadro a cuadro, qué ve el detector y qué decide el criterio.

Uso:
    python tools/diagnostico_clip.py ruta/al/clip.mp4
    python tools/diagnostico_clip.py ruta/al/clip.mp4 --ver          # ventana con los recuadros
    python tools/diagnostico_clip.py ruta/al/clip.mp4 --min-duracion 0.3

Sirve para entender por qué una caída se detecta o no: si el detector pierde a la persona,
si la proporción ancho/alto no supera el umbral, o si no alcanza el tiempo mínimo.
"""

import argparse
import sys

import cv2

from vigia_node.config import CriterionConfig, DetectorConfig
from vigia_node.criteria import build_criterion
from vigia_node.detection import UltralyticsPoseTracker
from vigia_node.video import FrameSampler

VERDE, ROJO = (0, 200, 0), (0, 0, 255)


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnóstico cuadro a cuadro de un clip")
    parser.add_argument("video", help="Ruta al archivo de video")
    parser.add_argument(
        "--criterio", default="geometric-v2", choices=["geometric-v1", "geometric-v2"]
    )
    parser.add_argument("--modelo", default="yolo26n.pt")
    parser.add_argument("--fps", type=float, default=10.0, help="Cuadros analizados por segundo")
    parser.add_argument("--confianza", type=float, default=0.15, help="Umbral del detector")
    parser.add_argument("--proporcion", type=float, default=1.0, help="Umbral ancho/alto")
    parser.add_argument("--min-duracion", type=float, default=0.5, help="Segundos horizontal")
    parser.add_argument(
        "--con-seguimiento",
        dest="seguimiento",
        action="store_true",
        help="Usa seguimiento ByteTrack (por defecto se detecta cuadro a cuadro)",
    )
    parser.add_argument("--ver", action="store_true", help="Muestra el video con los recuadros")
    args = parser.parse_args()

    tracker = UltralyticsPoseTracker(
        DetectorConfig(model=args.modelo, confidence=args.confianza, tracking=args.seguimiento)
    )
    criterion = build_criterion(
        CriterionConfig(
            name=args.criterio,
            min_aspect_ratio=args.proporcion,
            upright_aspect_ratio=min(0.6, args.proporcion * 0.6),
            exit_aspect_ratio=min(0.9, args.proporcion),
            min_duration_s=args.min_duracion,
        )
    )
    capture = cv2.VideoCapture(args.video)
    if not capture.isOpened():
        print(f"No se pudo abrir {args.video}")
        return 1
    file_fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    sampler = FrameSampler(args.fps)

    analyzed = without_person = horizontal = falls = 0
    max_ratio = 0.0
    index = 0
    print(f"Clip a {file_fps:.0f} cuadros/s; se analizan {args.fps:.0f} por segundo\n")
    print("  tiempo  personas (id, proporción ancho/alto, confianza)")
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        t = index / file_fps
        index += 1
        if not sampler.should_process(t):
            continue

        persons = tracker.update(frame)
        decisions = criterion.update(persons, t)
        analyzed += 1
        without_person += not persons
        horizontal += any(p.aspect_ratio >= args.proporcion for p in persons)
        falls += len(decisions)
        max_ratio = max([max_ratio, *(p.aspect_ratio for p in persons)])

        detail = ", ".join(
            f"id={p.track_id} prop={p.aspect_ratio:.2f} conf={p.score:.2f}" for p in persons
        )
        mark = "   <== CAÍDA" if decisions else ""
        print(f"{t:7.2f}s  {detail or 'sin personas'}{mark}")

        if args.ver:
            height, width = frame.shape[:2]
            for p in persons:
                x1, y1, x2, y2 = p.bbox
                color = ROJO if p.aspect_ratio >= args.proporcion else VERDE
                start = (int(x1 * width), int(y1 * height))
                end = (int(x2 * width), int(y2 * height))
                cv2.rectangle(frame, start, end, color, 2)
                label = f"{p.aspect_ratio:.2f}"
                cv2.putText(frame, label, (start[0], start[1] - 6), 0, 0.6, color, 2)
            cv2.imshow("Diagnostico (q para salir)", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

    capture.release()
    cv2.destroyAllWindows()
    print("\nResumen")
    print(f"  Cuadros analizados:          {analyzed}")
    print(f"  Cuadros sin personas:        {without_person}")
    print(f"  Cuadros con alguien horizontal (proporción >= {args.proporcion}): {horizontal}")
    print(f"  Proporción máxima vista:     {max_ratio:.2f}")
    print(f"  Caídas detectadas:           {falls}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
