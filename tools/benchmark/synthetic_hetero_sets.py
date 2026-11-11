"""Build the detection-floor sweeps and the realistic heterogeneous set (2026-11-06).

    python tools/benchmark/synthetic_hetero_sets.py --out <dir> [--only sweeps|realistic] [--images-per-level 3]

Sweeps: <out>/detection_floor/<factor>/<level>/  -- baseline (below) with ONE factor set to <level>.
Realistic: <out>/realistic/<Small|Irregular|Large> condensates/  -- every factor mixed, bio-like ranges.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import synthetic_hetero as sh  # noqa: E402

# Baseline: fairly uniform, moderate -- small condensates (r 2 px at 512, as in the small bio fields) that are
# clearly visible (CNR 8), in focus, well apart, on moderate texture. Each value jitters a little (semi-uniform).
BASE = dict(r_eq=2.0, cnr=8.0, defocus=0.0, gap=None, texture_rel=0.25, aspect=None)
JITTER = 0.10
DENSITY_PER_KPX = 2.0            # objects per 1000 px^2 of transfected nucleoplasm (real fields: ~2-2.5)
MIN_GAP = 6
SWEEPS = {
    "contrast": ("cnr", [0.5, 1, 1.5, 2, 3, 4, 6, 10]),
    "size": ("r_eq", [0.75, 1, 1.5, 2, 3, 4, 6, 8]),
    "defocus": ("defocus", [0, 0.5, 1, 1.5, 2, 3, 4, 6]),
    "spacing": ("gap", [-3, -2, -1, 0, 1, 2, 4, 8]),
    "texture": ("texture_rel", [0, 0.1, 0.2, 0.3, 0.45, 0.6, 0.8, 1.0]),
    "elongation": ("aspect", [1.0, 0.75, 0.5, 0.4, 0.3, 0.25, 0.2, 0.15]),
}
UNITS = {"cnr": "rendered peak / photon noise", "r_eq": "px (512 grid)", "defocus": "extra blur sigma, px",
         "gap": "edge-to-edge px between partners (<0 = overlap)", "texture_rel": "nucleoplasm sd / level",
         "aspect": "minor / major axis"}

REALISTIC = {   # per class: size (lognormal median, sdlog, clip), aspect range, lobes, in-focus CNR median
    "small": dict(folder="Small condensates", r=(2.0, 0.35, 0.75, 5.0), aspect=(0.45, 1.0), lobes=(0.0, 0.08), cnr=16.0),
    "irregular": dict(folder="Irregular condensates", r=(2.0, 0.40, 0.75, 6.0), aspect=(0.25, 0.8), lobes=(0.05, 0.2), cnr=11.0),
    "large": dict(folder="Large condensates", r=(4.0, 0.35, 1.5, 9.0), aspect=(0.6, 1.0), lobes=(0.0, 0.08), cnr=40.0),
}


def jit(rng, v):
    return v * rng.uniform(1 - JITTER, 1 + JITTER)


def sweep_field(param, value, rng):
    p = dict(BASE, **{param: value})
    f = sh.Field(rng, transfected_frac=0.7, texture_rel=p["texture_rel"], fine_rel=0.32 * p["texture_rel"])
    area = sum((f.cells == c).sum() for c, t in f.transfected.items() if t)
    n = int(DENSITY_PER_KPX * area / 1000)
    pair = p["gap"] is not None
    for _ in range(n // 2 if pair else n):
        r = jit(rng, p["r_eq"])
        spec = sh.default_spec(rng, r_eq=r, aspect=p["aspect"] if p["aspect"] is not None else None,
                               cnr=jit(rng, p["cnr"]), defocus=p["defocus"])
        if param == "aspect":
            spec["r_eq"] = 2.5 * rng.uniform(1 - JITTER, 1 + JITTER)
        if not pair:
            f.add(spec, min_gap=MIN_GAP)
            continue
        i = f.add(spec, min_gap=MIN_GAP + 12)
        if i is None:
            continue
        spec2 = sh.default_spec(rng, r_eq=jit(rng, p["r_eq"]), cnr=jit(rng, p["cnr"]))
        d = spec["r_eq"] + spec2["r_eq"] + value
        th = rng.uniform(0, 2 * math.pi)
        o = f.objects[i]
        spec["partner"], spec["gap"] = i + 1, value          # 0-based i -> label i+1 of the partner below
        j = f.add(spec2, center=(o["cy"] + d * math.sin(th), o["cx"] + d * math.cos(th)))
        if j is None:
            spec.pop("partner"), spec.pop("gap")
            continue
        spec["partner"], spec2["partner"], spec2["gap"] = j + 1, i + 1, value
    return f


def realistic_field(cls, rng):
    c = REALISTIC[cls]
    f = sh.Field(rng, transfected_frac=rng.uniform(0.3, 0.6), texture_rel=rng.uniform(0.15, 0.4),
                 fine_rel=rng.uniform(0.06, 0.15))
    area = sum((f.cells == k).sum() for k, t in f.transfected.items() if t)
    n = int(rng.uniform(1.5, 3.0) * area / 1000)
    med, sdl, lo, hi = c["r"]
    for _ in range(n):
        cnr = rng.lognormal(math.log(c["cnr"]), 0.6) if rng.random() < 0.75 else rng.uniform(0.5, 4.0)
        spec = sh.default_spec(rng, r_eq=float(np.clip(rng.lognormal(math.log(med), sdl), lo, hi)),
                               aspect=rng.uniform(*c["aspect"]), lobes=rng.uniform(*c["lobes"]),
                               core_falloff=rng.uniform(0, 0.6), gradient=rng.uniform(-0.35, 0.35),
                               internal_texture=rng.uniform(0.05, 0.35),
                               defocus=rng.uniform(0.5, 3.0) if rng.random() < 0.4 else 0.0, cnr=cnr)
        if rng.random() < 0.2:                                 # touching / overlapping partner
            i = f.add(spec, min_gap=12)
            if i is None:
                continue
            spec2 = sh.default_spec(rng, r_eq=float(np.clip(rng.lognormal(math.log(med), sdl), lo, hi)),
                                    aspect=rng.uniform(*c["aspect"]), lobes=rng.uniform(*c["lobes"]),
                                    core_falloff=rng.uniform(0, 0.6), gradient=rng.uniform(-0.35, 0.35),
                                    internal_texture=rng.uniform(0.05, 0.35),
                                    defocus=spec["defocus"], cnr=cnr * rng.uniform(0.4, 1.6))
            gap = rng.uniform(-2.0, 1.5)
            th = rng.uniform(0, 2 * math.pi)
            o = f.objects[i]
            d = spec["r_eq"] + spec2["r_eq"] + gap
            j = f.add(spec2, center=(o["cy"] + d * math.sin(th), o["cx"] + d * math.cos(th)))
            if j is not None:
                spec["partner"], spec["gap"], spec2["partner"], spec2["gap"] = j + 1, gap, i + 1, gap
        else:
            f.add(spec, min_gap=2)
    return f


def tag(v):
    return f"{v:g}".replace("-", "m").replace(".", "p")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--only", choices=["sweeps", "realistic"])
    ap.add_argument("--images-per-level", type=int, default=3)
    ap.add_argument("--realistic-images", type=int, default=10)
    ap.add_argument("--seed", default="hetero-2026-11-06")
    a = ap.parse_args(argv)
    if a.only != "realistic":
        for factor, (param, levels) in SWEEPS.items():
            for v in levels:
                base = a.out / "detection_floor" / factor / tag(v)
                tabs = []
                for i in range(1, a.images_per_level + 1):
                    rng = np.random.default_rng(sh.seed_of(a.seed, factor, v, i))
                    t = sh.save_field(sweep_field(param, v, rng), base, f"Syn Img {i}")
                    tabs.append(t)
                t = pd.concat(tabs)
                t["factor"], t["param"], t["level"] = factor, param, v
                t.to_csv(base / "objects.csv", index=False)
                print(factor, v, len(t), "objects", flush=True)
        (a.out / "detection_floor" / "sweeps.json").write_text(json.dumps(
            dict(baseline=BASE, jitter=JITTER, density_per_kpx=DENSITY_PER_KPX, min_gap=MIN_GAP,
                 sweeps={k: dict(param=p, levels=l, unit=UNITS[p]) for k, (p, l) in SWEEPS.items()}), indent=2))
    if a.only != "sweeps":
        for cls, c in REALISTIC.items():
            base = a.out / "realistic" / c["folder"]
            tabs = [sh.save_field(realistic_field(cls, np.random.default_rng(sh.seed_of(a.seed, cls, i))), base,
                                  f"Syn Img {i}") for i in range(1, a.realistic_images + 1)]
            pd.concat(tabs).to_csv(base / "objects.csv", index=False)
            print(cls, sum(len(t) for t in tabs), "objects", flush=True)
        (a.out / "realistic" / "realistic.json").write_text(json.dumps(REALISTIC, indent=2))


if __name__ == "__main__":
    main()
