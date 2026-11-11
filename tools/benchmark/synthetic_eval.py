"""Synthetic set (tools/benchmark/synthetic.py output) -> the synthetic sheets.

Layout read, per class folder:
  synthetic images/Syn Img <i>-GFP.tif        raw, intensities for CNR
  ground truth/Syn Img <i>-labels.tif         instance GT (reference 'synthetic_gt')
  cell masks/Syn Img <i>-cells.tif            labelled cells (synthetic_spurious is per cell)
  method masks/PyCAT/Syn Img <i>-DAPI/Syn Img <i>-DAPI_condensate_labels.tiff
  method masks/<CellProfiler|Squassh>/...     any .tif/.tiff/.png whose name holds
                                              'Syn Img <i>' (not followed by a digit);
                                              binary masks are labelled 8-connected
A method with no masks for an image is logged and skipped, never guessed.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import loaders
import matching
import naming
import numpy as np
import objects
import pandas as pd
from scipy.stats import norm
from skimage.measure import label

REFERENCE = "synthetic_gt"
CLASS_FOLDERS = {"small": "small puncta (3-8px rad)", "large": "large puncta (10-20px rad)",
                 "irregular": "irregular puncta"}
CNR_BINS = (-np.inf, 0, 1, 2, 3, 4, 6, 8, 12, 16, 24, np.inf)
AREA_UM2_BINS = (0, 0.25, 0.5, 1, 2, 4, 8, 16, np.inf)
MASK_EXT = (".tif", ".tiff", ".png")


@dataclass
class SynImage:
    cls: str
    cell_id: str                  # "Syn Img <i>"
    raw: np.ndarray
    gt: np.ndarray
    cells: np.ndarray
    preds: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    log: list = field(default_factory=list)


def _as_labels(a):
    a = np.asarray(a)
    if a.ndim == 3:                       # RGB(A) png of a binary mask
        a = a[..., :3].max(-1)
    u = np.unique(a)
    if len(u) <= 2:
        return label(a > 0, connectivity=2).astype(np.int64), "binary -> labelled 8-conn"
    return a.astype(np.int64), "labelled, used as-is"


def _method_file(folder: Path, name: str):
    if not folder.is_dir():
        return None
    pat = re.compile(re.escape(name) + r"(?!\d)")
    hits = sorted(p for p in loaders.walk_sorted(folder) if p.suffix.lower() in MASK_EXT and pat.search(p.name))
    return hits


def load_synthetic(root: Path, classes=naming.CLASSES):
    out = []
    for cls in classes:
        base = root / CLASS_FOLDERS[cls]
        if not base.is_dir():
            continue
        names = sorted({re.match(r"(Syn Img \d+)-labels", f).group(1)
                        for f in os.listdir(base / "ground truth") if f.endswith("-labels.tif")},
                       key=lambda s: int(s.split()[-1]))
        for name in names:
            im = SynImage(cls, name,
                          raw=loaders.read_mask(base / "synthetic images" / f"{name}-GFP.tif").astype(np.float64),
                          gt=loaders.read_mask(base / "ground truth" / f"{name}-labels.tif").astype(np.int64),
                          cells=loaders.read_mask(base / "cell masks" / f"{name}-cells.tif").astype(np.int64))
            p = base / "method masks" / "PyCAT" / f"{name}-DAPI" / f"{name}-DAPI_condensate_labels.tiff"
            if p.exists():
                im.preds["PyCAT"] = loaders.read_mask(p).astype(np.int64)
                im.files["PyCAT"] = p.relative_to(root).as_posix()
            else:
                im.log.append(("PyCAT", "missing", p.relative_to(root).as_posix()))
            for m in ("CellProfiler", "Squassh"):
                hits = _method_file(base / "method masks" / m, name)
                if not hits:
                    im.log.append((m, "missing", f"no mask naming '{name}' under method masks/{m}"))
                    continue
                if len(hits) > 1:
                    im.log.append((m, "ambiguous", "; ".join(h.relative_to(root).as_posix() for h in hits)))
                    continue
                im.preds[m], how = _as_labels(loaders.read_mask(hits[0]))
                im.files[m] = hits[0].relative_to(root).as_posix()
                im.log.append((m, "loaded", how))
            out.append(im)
    return out


Z95 = norm.ppf(0.975)


def wilson(k, n, z=Z95):
    if n == 0:
        return np.nan, np.nan
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def _settings(ps):
    unit = "um" if ps == ps else "px"
    return ([("iou", t, "iou", t) for t in matching.TAUS]
            + [("centroid", t, unit, np.nan) for t in matching.CENTROID_TOLS_UM])


def compute(images, dataset, ps):
    obj_gt, obj_pred, match_rows, sm_sens, spur, log = [], [], [], [], [], []
    for im in images:
        base = dict(dataset=dataset, cell_id=im.cell_id, **{"class": im.cls})
        for src, ev, detail in im.log:
            log.append({**base, "source": src, "event": ev, "detail": detail})
        for o in objects.measure(im.gt, im.raw, ps):
            obj_gt.append({**base, "reference": REFERENCE, "gt_label": o.pop("label"), **o})
        gt_cell = _cell_of(im.gt, im.cells)
        for s in sorted(im.preds):
            lab = im.preds[s]
            for o in objects.measure(lab, im.raw, ps):
                obj_pred.append({**base, "source": s, "source_type": "method", "pred_label": o.pop("label"), **o})
            pr = matching.PairResult(im.gt, lab, ps)
            key = {**base, "reference": REFERENCE, "source": s, "source_type": "method"}
            for cover in matching.COVER_SENSITIVITY:
                s_, m_ = pr.split_merge_at(cover)
                sm_sens.append({**key, "cover": cover, "n_gt": pr.ng, "n_pred": pr.np_, "splits": s_, "merges": m_})
            for rule, param, unit, tau in _settings(ps):
                headline = ((rule == "iou" and np.isclose(param, matching.HEADLINE_TAU))
                            or (rule == "centroid" and np.isclose(param, matching.HEADLINE_CENTROID_UM)))
                rows, _ = pr.rows(rule, param, boundary=headline)
                for r in rows:
                    match_rows.append({**key, "match_rule": rule, "match_param": param,
                                       "match_param_unit": unit, "tau": tau, **r})
            pred_cell = _cell_of(lab, im.cells)
            for c in range(0, int(im.cells.max()) + 1):
                n_gt = int(sum(1 for v in gt_cell.values() if v == c))
                n_det = int(sum(1 for v in pred_cell.values() if v == c))
                spur.append({**base, "cell_label": c, "cell_kind": "extracellular" if c == 0 else "cell",
                             "source": s, "n_gt_objects": n_gt, "n_detections": n_det,
                             "detections_per_condensate_free_cell": (n_det if (c > 0 and n_gt == 0) else np.nan),
                             "note": ""})
    return dict(matches=pd.DataFrame(match_rows), objects_gt=pd.DataFrame(obj_gt),
                objects_pred=pd.DataFrame(obj_pred), split_merge_sensitivity=pd.DataFrame(sm_sens),
                synthetic_spurious=pd.DataFrame(spur), loader_log=pd.DataFrame(log))


def _cell_of(lab, cells):
    """{object label: cell label at its (rounded) centroid}; 0 = outside every cell."""
    from scipy import ndimage
    ids = np.unique(lab)
    ids = ids[ids > 0]
    if not len(ids):
        return {}
    cms = ndimage.center_of_mass(np.ones_like(lab), lab, ids)
    H, W = cells.shape
    return {int(i): int(cells[min(int(round(y)), H - 1), min(int(round(x)), W - 1)])
            for i, (y, x) in zip(ids, cms, strict=True)}


def _binned(gt_rows, col, bins, lo_name, hi_name):
    rows = []
    keys = ["dataset", "class", "reference", "source", "match_rule", "match_param"]
    for k, g in gt_rows.groupby(keys, sort=True):
        idx = pd.cut(g[col], bins, right=False)
        for iv, gg in g.groupby(idx, observed=False):
            n, d = len(gg), int(gg.detected.sum())
            lo, hi = wilson(d, n)
            rows.append({**dict(zip(keys, k, strict=True)), lo_name: iv.left, hi_name: iv.right,
                         "n_gt": n, "n_detected": d, "detection_prob": d / n if n else np.nan,
                         "ci95_lo": lo, "ci95_hi": hi, "note": ""})
    return pd.DataFrame(rows)


def sensitivity(matches, objects_gt):
    """sensitivity_cnr, sensitivity_size at the headline settings (both match rules)."""
    m = matches[matches.reference.eq(REFERENCE) & matches.gt_label.notna()]
    m = m[((m.match_rule == "iou") & np.isclose(m.match_param, matching.HEADLINE_TAU))
          | ((m.match_rule == "centroid") & np.isclose(m.match_param, matching.HEADLINE_CENTROID_UM))]
    m = m.assign(detected=m.match_type.eq("TP"))
    og = objects_gt[objects_gt.reference.eq(REFERENCE)][
        ["dataset", "cell_id", "class", "reference", "gt_label", "cnr", "area_um2", "area_px"]]
    j = m.merge(og, on=["dataset", "cell_id", "class", "reference", "gt_label"], how="left", validate="m:1")
    return (_binned(j, "cnr", CNR_BINS, "cnr_bin_lo", "cnr_bin_hi"),
            _binned(j, "area_um2", AREA_UM2_BINS, "area_um2_bin_lo", "area_um2_bin_hi"))
