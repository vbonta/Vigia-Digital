"""Evalúa los criterios de caída sobre una carpeta de clips etiquetados por nombre.

Los clips `*-fall-*` son caídas y los `*-adl-*` son actividades cotidianas (negativos).
Mide lo mismo que la tesis: caídas detectadas, clips sin caída con falsa alarma,
sensibilidad, precisión y F1.

Uso:
    python tools/evaluar.py C:/ruta/goldset
    python tools/evaluar.py C:/ruta/goldset --criterio geometric-v2 --param max_gap_s=0.8
    python tools/evaluar.py C:/ruta/goldset --detalle --csv resultados/evaluacion.csv

La primera vez corre el detector sobre cada clip (unos minutos en CPU) y guarda lo
detectado en `.cache/evaluacion`. Las siguientes ejecuciones con el mismo modelo,
confianza, tamaño de imagen y cuadros por segundo usan la caché y tardan segundos.
"""

import argparse
import csv
import sys
import time
from pathlib import Path

from pydantic import ValidationError

from vigia_node.config import CriterionConfig, DetectorConfig
from vigia_node.evaluation import (
    MISSED_CAUSES,
    THESIS_BASELINE,
    ClipResult,
    Summary,
    alert_times,
    cache_dir_for,
    detect_clip,
    explain_v2,
    label_from_name,
    load_frames,
    save_frames,
    summarize,
    video_aspect,
)

CRITERIA = ("geometric-v1", "geometric-v2")
VIDEO_SUFFIXES = {".mp4", ".avi", ".mkv", ".mov"}


def parse_params(pairs: list[str]) -> dict[str, float | bool]:
    params: dict[str, float | bool] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"Parámetro inválido {pair!r}: usa clave=valor")
        if value.lower() in ("true", "false"):
            params[key] = value.lower() == "true"
        else:
            try:
                params[key] = float(value)
            except ValueError as exc:
                raise SystemExit(f"Valor no numérico en {pair!r}") from exc
    return params


def load_or_detect(clips: list[Path], args: argparse.Namespace) -> dict[Path, list]:
    from vigia_node.detection import UltralyticsPoseTracker  # solo si hace falta detectar

    cache_dir = cache_dir_for(
        Path(args.cache), args.modelo, args.confianza, args.imgsz, args.fps, args.seguimiento
    )
    detector = DetectorConfig(
        model=args.modelo,
        confidence=args.confianza,
        image_size=args.imgsz,
        tracking=args.seguimiento,
    )
    detected = {}
    for i, clip in enumerate(clips, 1):
        cache_file = cache_dir / f"{clip.stem}.json"
        aspect = video_aspect(clip)
        if aspect is None:
            print(f"  [{i}/{len(clips)}] no se pudo leer {clip.name}; se omite")
            continue
        if cache_file.exists():
            detected[clip] = load_frames(cache_file, aspect)
            continue
        print(f"  [{i}/{len(clips)}] detectando {clip.name}…", flush=True)
        started = time.perf_counter()
        frames = detect_clip(clip, UltralyticsPoseTracker(detector), args.fps)
        save_frames(cache_file, frames, aspect)
        detected[clip] = frames
        print(f"           {len(frames)} cuadros en {time.perf_counter() - started:.1f} s")
    return detected


def row(label: str, s: Summary) -> str:
    return (
        f"{label:<16}{s.falls_detected:>3}/{s.falls_total:<6}{s.false_alarms:>5}/{s.adl_total:<11}"
        f"{s.sensitivity:>8.2f}{s.precision:>11.2f}{s.f1:>8.2f}"
    )


def print_explained(
    title: str, names: list[str], frames_by_name: dict[str, list], config: CriterionConfig
) -> None:
    print(f"  {title} ({len(names)}){':' if names else ': ninguna'}")
    causes: dict[str, int] = {}
    for clip in names:
        explanation = explain_v2(frames_by_name[clip], config)
        causes[explanation.cause] = causes.get(explanation.cause, 0) + 1
        print(f"    {clip:<18} {explanation.text}")
    for cause, count in causes.items():
        if cause in MISSED_CAUSES:
            print(f"    → {count} porque {MISSED_CAUSES[cause]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Evalúa los criterios sobre clips etiquetados")
    parser.add_argument("carpeta", help="Carpeta con los clips (*-fall-*, *-adl-*)")
    parser.add_argument("--criterio", nargs="+", choices=CRITERIA, default=list(CRITERIA))
    parser.add_argument(
        "--param",
        action="append",
        default=[],
        help="Ajusta un parámetro del criterio, p. ej. --param max_gap_s=0.8 (repetible)",
    )
    parser.add_argument("--modelo", default="yolo26n.pt")
    parser.add_argument("--confianza", type=float, default=0.15, help="Umbral del detector")
    parser.add_argument("--imgsz", type=int, default=640, help="Tamaño de imagen del detector")
    parser.add_argument("--fps", type=float, default=10.0, help="Cuadros analizados por segundo")
    parser.add_argument(
        "--con-seguimiento",
        dest="seguimiento",
        action="store_true",
        help="Usa seguimiento ByteTrack (por defecto se detecta cuadro a cuadro)",
    )
    parser.add_argument("--cache", default=".cache/evaluacion")
    parser.add_argument("--csv", help="Guarda el resultado por clip en este CSV")
    parser.add_argument("--detalle", action="store_true", help="Lista caídas perdidas y alarmas")
    args = parser.parse_args()

    folder = Path(args.carpeta)
    clips = sorted(
        p
        for p in folder.iterdir()
        if p.suffix.lower() in VIDEO_SUFFIXES and label_from_name(p) is not None
    )
    if not clips:
        print(f"No hay clips *-fall-* ni *-adl-* en {folder}")
        return 1
    n_falls = sum(label_from_name(p) for p in clips)
    print(f"{len(clips)} clips: {n_falls} caídas y {len(clips) - n_falls} sin caída")

    params = parse_params(args.param)
    configs = {}
    for name in args.criterio:
        try:
            configs[name] = CriterionConfig(name=name, **params)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                where = ".".join(map(str, error["loc"])) or "combinación de parámetros"
                print(f"Parámetro inválido ({where}): {error['msg']}")
            return 2

    detected = load_or_detect(clips, args)

    results: dict[str, list[ClipResult]] = {}
    for name, config in configs.items():
        results[name] = [
            ClipResult(
                name=clip.stem,
                is_fall=bool(label_from_name(clip)),
                alerts=tuple(alert_times(frames, config)),
                duration_s=frames[-1][0] if frames else 0.0,
            )
            for clip, frames in detected.items()
        ]

    print(
        f"\nDetector {args.modelo}, confianza {args.confianza}, imagen {args.imgsz}, "
        f"{args.fps:g} cuadros/s, {'con' if args.seguimiento else 'sin'} seguimiento"
        + (f"; parámetros {params}" if params else "")
    )
    print(f"\n{'Criterio':<16}{'Caídas':<10}{'Falsas alarmas':<17}{'Sensib.':>7}"
          f"{'Precisión':>11}{'F1':>8}")
    print(row("Tesis (v1)", Summary(**THESIS_BASELINE)))
    for name, clip_results in results.items():
        print(row(name, summarize(clip_results)))

    if args.detalle:
        frames_by_name = {clip.stem: frames for clip, frames in detected.items()}
        for name, clip_results in results.items():
            missed = [r.name for r in clip_results if r.is_fall and not r.alerted]
            false = [r.name for r in clip_results if not r.is_fall and r.alerted]
            print(f"\n{name}")
            if name != "geometric-v2":
                print(f"  Caídas no detectadas ({len(missed)}): {', '.join(missed) or 'ninguna'}")
                print(f"  Falsas alarmas ({len(false)}): {', '.join(false) or 'ninguna'}")
                continue
            print_explained("Caídas no detectadas", missed, frames_by_name, configs[name])
            print_explained("Falsas alarmas", false, frames_by_name, configs[name])

    if args.csv:
        out = Path(args.csv)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["criterio", "clip", "es_caida", "alerto", "primera_alerta_s",
                             "duracion_s"])
            for name, clip_results in results.items():
                for r in clip_results:
                    first = f"{r.first_alert_s:.2f}" if r.alerted else ""
                    writer.writerow([name, r.name, r.is_fall, r.alerted, first,
                                     f"{r.duration_s:.2f}"])
        print(f"\nResultado por clip guardado en {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
