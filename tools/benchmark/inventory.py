"""Phase 0 inventory: one row per file under the data root, read-only."""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
from collections import Counter, defaultdict
from pathlib import Path

import naming
import numpy as np
from loaders import long_path, read_image, walk_sorted

INVENTORY_COLUMNS = [
    "path", "rel_path", "ext", "bytes", "mtime", "group", "kind", "role",
    "parsed_cell_id", "parsed_class", "parsed_source", "parse_confidence",
    "scored_by_meet", "shape", "dtype", "n_labels", "n_components_8conn",
    "labels_fused_if_binarized", "is_binary", "unique_values_head",
    "pixel_size_um", "pixel_size_provenance", "sha256", "read_error",
]


# ---------------------------------------------------------------- filesystem

def sha256_head(path: Path, head=1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read(head))
    h.update(str(path.stat().st_size).encode())
    return h.hexdigest()


# ---------------------------------------------------------------- image read


def mask_stats(arr):
    from scipy import ndimage
    a = np.squeeze(arr)
    u = np.unique(a)
    # Binary = one foreground value. Seen in the data: {0,1}, {0,128}, {0,255}.
    is_bin = bool(a.dtype == bool or len(u[u != 0]) <= 1)
    n_labels = int(len(u) - (1 if 0 in u else 0))
    n_comp = ""
    fused = ""
    if a.ndim == 2:
        _, n_comp = ndimage.label(a > 0, structure=np.ones((3, 3), int))
        if not is_bin:
            fused = n_labels - int(n_comp)
    head = " ".join(str(v) for v in u[:6].tolist()) + (" ..." if len(u) > 6 else "")
    return is_bin, n_labels, n_comp, fused, head


# ---------------------------------------------------------------- inventory

def build_inventory(data_root: Path):
    rows = []
    lroot = long_path(data_root)
    for path in walk_sorted(lroot):
        rel = path.relative_to(lroot).as_posix()
        st = path.stat()
        p = naming.parse(rel)
        row = dict.fromkeys(INVENTORY_COLUMNS, "")
        row.update(
            path=str(data_root / rel), rel_path=rel, ext=path.suffix.lower(), bytes=st.st_size,
            mtime=_dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            group=p.group, kind=p.kind, role=p.role, parsed_cell_id=p.parsed_cell_id,
            parsed_class=p.parsed_class, parsed_source=p.parsed_source,
            parse_confidence=p.parse_confidence, scored_by_meet=p.scored_by_meet,
            sha256=sha256_head(path), pixel_size_um=float("nan"),
        )
        if row["ext"] in (".tif", ".tiff", ".png") and p.kind in ("mask", "raw_image", "analysis_output"):
            try:
                arr, ps, prov = read_image(path)
                row.update(shape="x".join(map(str, arr.shape)), dtype=str(arr.dtype),
                           pixel_size_um=ps, pixel_size_provenance=prov)
                if p.kind == "mask":
                    b, nl, nc, fu, head = mask_stats(arr)
                    row.update(is_binary=b, n_labels=nl, n_components_8conn=nc,
                               labels_fused_if_binarized=fu, unique_values_head=head)
            except Exception as exc:  # recorded, never silently dropped
                row["read_error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
    return rows


def write_csv(rows, path: Path, columns):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def summarize(rows) -> str:
    L = []
    L.append(f"files: {len(rows)}")
    L.append("kind: " + ", ".join(f"{k}={v}" for k, v in sorted(Counter(r['kind'] for r in rows).items())))
    L.append("parse_confidence: " + ", ".join(
        f"{k}={v}" for k, v in sorted(Counter(r['parse_confidence'] for r in rows).items())))
    errs = [r for r in rows if r["read_error"]]
    L.append(f"read errors: {len(errs)}")
    for r in errs:
        L.append(f"  {r['rel_path']}: {r['read_error']}")
    unk = [r for r in rows if r["kind"] == "unknown" or r["parse_confidence"] == "failed"]
    L.append(f"unclassified: {len(unk)}")
    for r in unk:
        L.append(f"  {r['rel_path']}")

    masks = [r for r in rows if r["kind"] == "mask"]
    for group in ("biological", "synthetic_in_cellulo"):
        gm = [r for r in masks if r["group"] == group]
        if not gm:
            continue
        L.append("")
        L.append(f"== {group}: masks by (role, source, class): n files | binary | labelled | sum labels fused if binarized | shapes")
        agg = defaultdict(list)
        for r in gm:
            agg[(r["role"], r["parsed_source"], r["parsed_class"])].append(r)
        for k in sorted(agg):
            rs = agg[k]
            nb = sum(1 for r in rs if r["is_binary"] is True)
            fused = sum(int(r["labels_fused_if_binarized"] or 0) for r in rs)
            shapes = ",".join(sorted({r["shape"] for r in rs}))
            L.append(f"  {k[0]:<24} {k[1]:<12} {k[2]:<9} n={len(rs):<3} binary={nb:<3} labelled={len(rs)-nb:<3} fused={fused:<4} {shapes}")

        # completeness grid: cell x source for the files Meet scores (bio) / pred+GT (synth)
        roles = ("gt_mask", "consensus_mask", "pred_mask") if group == "biological" else ("synthetic_gt", "pred_mask")
        grid = defaultdict(set)
        srcs = set()
        for r in gm:
            if r["role"] in roles and r["parsed_cell_id"]:
                grid[(r["parsed_class"], r["parsed_cell_id"])].add(r["parsed_source"])
                srcs.add(r["parsed_source"])
        srcs = sorted(srcs)
        L.append("")
        L.append(f"== {group}: completeness grid (cell x source), roles {roles}")
        L.append("  class     cell " + " ".join(f"{s[:8]:>8}" for s in srcs))
        for (cls, cid) in sorted(grid):
            L.append(f"  {cls:<9} {cid:>4} " + " ".join(f"{'x' if s in grid[(cls, cid)] else '-':>8}" for s in srcs))

    ps = Counter((r["pixel_size_provenance"] or "n/a", "" if r["pixel_size_um"] != r["pixel_size_um"] else round(float(r["pixel_size_um"]), 5))
                 for r in rows if r["shape"])
    L.append("")
    L.append("pixel size (provenance, value): " + "; ".join(f"{k}={v}" for k, v in sorted(ps.items(), key=str)))
    return "\n".join(L)
