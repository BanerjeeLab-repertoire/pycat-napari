"""Synthetic in-cellulo images with per-object ground truth.

    python tools/benchmark/synthetic.py --cell-masks-from <old 'Synthetic in cellulo' folder> --out <dir>

Recipe: the original one ('Synthetic in cellulo/README.txt'), with each
ambiguous point pinned to what the old images show:

  objects     circles (small r 3-8 px, large r 10-20 px) or irregular blobs
              (3 px up to ellipsoids with major semi-axis > 20 px); flat
              intensity drawn uniformly from 40-400 per object
  background  Perlin noise rescaled to 4-400 inside the cell mask, 0 outside
  image       gaussian_filter(background + objects, sigma=4) + uniform integer
              noise 1-40 on every pixel ("salt and pepper"; the old images
              show exactly U{1..40}, white, mean 20.5 / sd 11.55)
  DAPI        the same without objects, from an independent background
  cell masks  the old set's "reverse engineered" masks, recovered as the
              filled support of its background images (BG > 0)

Additions the old set lacked, because the benchmark needs them:
  * every object is its own label in ground truth/ (instance GT)
  * objects never touch: each keeps a >= GAP_PX gap to the next, so no two
    GT instances share a boundary
  * about CONDENSATE_FREE_FRACTION of cells get no objects (figure F8)
  * objects.csv lists every object's generating parameters

Deterministic: one seed per (class, image) derived from --seed.
Nothing is written outside --out; the old folder is only read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage as ndi
from skimage.measure import label, regionprops

sys.path.insert(0, str(Path(__file__).resolve().parent))
from loaders import long_path  # noqa: E402

SHAPE = (1024, 1024)
BLUR_SIGMA = 4.0
NOISE = (1, 40)                # inclusive
BG_RANGE = (4.0, 400.0)
OBJ_INTENSITY = (40.0, 400.0)
PERLIN_PERIODS = (256, 128, 64, 32)   # px; old backgrounds: autocorrelation half-length ~41 px
PERLIN_PERSISTENCE = 0.5
GAP_PX = 2
EDGE_MARGIN_PX = 2             # objects lie fully inside the cell, this far from its edge
CONDENSATE_FREE_FRACTION = 0.25
MIN_CELL_AREA_PX = 2000
# px^2 of cell per object: chosen so per-image counts land in the old set's range (30-280)
DENSITY_PX2_PER_OBJECT = {"small": 1400, "large": 2200, "irregular": 1200}
RADIUS = {"small": (3.0, 8.0), "large": (10.0, 20.0)}
IRREGULAR_SEMI_MAJOR = (3.0, 26.0)  # log-uniform: mostly small, a few > 20 px, as in the old set
IRREGULAR_ASPECT = (0.35, 1.0)
IRREGULAR_HARMONICS = (2, 3, 4, 5)
IRREGULAR_AMPLITUDE = 0.12
MAX_TRIES_PER_OBJECT = 60
CLASS_FOLDERS = {"small": "small puncta (3-8px rad)", "large": "large puncta (10-20px rad)",
                 "irregular": "irregular puncta"}
OLD_CLASS_FOLDERS = {"small": "small puncta (3-8px rad)", "large": "large puncta (10-20px rad)",
                     "irregular": "irrelgular puncta"}   # sic, the old folder's spelling


# ------------------------------------------------------------------ noise
def _perlin_octave(shape, period, rng):
    gy, gx = shape[0] // period + 2, shape[1] // period + 2
    ang = rng.uniform(0, 2 * np.pi, (gy, gx))
    gvec = np.stack([np.cos(ang), np.sin(ang)], -1)
    y = np.arange(shape[0]) / period
    x = np.arange(shape[1]) / period
    yi, xi = np.floor(y).astype(int), np.floor(x).astype(int)
    yf, xf = (y - yi)[:, None], (x - xi)[None, :]
    Y, X = yi[:, None], xi[None, :]

    def dot(dy, dx):
        g = gvec[Y + dy, X + dx]
        return g[..., 0] * (yf - dy) + g[..., 1] * (xf - dx)

    fade = lambda t: t * t * t * (t * (t * 6 - 15) + 10)  # noqa: E731
    u, v = fade(xf), fade(yf)
    top = dot(0, 0) * (1 - u) + dot(0, 1) * u
    bot = dot(1, 0) * (1 - u) + dot(1, 1) * u
    return top * (1 - v) + bot * v


def perlin(shape, rng):
    out = np.zeros(shape)
    amp = 1.0
    for p in PERLIN_PERIODS:
        out += amp * _perlin_octave(shape, p, rng)
        amp *= PERLIN_PERSISTENCE
    return out


def background(cells, rng):
    n = perlin(SHAPE, rng)
    inside = cells > 0
    lo, hi = n[inside].min(), n[inside].max()
    bg = BG_RANGE[0] + (n - lo) / (hi - lo) * (BG_RANGE[1] - BG_RANGE[0])
    bg[~inside] = 0.0
    return bg


def render(bg, objects_img, rng):
    blurred = ndi.gaussian_filter(bg + objects_img, BLUR_SIGMA)
    noise = rng.integers(NOISE[0], NOISE[1] + 1, SHAPE)
    return np.clip(np.rint(blurred) + noise, 0, 65535).astype(np.uint16)


# ------------------------------------------------------------------ shapes
def disk_mask(r):
    R = int(np.ceil(r))
    yy, xx = np.mgrid[-R:R + 1, -R:R + 1]
    return (yy ** 2 + xx ** 2) <= r ** 2


def blob_mask(rng):
    a = float(np.exp(rng.uniform(*np.log(IRREGULAR_SEMI_MAJOR))))
    b = max(a * rng.uniform(*IRREGULAR_ASPECT), 3.0)
    theta = rng.uniform(0, np.pi)
    amps = rng.uniform(0, IRREGULAR_AMPLITUDE, len(IRREGULAR_HARMONICS))
    phases = rng.uniform(0, 2 * np.pi, len(IRREGULAR_HARMONICS))
    R = int(np.ceil(a * (1 + amps.sum()))) + 1
    yy, xx = np.mgrid[-R:R + 1, -R:R + 1].astype(float)
    c, s = np.cos(theta), np.sin(theta)
    u, v = (xx * c + yy * s) / a, (-xx * s + yy * c) / b
    rho, phi = np.hypot(u, v), np.arctan2(v, u)
    edge = 1 + sum(A * np.cos(k * phi + P) for A, k, P in zip(amps, IRREGULAR_HARMONICS, phases, strict=True))
    m = ndi.binary_fill_holes(rho <= edge)
    lab = label(m, connectivity=1)
    if lab.max() > 1:
        m = lab == (np.argmax(np.bincount(lab.ravel())[1:]) + 1)
    params = dict(semi_major_px=a, semi_minor_px=b, angle_rad=theta,
                  harmonic_amplitudes=";".join(f"{x:.4f}" for x in amps))
    return m, params


def draw_shape(cls, rng):
    if cls == "irregular":
        m, p = blob_mask(rng)
        return m, dict(shape="blob", radius_px=np.nan, **p)
    r = rng.uniform(*RADIUS[cls])
    return disk_mask(r), dict(shape="circle", radius_px=r, semi_major_px=np.nan, semi_minor_px=np.nan,
                              angle_rad=np.nan, harmonic_amplitudes="")


# ------------------------------------------------------------------ cell masks
def load_cell_masks(old_root: Path):
    """Old background images -> labelled cell masks, in a fixed order."""
    out = []
    for cls in ("small", "large", "irregular"):
        d = old_root / OLD_CLASS_FOLDERS[cls] / "background images"
        names = sorted((f for f in os.listdir(d) if re.fullmatch(r"BG \d+\.tif", f)),
                       key=lambda f: int(re.search(r"\d+", f).group()))
        for f in names:
            bg = tifffile.imread(long_path(d / f))
            filled = ndi.binary_fill_holes(bg > 0)
            lab = label(filled, connectivity=1)
            keep = np.isin(lab, [r.label for r in regionprops(lab) if r.area >= MIN_CELL_AREA_PX])
            out.append((f"{OLD_CLASS_FOLDERS[cls]}/background images/{f}",
                        label(keep, connectivity=1).astype(np.uint16)))
    return out


# ------------------------------------------------------------------ one image
def generate_image(cls, cells, rng):
    occupied = np.zeros(SHAPE, bool)          # objects dilated by GAP_PX
    gt = np.zeros(SHAPE, np.uint32)
    obj_img = np.zeros(SHAPE)
    rows = []
    cell_ids = [r.label for r in regionprops(cells)]
    free = set(int(c) for c in rng.choice(cell_ids, max(1, int(round(CONDENSATE_FREE_FRACTION * len(cell_ids)))),
                                          replace=False))
    nxt = 1
    for cid in cell_ids:
        cell = cells == cid
        if cid in free:
            continue
        allowed = ndi.binary_erosion(cell, iterations=EDGE_MARGIN_PX)
        n_target = max(1, int(round(cell.sum() / DENSITY_PX2_PER_OBJECT[cls])))
        ys, xs = np.nonzero(allowed)
        for _ in range(n_target):
            for _try in range(MAX_TRIES_PER_OBJECT):
                m, p = draw_shape(cls, rng)
                h, w = m.shape
                k = rng.integers(len(ys))
                y0, x0 = ys[k] - h // 2, xs[k] - w // 2
                if y0 < 0 or x0 < 0 or y0 + h > SHAPE[0] or x0 + w > SHAPE[1]:
                    continue
                sl = (slice(y0, y0 + h), slice(x0, x0 + w))
                if not allowed[sl][m].all() or occupied[sl][m].any():
                    continue
                inten = rng.uniform(*OBJ_INTENSITY)
                gt[sl][m] = nxt
                obj_img[sl][m] = inten
                grown = ndi.binary_dilation(np.pad(m, GAP_PX), iterations=GAP_PX)
                gy0, gx0 = y0 - GAP_PX, x0 - GAP_PX
                cy0, cx0 = max(gy0, 0), max(gx0, 0)
                cy1, cx1 = min(gy0 + grown.shape[0], SHAPE[0]), min(gx0 + grown.shape[1], SHAPE[1])
                occupied[cy0:cy1, cx0:cx1] |= grown[cy0 - gy0:cy1 - gy0, cx0 - gx0:cx1 - gx0]
                yy, xx = np.nonzero(m)
                rows.append(dict(label=nxt, cell_label=int(cid), intensity=inten, area_px=int(m.sum()),
                                 centroid_y=float(yy.mean() + y0), centroid_x=float(xx.mean() + x0), **p))
                nxt += 1
                break
    return gt, obj_img, rows, free


def _seed(base, cls, i):
    return int.from_bytes(hashlib.sha256(f"{base}|{cls}|{i}".encode()).digest()[:8], "little")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cell-masks-from", required=True, type=Path,
                    help="the old 'Synthetic in cellulo' folder (read only)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--n-images", type=int, default=10, help="per class")
    ap.add_argument("--seed", type=int, default=20261103)
    args = ap.parse_args(argv)
    old, out = args.cell_masks_from.resolve(), args.out.resolve()
    if out == old or old in out.parents:
        ap.error("--out must not be inside the old data folder (it is read-only)")

    masks = load_cell_masks(old)
    print(f"{len(masks)} cell masks recovered from the old backgrounds")
    summary = []
    for ci, cls in enumerate(("small", "large", "irregular")):
        root = out / CLASS_FOLDERS[cls]
        dirs = {k: root / k for k in ("synthetic images", "ground truth", "cell masks", "background images")}
        for d in dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        rows = []
        for i in range(1, args.n_images + 1):
            rng = np.random.default_rng(_seed(args.seed, cls, i))
            src, cells = masks[(ci * args.n_images + i - 1) % len(masks)]
            gt, obj_img, objs, free = generate_image(cls, cells, rng)
            bg = background(cells, rng)
            gfp = render(bg, obj_img, rng)
            dapi = render(background(cells, rng), np.zeros(SHAPE), rng)
            name = f"Syn Img {i}"
            tifffile.imwrite(dirs["synthetic images"] / f"{name}-GFP.tif", gfp)
            tifffile.imwrite(dirs["synthetic images"] / f"{name}-DAPI.tif", dapi)
            tifffile.imwrite(dirs["ground truth"] / f"{name}-labels.tif", gt)
            tifffile.imwrite(dirs["cell masks"] / f"{name}-cells.tif", cells)
            tifffile.imwrite(dirs["background images"] / f"BG {i}.tif", np.rint(bg).astype(np.uint16))
            for r in objs:
                rows.append(dict(image=name, **r))
            n_cells = int(cells.max())
            summary.append(dict(cls=cls, image=name, cells=n_cells, condensate_free_cells=len(free),
                                objects=len(objs), cell_mask_source=src))
            print(f"  {cls:<9} {name:<10} cells={n_cells:2d} free={len(free)} objects={len(objs)}")
        pd.DataFrame(rows).to_csv(root / "objects.csv", index=False)

    config = dict(
        generator="tools/benchmark/synthetic.py", seed=args.seed, n_images_per_class=args.n_images,
        shape=SHAPE, blur_sigma_px=BLUR_SIGMA, noise_uniform_int_inclusive=NOISE, background_range=BG_RANGE,
        object_intensity_range=OBJ_INTENSITY, perlin_periods_px=PERLIN_PERIODS,
        perlin_persistence=PERLIN_PERSISTENCE, gap_px=GAP_PX, edge_margin_px=EDGE_MARGIN_PX,
        condensate_free_fraction=CONDENSATE_FREE_FRACTION, min_cell_area_px=MIN_CELL_AREA_PX,
        density_px2_per_object=DENSITY_PX2_PER_OBJECT, radius_px=RADIUS,
        irregular=dict(semi_major_px_loguniform=IRREGULAR_SEMI_MAJOR, aspect=IRREGULAR_ASPECT,
                       harmonics=IRREGULAR_HARMONICS, amplitude_max=IRREGULAR_AMPLITUDE),
        cell_masks_from=str(old), recipe_source="Synthetic in cellulo/README.txt (old set)",
        ground_truth="ground truth/<name>-labels.tif: uint32, one label per object, 0 = background; "
                     "the pre-blur object footprint",
        images=summary,
    )
    (out / "generation_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
