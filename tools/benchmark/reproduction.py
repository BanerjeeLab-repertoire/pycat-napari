"""Phase 0.5: reproduce Meet's pixel confusion matrices and FN/FP fractions.

Meet's definitions (NB = Biological comparative-analysis-1.ipynb):
  * every mask binarised with (mask > 0)                         # NB cell 2
  * per-image sklearn confusion_matrix(true, pred), SUMMED over
    the 9 cells of a class (no ROI; whole 512x512 frame)         # NB cell 18
  * row-normalised by true class                                 # NB cell 42
  * FN fraction = FN / (TP+FP+FN), FP fraction = FP / (TP+FP+FN) # NB cell 19
  * "Small+Irregular" panel = sum of the two classes' matrices   # NB cell 36

value_meet comes from his OUTPUT TABLES, not from the slides:
  counts / normalised CM: "Biological data/in-cell Comparative Analysis-<ref>.xlsx",
                          sheet = method, cells listed in MEET_CM_CELLS
  FN / FP fractions:      "FP_and_FN_fractions.xlsx", Sheet1 rows 7-18
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

CM_TOL = 0.02     # spec: +-0.02 on normalised CM cells
FRAC_TOL = 2.0    # spec: +-2 percentage points on union fractions

MEET_XLSX = {   # reference -> file  (inspection of the folder)
    "Meet": "Biological data/in-cell Comparative Analysis-Meet.xlsx",
    "Shamli": "Biological data/in-cell Comparative Analysis-Shamli.xlsx",
    "Gable": "Biological data/in-cell Comparative Analysis-Gable.xlsx",
    "consensus": "Biological data/in-cell Comparative Analysis-concensus.xlsx",
}
MEET_SHEET = {"PyCAT": "PyCAT", "CellProfiler": "CellProfiler", "Squassh": "Squassh"}
# [[TN, FP], [FN, TP]] top-left cell of each 2x2 block (inspection; identical on every sheet)
MEET_CM_CELLS = {"small": ("C", 8), "irregular": ("H", 8), "large": ("C", 20)}
FRACTIONS_XLSX = "FP_and_FN_fractions.xlsx"
# FP_and_FN_fractions.xlsx: rows 19-21 say "Software 1 = Pycat, 2 = Cellprofiler, 3 = Squassh"
FRACTIONS_SOFTWARE = {"Software 1": "PyCAT", "Software 2": "CellProfiler", "Software 3": "Squassh"}
FRACTIONS_ANNOTATOR = {"Meet": "Meet", "Shamli": "Shamli", "Gable": "Gable", "Concensus": "consensus"}
FRACTIONS_COLS = {"small": ("J", "K"), "large": ("L", "M"), "irregular": ("N", "O")}


def pixel_cm(truth, pred):
    t, p = truth.ravel() > 0, pred.ravel() > 0
    return np.array([[np.sum(~t & ~p), np.sum(~t & p)], [np.sum(t & ~p), np.sum(t & p)]], np.int64)


def cm_metrics(cm):
    (tn, fp), (fn, tp) = cm
    union = tp + fp + fn
    norm = cm / cm.sum(axis=1, keepdims=True)
    return {
        "cm_count_tn": tn, "cm_count_fp": fp, "cm_count_fn": fn, "cm_count_tp": tp,
        "cm_norm_bg_bg": norm[0, 0], "cm_norm_bg_obj": norm[0, 1],
        "cm_norm_obj_bg": norm[1, 0], "cm_norm_obj_obj": norm[1, 1],
        "fn_frac_union_pct": 100.0 * fn / union if union else np.nan,
        "fp_frac_union_pct": 100.0 * fp / union if union else np.nan,
    }


def _col(c, k):
    return chr(ord(c) + k)


def read_meet_tables(data_root: Path):
    """{(metric, class, reference, source): (value, provenance)}"""
    import openpyxl
    from loaders import long_path
    out = {}
    for ref, rel in MEET_XLSX.items():
        wb = openpyxl.load_workbook(long_path(data_root / rel), read_only=True, data_only=True)
        for method, sheet in MEET_SHEET.items():
            ws = wb[sheet]
            grid = {}
            for row in ws.iter_rows(min_row=1, max_row=31):
                for c in row:
                    if getattr(c, "value", None) is not None:
                        grid[c.coordinate] = c.value
            blocks = {cls: (col, r) for cls, (col, r) in MEET_CM_CELLS.items()}
            # Small+Irregular total block: the 2nd "Background" label in row 29
            bg = sorted((k for k, v in grid.items() if k.endswith("29") and k[:-2].isalpha()
                         and str(v).strip() == "Background"), key=lambda k: k[:-2])
            if len(bg) >= 2:
                blocks["small+irregular"] = (_col(bg[1][:-2], 1), 29)
            for cls, (col, r) in blocks.items():
                cells = [f"{col}{r}", f"{_col(col, 1)}{r}", f"{col}{r + 1}", f"{_col(col, 1)}{r + 1}"]
                vals = [grid.get(x) for x in cells]
                if any(not isinstance(v, (int, float)) for v in vals):
                    continue
                cm = np.array(vals, dtype=np.int64).reshape(2, 2)
                prov = f"meet_xlsx:{Path(rel).name}!{sheet}!{cells[0]}:{cells[3]}"
                for k, v in cm_metrics(cm).items():
                    if k.startswith("cm_"):
                        out[(k, cls, ref, method)] = (float(v), prov)
        wb.close()
    wb = openpyxl.load_workbook(long_path(data_root / FRACTIONS_XLSX), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    grid = {c.coordinate: c.value for row in ws.iter_rows(min_row=1, max_row=21) for c in row
            if getattr(c, "value", None) is not None}
    ann = None
    for r in range(7, 19):
        if grid.get(f"H{r}"):
            ann = FRACTIONS_ANNOTATOR.get(str(grid[f"H{r}"]).strip())
        sw = FRACTIONS_SOFTWARE.get(str(grid.get(f"I{r}", "")).strip())
        if ann is None or sw is None:
            continue
        for cls, (cfn, cfp) in FRACTIONS_COLS.items():
            for metric, col in (("fn_frac_union_pct", cfn), ("fp_frac_union_pct", cfp)):
                v = grid.get(f"{col}{r}")
                if isinstance(v, (int, float)):
                    out[(metric, cls, ann, sw)] = (float(v), f"meet_xlsx:{FRACTIONS_XLSX}!Sheet1!{col}{r}")
    wb.close()
    return out


def our_cms(cells):
    """{(class, reference, method): pooled CM}, reference in annotators + 'consensus' (Meet's file)."""
    acc = {}
    for c in cells:
        if c.refused:
            continue
        refs = dict(c.annotators)
        if c.consensus_meet is not None:
            refs["consensus"] = c.consensus_meet
        for ref, truth in refs.items():
            for m, pred in c.preds.items():
                cm = pixel_cm(truth, pred)
                for cls in (c.cls, "small+irregular") if c.cls in ("small", "irregular") else (c.cls,):
                    acc[(cls, ref, m)] = acc.get((cls, ref, m), 0) + cm
    return acc


def reproduction_rows(cells, data_root: Path):
    meet = read_meet_tables(data_root)
    ours = our_cms(cells)
    rows = []
    for (cls, ref, m), cm in sorted(ours.items()):
        for metric, v in cm_metrics(cm).items():
            mv, prov = meet.get((metric, cls, ref, m), (np.nan, ""))
            if metric.startswith("cm_count"):
                tol = 0.0
            elif metric.startswith("cm_norm"):
                tol = CM_TOL
            else:
                tol = FRAC_TOL
            diff = abs(float(v) - mv) if mv == mv else np.nan
            rows.append(dict(metric=metric, **{"class": cls}, reference=ref, source=m,
                             value_ours=float(v), value_meet=mv, abs_diff=diff, tolerance=tol,
                             within_tolerance=(bool(diff <= tol + 1e-9) if diff == diff else None),
                             value_meet_source=prov))
    return rows
