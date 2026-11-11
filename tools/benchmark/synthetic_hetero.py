"""Heterogeneous synthetic in-cell images: bio-like CHARACTER, controlled difficulty (2026-11-06).

Two uses, one object model:
  * detection-floor sweeps -- everything held at a fairly uniform, moderate baseline while ONE factor runs from
    easy to undetectable (contrast, size, defocus, spacing / overlap, background texture, elongation);
  * a realistic set -- every factor mixed at once, drawn from bio-like ranges, per class (small / irregular /
    large).

What makes real condensates hard, and what each object here can carry:
  intensity   not uniform: a bright core and dimmer rim (core_falloff), a gradient across it, internal texture
  shape       round to elongated (aspect) with lobes; sizes a continuum (sub-pixel to large), rendered by 4x
              supersampling so a 0.75 px object is a partial-pixel blob, not a square
  crowding    objects can be placed touching or overlapping a partner (gap < 0 = overlap)
  defocus     an extra per-object blur; its integrated signal is kept, so an out-of-focus object is dim and wide
  contrast    set as the rendered peak over the photon noise at that spot: CNR = peak / sqrt(gain x level)
Cells are generated (nuclei of bio-like size and shape, random layout; a share transfected and bright, the rest
dim), with smooth texture, fine granularity, dark nucleoli, Poisson noise (gain 1, photon counting) and a mostly
zero background outside the cells. Format = the real raw images: 512 px int16, 0.0977 um/px tags.

Ground truth: one label per object.
  ground truth/          footprint (supersampled coverage >= 0.5); overlaps go to the brighter object
  ground truth visible/  each object's own rendered profile (defocus + PSF) down to half its own peak; a pixel
                         belongs to the object whose own profile is highest there
  ground truth visible 25pct/  the same down to a quarter of its peak (closer to where annotators trace)
  objects.csv            every object's generating values AND its realised CNR, size, defocus, partner / gap
"""
from __future__ import annotations

import hashlib
import math

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage as ndi

SHAPE = (512, 512)
PIXEL_UM = 0.0977
RES_PER_CM = 1e4 / PIXEL_UM
PSF_SIGMA = 1.5
GAIN = 1.0
SS = 4                                   # supersampling for object footprints


def seed_of(*parts):
    return int(hashlib.sha256("-".join(map(str, parts)).encode()).hexdigest()[:8], 16)


# ── cells ──────────────────────────────────────────────────────────────────────────────────────────────────
def make_nuclei(rng, n_range=(9, 15), r_range=(46, 76), shape=SHAPE):
    """Bio-like nuclei: ellipses (aspect 0.65-1) with a gentle wobble, placed without overlapping; a few may be
    cut by the image edge, as in the real fields."""
    lab = np.zeros(shape, np.int32)
    yy, xx = np.mgrid[: shape[0], : shape[1]]
    n_target = int(rng.integers(*n_range))
    k = 0
    for _ in range(1500):
        if k >= n_target:
            break
        r = rng.uniform(*r_range)
        q = rng.uniform(0.65, 1.0)
        a, b = r / math.sqrt(q), r * math.sqrt(q)
        cy, cx = rng.uniform(-0.15 * r, shape[0] + 0.15 * r), rng.uniform(-0.15 * r, shape[1] + 0.15 * r)
        th = rng.uniform(0, math.pi)
        y, x = yy - cy, xx - cx
        u, v = x * math.cos(th) + y * math.sin(th), -x * math.sin(th) + y * math.cos(th)
        ang = np.arctan2(v, u)
        wob = 1 + sum(rng.uniform(0, 0.04) * np.cos(h * ang + rng.uniform(0, 2 * math.pi)) for h in (2, 3, 5))
        m = (u / a) ** 2 + (v / b) ** 2 <= wob ** 2
        if m.sum() < 0.5 * math.pi * r * r:
            continue
        if (lab[m] > 0).any() or (ndi.binary_dilation(m, iterations=2) & (lab > 0)).any():
            continue
        k += 1
        lab[m] = k
    return lab


def smooth_noise(shape, rng, periods=(64, 32, 16)):
    out = np.zeros(shape)
    for i, p in enumerate(periods):
        g = rng.standard_normal((shape[0] // p + 3, shape[1] // p + 3))
        out += ndi.zoom(g, p, order=3)[: shape[0], : shape[1]] * 0.6 ** i
    return (out - out.mean()) / out.std()


def fine_noise(shape, rng, sigma=1.2):
    g = ndi.gaussian_filter(rng.standard_normal(shape), sigma)
    return g / g.std()


def cell_levels(cells, rng, transfected_frac, level_median=150.0, level_sdlog=0.4, texture_rel=0.25,
                fine_rel=0.08, nucleoli=True):
    """Per-pixel nucleoplasm level, which cells are transfected, and the nucleoli mask."""
    level = np.zeros(cells.shape)
    smooth, fine = smooth_noise(cells.shape, rng), fine_noise(cells.shape, rng)
    nuc = np.zeros(cells.shape, bool)
    transfected = {}
    for c in np.unique(cells)[1:]:
        cm = cells == c
        t = rng.random() < transfected_frac
        transfected[int(c)] = t
        L = rng.lognormal(math.log(level_median), level_sdlog) if t else 60.0 * rng.random() ** 2   # dim: mostly ~0, some faintly visible
        level[cm] = np.clip(L * (1 + texture_rel * smooth[cm] + fine_rel * fine[cm]), 0, None)
        if t and nucleoli:
            inner = ndi.binary_erosion(cm, iterations=14)
            ys, xs = np.nonzero(inner)
            n = int(rng.integers(1, 4)) if ys.size else 0
            yy, xx = np.mgrid[: cells.shape[0], : cells.shape[1]]
            this = np.zeros(cells.shape, bool)
            for _ in range(n):
                i = rng.integers(ys.size)
                a, b = rng.uniform(5, 12, 2)
                th = rng.uniform(0, math.pi)
                y, x = yy - ys[i], xx - xs[i]
                u, v = x * math.cos(th) + y * math.sin(th), -x * math.sin(th) + y * math.cos(th)
                this |= (u / a) ** 2 + (v / b) ** 2 <= 1
            this &= cm
            dip = ndi.gaussian_filter(this.astype(float), 2.0) * (1 - rng.uniform(0.35, 0.6))
            level[cm] *= 1 - dip[cm]
            nuc |= this
    return level, transfected, nuc


# ── objects ────────────────────────────────────────────────────────────────────────────────────────────────
def object_window(spec, rng):
    """Supersampled footprint coverage (0..1) and pre-blur intensity pattern (peak-normalised) of one object.
    spec: r_eq, aspect, lobes, core_falloff, gradient, internal_texture, angle."""
    r, q = spec["r_eq"], spec["aspect"]
    a, b = r / math.sqrt(q), r * math.sqrt(q)
    h = int(math.ceil(a * (1 + spec["lobes"]))) + 2
    n = (2 * h + 1) * SS
    c = (n - 1) / 2
    yy, xx = (np.mgrid[:n, :n] - c) / SS
    th = spec["angle"]
    u, v = xx * math.cos(th) + yy * math.sin(th), -xx * math.sin(th) + yy * math.cos(th)
    ang = np.arctan2(v / b, u / a)
    wob = 1 + sum(spec["lobes"] * w * np.cos(k * ang + p) for k, w, p in spec["lobe_terms"])
    rho = np.sqrt((u / a) ** 2 + (v / b) ** 2) / wob
    inside = rho <= 1
    prof = (1 - spec["core_falloff"] * np.clip(rho, 0, 1) ** 2) * (1 + spec["gradient"] * u / max(a, 1e-6))
    if spec["internal_texture"] > 0:
        tex = ndi.gaussian_filter(rng.standard_normal((n, n)), SS * 1.0)
        prof = prof * (1 + spec["internal_texture"] * tex / max(tex.std(), 1e-9))
    pat_ss = np.where(inside, np.clip(prof, 0.05, None), 0.0)
    cov = inside.reshape(2 * h + 1, SS, 2 * h + 1, SS).mean((1, 3))
    pat = pat_ss.reshape(2 * h + 1, SS, 2 * h + 1, SS).mean((1, 3))
    if cov.max() < 0.5:                    # sub-pixel object: its brightest pixel is its footprint
        cov = np.where(cov == cov.max(), 1.0, cov)
    return cov, pat / max(pat.max(), 1e-9)


def default_spec(rng, r_eq=2.0, aspect=None, lobes=0.0, core_falloff=None, gradient=None, internal_texture=0.1,
                 defocus=0.0, cnr=8.0):
    return dict(r_eq=float(r_eq), aspect=float(rng.uniform(0.8, 1.0) if aspect is None else aspect),
                lobes=float(lobes), lobe_terms=[(k, rng.uniform(0.3, 1.0), rng.uniform(0, 2 * math.pi)) for k in (2, 3, 4)],
                core_falloff=float(rng.uniform(0, 0.2) if core_falloff is None else core_falloff),
                gradient=float(rng.uniform(-0.1, 0.1) if gradient is None else gradient),
                internal_texture=float(internal_texture), angle=float(rng.uniform(0, math.pi)),
                defocus=float(defocus), cnr=float(cnr))


def render_object(pat, defocus):
    """Pre-PSF object after its own defocus, and its fully rendered (defocus + PSF) profile, both padded."""
    pad = int(math.ceil(3 * math.hypot(PSF_SIGMA, defocus))) + 2
    z = np.pad(pat, pad)
    pre = ndi.gaussian_filter(z, defocus) if defocus > 0 else z
    return pre, ndi.gaussian_filter(pre, PSF_SIGMA), pad


class Field:
    """One field: cells, objects added one by one, then rendered with noise."""

    def __init__(self, rng, transfected_frac=0.7, texture_rel=0.25, fine_rel=0.08, level_median=150.0,
                 nuclei_kw=None):
        self.rng = rng
        self.cells = make_nuclei(rng, **(nuclei_kw or {}))
        self.level, self.transfected, self.nucleoli = cell_levels(
            self.cells, rng, transfected_frac, level_median=level_median, texture_rel=texture_rel, fine_rel=fine_rel)
        self.occupied = np.zeros(SHAPE, bool)
        self.obj_pre = np.zeros(SHAPE)
        self.objects = []        # dicts with window data

    def free_mask(self, margin=3):
        ok = np.zeros(SHAPE, bool)
        for c, t in self.transfected.items():
            if t:
                ok |= self.cells == c
        ok = ndi.binary_erosion(ok, iterations=margin) & ~ndi.binary_dilation(self.nucleoli, iterations=2)
        return ok & ~self.occupied

    def add(self, spec, center=None, min_gap=4):
        """Place one object at a random free spot, at least `min_gap` px from every other object; or, for the
        partner of a pair, at `center` (it may touch or overlap its partner -- the first of a pair is placed with
        enough clearance that nothing else is near). Returns its index or None."""
        cov, pat = object_window(spec, self.rng)
        h = cov.shape[0] // 2
        fp = cov >= 0.5
        if center is None:
            free = self.free_mask()
            ys, xs = np.nonzero(free)
            if ys.size == 0:
                return None
            for _ in range(60):
                i = self.rng.integers(ys.size)
                cy, cx = ys[i], xs[i]
                if self._fits(fp, cy, cx, free, min_gap):
                    break
            else:
                return None
        else:
            cy, cx = int(round(center[0])), int(round(center[1]))
            cell_ok = self.free_mask() | self.occupied
            if not self._fits(fp, cy, cx, cell_ok, 0, check_occupied=False):
                return None
        y0, x0 = cy - h, cx - h
        local = float(np.median(self.level[y0:y0 + fp.shape[0], x0:x0 + fp.shape[1]][fp]))
        noise = math.sqrt(GAIN * max(local, 1.0))
        # amplitude from the IN-FOCUS rendered peak: defocus then spreads the same signal (peak drops)
        _, rend0, _ = render_object(pat, 0.0)
        amp = spec["cnr"] * noise / max(rend0.max(), 1e-9)
        pre, rend, pad = render_object(pat * amp, spec["defocus"])
        Y0, X0 = y0 - pad, x0 - pad
        sl, wsl = self._clip(Y0, X0, pre.shape)
        self.obj_pre[sl] += pre[wsl]
        self.occupied[y0:y0 + fp.shape[0], x0:x0 + fp.shape[1]] |= ndi.binary_dilation(fp, iterations=1)
        self.objects.append(dict(spec=spec, cy=cy, cx=cx, y0=y0, x0=x0, cov=cov * amp, fp=fp, Y0=Y0, X0=X0, rend=rend,
                                 amp=amp, local_level=local, noise=noise, realised_cnr=rend.max() / noise,
                                 cell=int(self.cells[cy, cx])))
        return len(self.objects) - 1

    def _fits(self, fp, cy, cx, free, gap, check_occupied=True):
        h = fp.shape[0] // 2
        y0, x0 = cy - h, cx - h
        if y0 < 0 or x0 < 0 or y0 + fp.shape[0] > SHAPE[0] or x0 + fp.shape[1] > SHAPE[1]:
            return False
        win = free[y0:y0 + fp.shape[0], x0:x0 + fp.shape[1]]
        if not win[fp].all():
            return False
        if check_occupied and gap > 0:
            g = ndi.binary_dilation(fp, iterations=gap)
            if (self.occupied[y0:y0 + fp.shape[0], x0:x0 + fp.shape[1]] & g).any():
                return False
        return True

    @staticmethod
    def _clip(Y0, X0, shp):
        y0, x0 = max(Y0, 0), max(X0, 0)
        y1, x1 = min(Y0 + shp[0], SHAPE[0]), min(X0 + shp[1], SHAPE[1])
        return (slice(y0, y1), slice(x0, x1)), (slice(y0 - Y0, y1 - Y0), slice(x0 - X0, x1 - X0))

    def render(self):
        rng = self.rng
        soft = ndi.gaussian_filter((self.cells > 0).astype(float), 1.0)
        # dim cytoplasm around each transfected nucleus (an irregular cell body, 4-10% of the nuclear level)
        body = np.zeros(SHAPE)
        wob = smooth_noise(SHAPE, rng, periods=(32, 16))
        for c, t in self.transfected.items():
            if not t:
                continue
            cm = self.cells == c
            dist = ndi.distance_transform_edt(~cm)
            reach = rng.uniform(12, 30) * (1 + 0.35 * wob)
            frac = rng.uniform(0.04, 0.10) * float(np.median(self.level[cm]))
            body = np.maximum(body, np.where((dist > 0) & (dist < reach), frac * np.clip(1 - dist / np.maximum(reach, 1), 0, 1) ** 0.5, 0))
        body *= (1 - soft)
        mean = ndi.gaussian_filter(self.level * soft + body + self.obj_pre, PSF_SIGMA)
        zero_frac, haze_mean = 0.55, 6.0
        haze = np.where(rng.random(SHAPE) < zero_frac, 0.0, haze_mean / (1 - zero_frac)) * (1 - soft)
        gfp = rng.poisson(np.clip(mean, 0, None) / GAIN) * GAIN + rng.poisson(haze)
        dlev = np.zeros(SHAPE)
        dtex = smooth_noise(SHAPE, rng)
        for c in np.unique(self.cells)[1:]:
            cm = self.cells == c
            dlev[cm] = rng.uniform(15, 50) * (1 + 0.2 * dtex[cm])
        dapi = rng.poisson(np.clip(ndi.gaussian_filter(dlev * soft, PSF_SIGMA) + 3.0 * (1 - soft), 0, None))
        # ground truth: footprint (brighter object wins overlaps) and visible (own half max, highest own profile wins)
        gt = np.zeros(SHAPE, np.int32)
        best = np.zeros(SHAPE)
        vis = np.zeros(SHAPE, np.int32)
        vbest = np.zeros(SHAPE)
        vis25 = np.zeros(SHAPE, np.int32)
        vbest25 = np.zeros(SHAPE)
        for i, o in enumerate(self.objects, 1):
            sl, wsl = self._clip(o["y0"], o["x0"], o["fp"].shape)
            val = np.where(o["fp"], o["cov"], 0)[wsl]
            win = val > best[sl]
            gt[sl][win] = i
            best[sl][win] = val[win]
            sl2, wsl2 = self._clip(o["Y0"], o["X0"], o["rend"].shape)
            r = o["rend"][wsl2]
            m = (r >= 0.5 * o["rend"].max()) & (r > vbest[sl2])
            vis[sl2][m] = i
            vbest[sl2][m] = r[m]
            m = (r >= 0.25 * o["rend"].max()) & (r > vbest25[sl2])
            vis25[sl2][m] = i
            vbest25[sl2][m] = r[m]
        vis[self.cells == 0] = 0
        vis25[self.cells == 0] = 0
        self.vis25 = vis25
        return gfp, dapi, gt, vis

    def table(self, gt, vis):
        rows = []
        cy = np.array([o["cy"] for o in self.objects]) if self.objects else np.zeros(0)
        cx = np.array([o["cx"] for o in self.objects]) if self.objects else np.zeros(0)
        for i, o in enumerate(self.objects, 1):
            d = np.hypot(cy - o["cy"], cx - o["cx"])
            d[i - 1] = np.inf
            s = o["spec"]
            rows.append(dict(label=i, cell=o["cell"], y=o["cy"], x=o["cx"], r_eq=s["r_eq"], aspect=s["aspect"],
                             lobes=s["lobes"], core_falloff=s["core_falloff"], gradient=s["gradient"],
                             internal_texture=s["internal_texture"], defocus=s["defocus"], cnr_target=s["cnr"],
                             cnr=o["realised_cnr"], local_level=o["local_level"], amplitude=o["amp"],
                             footprint_px=int((gt == i).sum()), visible_px=int((vis == i).sum()),
                             nearest_centre_px=float(d.min()) if len(d) > 1 else np.nan,
                             partner=s.get("partner", -1), gap_px=s.get("gap", np.nan)))
        return pd.DataFrame(rows)


def write_tif(path, arr):
    tifffile.imwrite(path, np.clip(arr, -32768, 32767).astype(np.int16), resolution=(RES_PER_CM, RES_PER_CM),
                     resolutionunit="CENTIMETER", description="PyCAT heterogeneous synthetic in-cell image",
                     metadata=None)


def save_field(field, base, name):
    gfp, dapi, gt, vis = field.render()
    for sub in ("synthetic images", "ground truth", "ground truth visible", "ground truth visible 25pct", "cell masks"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    tifffile.imwrite(base / "ground truth visible 25pct" / f"{name}-labels.tif", field.vis25.astype(np.uint16))
    write_tif(base / "synthetic images" / f"{name}-GFP.tif", gfp)
    write_tif(base / "synthetic images" / f"{name}-DAPI.tif", dapi)
    tifffile.imwrite(base / "ground truth" / f"{name}-labels.tif", gt.astype(np.uint16))
    tifffile.imwrite(base / "ground truth visible" / f"{name}-labels.tif", vis.astype(np.uint16))
    tifffile.imwrite(base / "cell masks" / f"{name}-cells.tif", field.cells.astype(np.uint16))
    t = field.table(gt, vis)
    t.insert(0, "image", name)
    t["cell_transfected"] = t.cell.map(field.transfected)
    return t
