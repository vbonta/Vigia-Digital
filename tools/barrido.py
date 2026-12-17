"""Busca los mejores parámetros del criterio geometric-v2, con validación cruzada.

Usa la caché de detecciones que crea `evaluar.py`, así que no vuelve a correr el modelo:
prueba cientos de combinaciones en segundos.

Con solo 70 clips es fácil elegir parámetros que funcionan bien con estos clips y mal
con otros (sobreajuste). Para medirlo, los clips se dividen en dos mitades equilibradas:
se eligen los parámetros con una mitad y se miden con la otra, y al revés. Si el
resultado en la mitad no vista se parece al de la mitad usada, los parámetros son
confiables.

Uso (los mismos valores de detector que en evaluar.py):
    python tools/barrido.py C:/ruta/goldset
"""

import argparse
import itertools
import sys
from pathlib import Path

from pydantic import ValidationError

from vigia_node.config import CriterionConfig
from vigia_node.evaluation import (
    THESIS_BASELINE,
    ClipResult,
    Summary,
    alert_times,
    cache_dir_for,
    label_from_name,
    load_frames,
    summarize,
    video_aspect,
)

GRID = {
    "confirm_after_transition_s": (0.1, 0.2, 0.3),
    "confirm_without_transition_s": (1.0, 1.5, 2.0),
    "max_gap_s": (0.5, 1.0, 1.5),
    "transition_window_s": (0.75, 1.0, 1.5),
    "upright_aspect_ratio": (0.55, 0.67, 0.8),
}
SHORT = {
    "confirm_after_transition_s": "conf_tr",
    "confirm_without_transition_s": "conf_sin",
    "max_gap_s": "corte",
    "transition_window_s": "ventana",
    "upright_aspect_ratio": "de_pie",
}


def score(summary: Summary, config: CriterionConfig) -> tuple[float, int, float]:
    """Mayor F1; a igual F1, menos falsas alarmas; luego, confirmación más rápida."""
    return (round(summary.f1, 4), -summary.false_alarms, -config.confirm_after_transition_s)


def evaluate(
    frames: dict[str, tuple[bool, list]], config: CriterionConfig, names: set[str]
) -> Summary:
    return summarize(
        ClipResult(name, is_fall, tuple(alert_times(clip_frames, config)), 0.0)
        for name, (is_fall, clip_frames) in frames.items()
        if name in names
    )


def describe(config: CriterionConfig) -> str:
    return "  ".join(f"{SHORT[k]}={getattr(config, k):<4g}" for k in GRID)


def main() -> int:
    parser = argparse.ArgumentParser(description="Barrido de parámetros de geometric-v2")
    parser.add_argument("carpeta", help="Carpeta con los clips (*-fall-*, *-adl-*)")
    parser.add_argument("--modelo", default="yolo26n.pt")
    parser.add_argument("--confianza", type=float, default=0.15)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--con-seguimiento", dest="seguimiento", action="store_true")
    parser.add_argument("--cache", default=".cache/evaluacion")
    parser.add_argument("--top", type=int, default=10, help="Cuántas combinaciones mostrar")
    args = parser.parse_args()

    cache_dir = cache_dir_for(
        Path(args.cache), args.modelo, args.confianza, args.imgsz, args.fps, args.seguimiento
    )
    clips = sorted(p for p in Path(args.carpeta).iterdir() if label_from_name(p) is not None)
    missing = [p.name for p in clips if not (cache_dir / f"{p.stem}.json").exists()]
    if not clips or missing:
        print(f"Falta la caché en {cache_dir}. Corre antes evaluar.py con los mismos valores.")
        return 1

    frames = {
        p.stem: (
            bool(label_from_name(p)),
            load_frames(cache_dir / f"{p.stem}.json", video_aspect(p)),
        )
        for p in clips
    }

    # Mitades equilibradas: se alternan los clips de caída y los de actividad cotidiana.
    falls = [name for name, (is_fall, _) in frames.items() if is_fall]
    adl = [name for name, (is_fall, _) in frames.items() if not is_fall]
    half_a = set(falls[::2] + adl[::2])
    half_b = set(frames) - half_a
    everything = set(frames)

    configs = []
    for values in itertools.product(*GRID.values()):
        try:
            params = dict(zip(GRID, values, strict=True))
            configs.append(CriterionConfig(name="geometric-v2", **params))
        except ValidationError:
            continue
    print(f"{len(configs)} combinaciones sobre {len(clips)} clips…", flush=True)

    results = []
    for config in configs:
        results.append(
            (config, evaluate(frames, config, half_a), evaluate(frames, config, half_b),
             evaluate(frames, config, everything))
        )

    ranked = sorted(results, key=lambda r: score(r[3], r[0]), reverse=True)
    baseline = Summary(**THESIS_BASELINE)
    print(f"\nTesis: {baseline.falls_detected}/{baseline.falls_total} caídas, "
          f"{baseline.false_alarms}/{baseline.adl_total} falsas alarmas, F1 {baseline.f1:.2f}")
    print(f"\nMejores {args.top} combinaciones con los 70 clips:")
    print(f"{'F1':>5}  {'caídas':>7}  {'falsas':>7}   parámetros")
    for config, _, _, total in ranked[: args.top]:
        print(f"{total.f1:5.2f}  {total.falls_detected:>3}/{total.falls_total:<3}  "
              f"{total.false_alarms:>3}/{total.adl_total:<3}   {describe(config)}")

    best_a = max(results, key=lambda r: score(r[1], r[0]))
    best_b = max(results, key=lambda r: score(r[2], r[0]))
    print("\nValidación cruzada (se eligen parámetros con una mitad y se miden en la otra):")
    print(f"  Elegidos con la mitad A: F1 {best_a[1].f1:.2f} en A  →  F1 {best_a[2].f1:.2f} "
          f"en B (no vista)")
    print(f"      {describe(best_a[0])}")
    print(f"  Elegidos con la mitad B: F1 {best_b[2].f1:.2f} en B  →  F1 {best_b[1].f1:.2f} "
          f"en A (no vista)")
    print(f"      {describe(best_b[0])}")
    print("  Si el F1 en la mitad no vista cae mucho, los mejores parámetros están sobreajustados:")
    print("  conviene elegir una combinación del top que use valores intermedios.")
    defaults = CriterionConfig(name="geometric-v2").model_dump()
    current = next((r for r in results if r[0].model_dump() == defaults), None)
    if current is not None:
        total = current[3]
        position = ranked.index(current) + 1
        print(f"\nValores por defecto actuales: F1 {total.f1:.2f} "
              f"({total.falls_detected}/{total.falls_total} caídas, "
              f"{total.false_alarms}/{total.adl_total} falsas alarmas), puesto {position} "
              f"de {len(ranked)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
