"""Synthetic in-cell images MATCHED TO THE REAL FIELDS (2026-11-06).

    python tools/benchmark/synthetic_biomatched.py --stats <bio_measurements dir> --bio <Biological data dir> --out <dir>

The 2024 set was drawn from a recipe (flat objects 40-400, Perlin 4-400 everywhere in the cell, sigma-4 blur,
white noise 1-40) that put condensates at 1-2 noise sigmas above a texture as bright as they are. The real
fields are nothing like that (measured by bio_field_stats.py on the 27 annotated fields, raw 512 grid):

  quantity                      real fields                              this generator
  grid / format                 512 px int16, 0.0977 um/px tags          same (the bio config runs 1:1, upscale incl.)
  cell layouts                  PyCAT cell masks of the 27 fields         the same masks, flipped / rotated
  which cells are bright        14-33% transfected, rest ~0               each cell copies a REAL cell of the same field:
                                                                          nucleoplasm level, texture, object density
  nucleoplasm texture           sd(gauss 8 px) / level 0.16-0.41          multi-octave noise scaled to the copied cell,
                                dark nucleoli                             + 1-3 dark nucleoli (35-60% level) per bright one
  outside cells                 mostly exactly 0 (photon counting)        dim haze at the field's measured mean, then noise
  noise                         var = g * mean (g 1.7 / 2.6 / 3.5)        Poisson(mean / g) * g, per class g
  optical blur                  edge sigma ~2.2 px incl. object edge     PSF sigma 1.5 px on soft-edged objects
  objects                       sizes/axes/eccentricity of the experts'  drawn from the experts' consensus objects
                                consensus objects                         of the class (axes shrunk by EDGE_SHRINK_PX,
                                                                          the annotators' trace beyond half max)
  object contrast               peak above ring / ring level, per object drawn from the same objects, calibrated
                                                                          through the blur so the RENDERED peak matches
Ground truth, two conventions (the benchmark must pick one, see README):
  ground truth/           <name>-labels.tif   footprint of each object before blur (instance labels)
  ground truth visible/   <name>-labels.tif   each object grown to 25% of its own rendered peak, kept apart by
                                              watershed (close to where the experts traced: ~2 px past half max)
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage as ndi
from skimage.draw import ellipse
from skimage.segmentation import watershed

CLASSES = {"small": "Small condensates", "irregular": "Irregular condensates", "large": "Large condensates"}
N_IMAGES = 10
PSF_SIGMA = 1.5
OBJ_EDGE_SIGMA = 0.8          # object's own edge softness before the PSF (total ~1.7 px; experts' edges ~2.2)
EDGE_SHRINK_PX = 0.5          # experts trace past the half-max contour (~2 px on large objects)
DEBLUR_PX = 1.2               # an expert axis includes the blur: footprint semi-axis = sqrt(a^2 - DEBLUR_PX^2)
MIN_SEMI_AXIS = 0.6
TEXTURE_PERIODS = (64, 32, 16)
GAP_PX = 1
VISIBLE_LEVEL = 0.5           # half maximum: matches the experts' object sizes on small / irregular (README)
NUCLEOLI = (1, 3)             # dark nucleoli per transfected nucleus, as in the real fields
NUCLEOLUS_SEMI_AXES = (5.0, 12.0)
NUCLEOLUS_LEVEL = (0.35, 0.6)  # fraction of the nucleoplasm level
PIXEL_UM = 0.0977
RES_PER_CM = 1e4 / PIXEL_UM
DAPI_GAIN = 1.0


def _seed(base, cls, i):
    return int(hashlib.sha256(f"{base}-{cls}-{i}".encode()).hexdigest()[:8], 16)


def texture(shape, rng):
    out = np.zeros(shape)
    for k, p in enumerate(TEXTURE_PERIODS):
        g = rng.standard_normal((shape[0] // p + 3, shape[1] // p + 3))
        up = ndi.zoom(g, p, order=3)[: shape[0], : shape[1]]
        out += up * 0.6 ** k
    return (out - out.mean()) / out.std()


def object_footprint(row, cls, rng):
    """A filled shape with the expert object's axes (shrunk by the annotators' over-trace), random angle."""
    def deblur(x):
        x = max(x - EDGE_SHRINK_PX, 0.0)
        return float(np.sqrt(max(x * x - DEBLUR_PX ** 2, MIN_SEMI_AXIS ** 2)))
    if np.isfinite(row.major) and np.isfinite(row.minor) and row.major > 0:
        a, b = deblur(row.major / 2), deblur(row.minor / 2)
    else:
        a = b = deblur(row.eq_radius)
    h = int(np.ceil(a)) + 3
    m = np.zeros((2 * h + 1, 2 * h + 1), bool)
    rr, cc = ellipse(h, h, a, b, shape=m.shape, rotation=rng.uniform(0, np.pi))
    m[rr, cc] = True
    if cls == "irregular" and a > 2.5:            # gentle lobes: solidity ~0.94 as measured
        yy, xx = np.mgrid[-h:h + 1, -h:h + 1]
        th = np.arctan2(yy, xx)
        r = np.hypot(yy, xx)
        rad = 1 + sum(rng.uniform(0, 0.08) * np.cos(k * th + rng.uniform(0, 2 * np.pi)) for k in (2, 3, 4))
        m &= r <= rad * max(a, b) + 0.5
    if not m.any():
        m[h, h] = True
    return m


def calibrate_amplitude(shape_mask, target_peak):
    """Footprint amplitude whose RENDERED (edge-softened + PSF) 95th-percentile pixel equals target_peak."""
    pad = 8
    z = np.pad(shape_mask.astype(float), pad)
    r = ndi.gaussian_filter(ndi.gaussian_filter(z, OBJ_EDGE_SIGMA), PSF_SIGMA)
    inside = np.pad(shape_mask, pad)
    p = np.percentile(r[inside], 95) if inside.any() else r.max()
    return target_peak / max(p, 1e-6)


def place(free, fp, rng, tries=80):
    h, w = fp.shape
    ys, xs = np.nonzero(free)
    if ys.size == 0:
        return None
    for _ in range(tries):
        k = rng.integers(ys.size)
        y0, x0 = ys[k] - h // 2, xs[k] - w // 2
        if y0 < 0 or x0 < 0 or y0 + h > free.shape[0] or x0 + w > free.shape[1]:
            continue
        if free[y0:y0 + h, x0:x0 + w][fp].all():
            return y0, x0
    return None


def generate(cls, layout, cells_tab, objs_tab, field_tab, gain, rng, visible_level=None):
    visible_level = VISIBLE_LEVEL if visible_level is None else visible_level
    cells = layout
    shape = cells.shape
    level = np.zeros(shape)
    dapi_level = np.zeros(shape)
    obj_img = np.zeros(shape)
    labels = np.zeros(shape, np.int32)
    vis_peaks = []
    rows = []
    tex, tex_d = texture(shape, rng), texture(shape, rng)
    nxt = 1
    ids = np.unique(cells)[1:]
    # each cell copies a real cell of the SAME field the layout came from (its transfected / dark mix kept),
    # biggest real cells to biggest layout cells, so densities land on cells of the right size
    order = cells_tab.sort_values("area_px", ascending=False).reset_index(drop=True)
    by_size = ids[np.argsort([-(cells == c).sum() for c in ids])]
    for k, c in enumerate(by_size):
        cm = cells == c
        real = order.iloc[k % len(order)]
        L = max(real.nuc_median, 0.0)
        rel = real.texture_sd8 / L if L > 1 else 0.0
        level[cm] = np.clip(L * (1 + min(rel, 0.6) * tex[cm]), 0, None)
        nucleoli = np.zeros(shape, bool)
        if L > 20:
            ys, xs = np.nonzero(ndi.binary_erosion(cm, iterations=14))
            for _ in range(int(rng.integers(NUCLEOLI[0], NUCLEOLI[1] + 1)) if ys.size else 0):
                k = rng.integers(ys.size)
                rr, cc = ellipse(ys[k], xs[k], *rng.uniform(*NUCLEOLUS_SEMI_AXES, 2), shape=shape,
                                 rotation=rng.uniform(0, np.pi))
                nucleoli[rr, cc] = True
            nucleoli &= cm
            dip = ndi.gaussian_filter(nucleoli.astype(float), 2.0) * (1 - rng.uniform(*NUCLEOLUS_LEVEL))
            level[cm] *= (1 - dip[cm])
        dl = max(real.dapi_median, 1.0)
        dapi_level[cm] = np.clip(dl * (1 + min(real.dapi_texture_sd8 / dl, 0.6) * tex_d[cm]), 0, None)
        own = objs_tab[objs_tab.cell == real.cell]          # this real cell's own condensates
        n_obj = int(rng.poisson(len(own) / max(real.area_px, 1) * cm.sum())) if len(own) else 0
        free = ndi.binary_erosion(cm, iterations=3) & ~ndi.binary_dilation(nucleoli, iterations=2)
        for _ in range(n_obj):
            o = own.iloc[rng.integers(len(own))]
            fp = object_footprint(o, cls, rng)
            pos = place(free, fp, rng)
            if pos is None:
                continue
            y0, x0 = pos
            sl = (slice(y0, y0 + fp.shape[0]), slice(x0, x0 + fp.shape[1]))
            target = float(o.peak_above_bg)                 # absolute, as measured on the real object
            amp = calibrate_amplitude(fp, target)
            obj_img[sl][fp] += amp
            labels[sl][fp] = nxt
            vis_peaks.append((nxt, amp))
            free[sl] &= ~ndi.binary_dilation(fp, iterations=GAP_PX + 1)
            rows.append(dict(label=nxt, cell=int(c), y=y0 + fp.shape[0] // 2, x=x0 + fp.shape[1] // 2,
                             area_px=int(fp.sum()), amplitude=amp, target_peak_above_bg=target,
                             source_field=int(o.field), source_label=int(o.label)))
            nxt += 1
    soft_cells = ndi.gaussian_filter((cells > 0).astype(float), 1.0)
    f = field_tab.iloc[0]
    # outside the cells the detector reads mostly exactly 0 with sparse counts (zero-inflated, as measured)
    z = float(np.clip(f.bg_gfp_zero_frac, 0, 0.95))
    haze = np.where(rng.random(shape) < z, 0.0, f.bg_gfp_mean / (1 - z))
    gfp_mean = ndi.gaussian_filter(level * soft_cells + ndi.gaussian_filter(obj_img, OBJ_EDGE_SIGMA), PSF_SIGMA)
    gfp = rng.poisson(np.clip(gfp_mean, 0, None) / gain) * gain + rng.poisson(haze * (1 - soft_cells) / gain) * gain
    dapi_mean = ndi.gaussian_filter(dapi_level * soft_cells, PSF_SIGMA) + f.bg_dapi_mean * (1 - soft_cells)
    dapi = rng.poisson(np.clip(dapi_mean, 0, None) / DAPI_GAIN) * DAPI_GAIN
    # visible extent: each object's own rendered profile down to VISIBLE_LEVEL of its peak, kept apart
    vis = np.zeros(shape, np.int32)
    if labels.max():
        rendered = ndi.gaussian_filter(ndi.gaussian_filter(obj_img, OBJ_EDGE_SIGMA), PSF_SIGMA)
        peak = ndi.maximum(rendered, labels, index=np.arange(1, labels.max() + 1))
        grow = watershed(-rendered, labels, mask=rendered > 0)
        thr = np.zeros(labels.max() + 1)
        thr[1:] = visible_level * np.asarray(peak)
        vis = np.where((grow > 0) & (rendered >= thr[grow]) & (cells > 0), grow, 0).astype(np.int32)
    return gfp, dapi, labels, vis, pd.DataFrame(rows)


def write_tif(path, arr):
    tifffile.imwrite(path, np.clip(arr, -32768, 32767).astype(np.int16), resolution=(RES_PER_CM, RES_PER_CM),
                     resolutionunit="CENTIMETER", description="PyCAT bio-matched synthetic in-cell image",
                     metadata=None)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", required=True, type=Path)
    ap.add_argument("--bio", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--seed", default="biomatched-2026-11-06")
    ap.add_argument("--visible-level", type=float, default=VISIBLE_LEVEL)
    a = ap.parse_args(argv)
    C = pd.read_csv(a.stats / "bio_cells.csv")
    O = pd.read_csv(a.stats / "bio_objects.csv")
    F = pd.read_csv(a.stats / "bio_fields.csv")
    N = pd.read_csv(a.stats / "bio_noise.csv")
    params = {}
    for cls, folder in CLASSES.items():
        # photon counting: in the nucleoplasm of transfected cells noise^2 ~= gain * level, gain ~1
        ann = C[(C.cls == cls) & (C.annotated) & (C.nuc_median > 20)]
        gain = float(np.median(ann.pixel_noise ** 2 / ann.nuc_median))
        params[cls] = dict(gain=gain, psf_sigma=PSF_SIGMA, obj_edge_sigma=OBJ_EDGE_SIGMA, edge_shrink_px=EDGE_SHRINK_PX,
                           deblur_px=DEBLUR_PX, visible_level=a.visible_level, n_images=N_IMAGES)
        base = a.out / CLASSES[cls]
        for sub in ("synthetic images", "ground truth", "ground truth visible", "cell masks"):
            (base / sub).mkdir(parents=True, exist_ok=True)
        all_obj = []
        for i in range(1, N_IMAGES + 1):
            rng = np.random.default_rng(_seed(a.seed, cls, i))
            fld = (i - 1) % 9 + 1
            lay = tifffile.imread(a.bio / folder / "Analysis" / "pycat" / "Cell mask"
                                  / f"In Cell {fld}-DAPI_labeled_cells.tiff")[::2, ::2].astype(np.int32)
            lay = np.rot90(lay, k=int(rng.integers(4)))
            if rng.random() < 0.5:
                lay = lay[:, ::-1]
            lay = np.ascontiguousarray(lay)
            gfp, dapi, gt, vis, objs = generate(cls, lay, C[(C.cls == cls) & (C.field == fld)],
                                                O[(O.cls == cls) & (O.field == fld)],
                                                F[(F.cls == cls) & (F.field == fld)], gain, rng, a.visible_level)
            name = f"Syn Img {i}"
            write_tif(base / "synthetic images" / f"{name}-GFP.tif", gfp)
            write_tif(base / "synthetic images" / f"{name}-DAPI.tif", dapi)
            tifffile.imwrite(base / "ground truth" / f"{name}-labels.tif", gt.astype(np.uint16))
            tifffile.imwrite(base / "ground truth visible" / f"{name}-labels.tif", vis.astype(np.uint16))
            tifffile.imwrite(base / "cell masks" / f"{name}-cells.tif", lay.astype(np.uint16))
            objs.insert(0, "image", name)
            objs["layout_field"] = fld
            all_obj.append(objs)
            print(cls, name, "objects", len(objs), flush=True)
        pd.concat(all_obj).to_csv(base / "objects.csv", index=False)
    (a.out / "generator_params.json").write_text(json.dumps(params, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
