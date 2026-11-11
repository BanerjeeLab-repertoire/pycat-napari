"""Read-only loaders for the biological benchmark round.

Decisions applied here (all recorded in run_metadata by evaluate.py):
  * Every mask is read as-is; nothing is resized to fit. A shape mismatch
    refuses the cell (logged), per spec.
  * PyCAT: the scored masks are BINARY. Per the 2026-10-30 decision the
    full-size (1024) mask is labelled with 8-connectivity and the labels are
    then decimated to Meet's 512 grid by taking every second pixel. That is
    exactly Meet's downsampling (DS: cv2.INTER_NEAREST at 0.5x == [::2, ::2],
    verified 27/27 in Phase 0), so the pixels scored are his; only the object
    identities come from the full-size mask. Evidence that 8-connected
    components ARE PyCAT's objects: in every batch output in the folder,
    condensate_labels has exactly as many labels as 8-connected components.
  * CellProfiler / Squassh / annotators / consensus: labelled masks used as-is.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import naming
import numpy as np

PYCAT_LABEL_CONNECTIVITY = 8   # decision 2026-10-30; see module docstring
PYCAT_DECIMATION = 2           # Meet's DS: 1024 -> 512 nearest == [::2, ::2]


# ---------------------------------------------------------------- filesystem
def long_path(p: Path) -> Path:
    """Windows extended-length prefix: some synthetic files exceed MAX_PATH."""
    s = str(p)
    prefix = "\\\\?\\"
    return Path(prefix + s) if os.name == "nt" and not s.startswith(prefix) else p


def walk_sorted(root: Path):
    """Recursive, sorted file listing via os.scandir (no glob: the path has [ ])."""
    stack, out = [root], []
    while stack:
        d = stack.pop()
        with os.scandir(d) as it:
            for e in sorted(it, key=lambda e: e.name):
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    out.append(Path(e.path))
    return sorted(out, key=lambda p: p.relative_to(root).as_posix().lower())


def _tiff_pixel_size_um(tf):
    """(size_um, provenance) from TIFF tags / ImageJ metadata, else (nan, 'unknown')."""
    page = tf.pages[0]
    ij = tf.imagej_metadata or {}
    unit = str(ij.get("unit", "")).lower()
    tags = page.tags
    if "XResolution" in tags:
        num, den = tags["XResolution"].value
        res = num / den if den else 0.0
        runit = tags["ResolutionUnit"].value if "ResolutionUnit" in tags else 1
        runit = int(getattr(runit, "value", runit))
        if res > 0:
            if unit in ("micron", "um", "µm", "\\u00b5m"):
                return 1.0 / res, "file_metadata:imagej_unit_micron"
            if runit == 3:  # centimetre
                return 1e4 / res, "file_metadata:tiff_resolution_cm"
            if runit == 2 and res not in (72.0, 96.0, 300.0):  # inch, non-default dpi
                return 25400.0 / res, "file_metadata:tiff_resolution_inch"
    return float("nan"), "unknown"


def read_image(path: Path):
    """Return (array, pixel_size_um, provenance). Opens read-only."""
    path = long_path(path)
    if path.suffix.lower() in (".tif", ".tiff"):
        import tifffile
        with tifffile.TiffFile(path) as tf:
            arr = tf.asarray()
            ps, prov = _tiff_pixel_size_um(tf)
        return arr, ps, prov
    from PIL import Image
    with Image.open(path) as im:
        arr = np.array(im)
    return arr, float("nan"), "unknown"


def read_mask(path: Path) -> np.ndarray:
    a = np.squeeze(read_image(path)[0])
    if a.ndim != 2:
        raise ValueError(f"mask is not 2-D: {a.shape} ({path.name})")
    return a.astype(np.int64)


# ---------------------------------------------------------------- data model
@dataclass
class CellData:
    cls: str
    cell_id: str
    raw: np.ndarray                       # GFP, float64, 512x512
    pixel_size_um: float
    pixel_size_provenance: str
    annotators: dict = field(default_factory=dict)   # name -> labels (int64)
    consensus_meet: np.ndarray | None = None          # Meet's file, labels
    preds: dict = field(default_factory=dict)        # method -> labels
    files: dict = field(default_factory=dict)        # source -> rel_path
    log: list = field(default_factory=list)          # (source, event, detail)
    refused: str = ""


def _index(data_root: Path):
    """{(class, cell_id, source, role): rel_path} for the biological round."""
    idx = {}
    lroot = long_path(data_root)
    for p in walk_sorted(lroot):
        rel = p.relative_to(lroot).as_posix()
        q = naming.parse(rel)
        if q.group != "biological" or q.kind not in ("mask", "raw_image"):
            continue
        key = (q.parsed_class, q.parsed_cell_id, q.parsed_source, q.role)
        if key in idx:
            raise RuntimeError(f"two files map to {key}: {idx[key]} and {rel}")
        idx[key] = rel
    return idx


def pycat_labels_from_fullres(full: np.ndarray, scored: np.ndarray):
    """Label the 1024 binary mask, decimate to 512. Returns (labels512, log events)."""
    from scipy import ndimage
    st = np.ones((3, 3), int) if PYCAT_LABEL_CONNECTIVITY == 8 else None
    lab, n = ndimage.label(full > 0, structure=st)
    d = PYCAT_DECIMATION
    lab512 = lab[::d, ::d]
    events = []
    if not np.array_equal(lab512 > 0, scored > 0):
        raise ValueError("decimated full-size PyCAT mask != Meet's downsampled mask")
    kept = np.unique(lab512)
    kept = kept[kept > 0]
    if len(kept) != n:
        events.append(("PyCAT", "labels_lost_on_decimation", f"{n - len(kept)} of {n}"))
    # objects that fall apart into >1 piece on the 512 grid stay ONE object
    split = 0
    for lbl, sl in enumerate(ndimage.find_objects(lab512), 1):
        if sl is not None and ndimage.label(lab512[sl] == lbl, structure=np.ones((3, 3)))[1] > 1:
            split += 1
    if split:
        events.append(("PyCAT", "objects_disconnected_by_decimation", str(split)))
    out, _, _ = _relabel_sequential(lab512)
    return out, events


def _relabel_sequential(lab):
    from skimage.segmentation import relabel_sequential
    return relabel_sequential(lab.astype(np.int64))


def load_biological(data_root: Path, classes=naming.CLASSES):
    """Load every (class, cell). Returns list[CellData], sorted."""
    idx = _index(data_root)
    cells = sorted({(k[0], k[1]) for k in idx if k[0] in classes and k[1]})
    out = []
    for cls, cid in cells:
        def rel(source, role, cls=cls, cid=cid):
            return idx.get((cls, cid, source, role))
        raw_rel = rel("unknown", "raw_gfp")
        if raw_rel is None:
            continue
        raw, ps, prov = read_image(data_root / raw_rel)
        cd = CellData(cls, cid, np.squeeze(raw).astype(np.float64), ps, prov)
        cd.files["raw_gfp"] = raw_rel
        try:
            for a in naming.ANNOTATORS:
                r = rel(a, "gt_mask")
                if r is None:
                    cd.log.append((a, "missing", "gt_mask"))
                    continue
                cd.annotators[a] = read_mask(data_root / r)
                cd.files[a] = r
            r = rel("Consensus", "consensus_mask")
            if r:
                cd.consensus_meet = read_mask(data_root / r)
                cd.files["Consensus"] = r
            for m in ("CellProfiler", "Squassh"):
                r = rel(m, "pred_mask")
                if r is None:
                    cd.log.append((m, "missing", "pred_mask"))
                    continue
                cd.preds[m] = read_mask(data_root / r)
                cd.files[m] = r
            r_s, r_f = rel("PyCAT", "pred_mask"), rel("PyCAT", "pred_mask_fullres")
            if r_s and r_f:
                lab, ev = pycat_labels_from_fullres(read_mask(data_root / r_f), read_mask(data_root / r_s))
                cd.preds["PyCAT"] = lab
                cd.files["PyCAT"] = r_s
                cd.files["PyCAT_fullres"] = r_f
                cd.log.extend(ev)
            else:
                cd.log.append(("PyCAT", "missing", "pred_mask or pred_mask_fullres"))
            shapes = {k: v.shape for k, v in {**cd.annotators, **cd.preds}.items()}
            shapes["raw"] = cd.raw.shape
            if cd.consensus_meet is not None:
                shapes["Consensus"] = cd.consensus_meet.shape
            if len(set(shapes.values())) != 1:
                raise ValueError(f"shape mismatch: {shapes}")
        except Exception as exc:  # refuse the cell, never resize
            cd.refused = f"{type(exc).__name__}: {exc}"
            cd.log.append(("cell", "refused", cd.refused))
        out.append(cd)
    return out


def verify_pairing(cells):
    """Content check that mask cell i belongs to raw field i (same idea as
    benchmarks/bio_gt_pairing.csv). For each class: z-scored raw intensity
    inside the 3-annotator union, for every raw field; the best field must be
    the mask's own. Returns rows."""
    rows = []
    by_cls = {}
    for c in cells:
        by_cls.setdefault(c.cls, []).append(c)
    for cls, cs in sorted(by_cls.items()):
        zs = {c.cell_id: (c.raw - c.raw.mean()) / (c.raw.std() or 1.0) for c in cs}
        for c in cs:
            if not c.annotators:
                continue
            m = np.any([a > 0 for a in c.annotators.values()], axis=0)
            if not m.any():
                continue
            scores = sorted(((float(z[m].mean()), fid) for fid, z in zs.items()), reverse=True)
            own = next(s for s, fid in scores if fid == c.cell_id)
            runner = next((s for s, fid in scores if fid != c.cell_id), float("nan"))
            rows.append(dict(cls=cls, cell_id=c.cell_id, best_field=scores[0][1],
                             own_score=round(own, 4), best_other_score=round(runner, 4),
                             margin=round(own - runner, 4), paired=scores[0][1] == c.cell_id))
    return rows
