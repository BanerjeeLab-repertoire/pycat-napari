"""benchmark.xlsx -> figures/<name>.svg, each with a standalone script

    python tools/benchmark/figures.py <run>/benchmark.xlsx

Reads the spreadsheet only (its csv/ mirror when present — the same sheets,
faster to read, authoritative past the xlsx row limit). No images, no
re-segmentation. For every figure it writes three files:

  figures/<name>_source.csv   the exact rows the figure draws
  figures/<name>.py           standalone matplotlib script: reads the csv next
                              to it, writes the svg. Nothing from the repo is
                              imported, so it can be edited and rerun anywhere.
  figures/<name>.svg          made by RUNNING that script, so the script is
                              known to reproduce the figure
  figures/<name>.pdf          the same figure as PDF (editable text)

Comparison design (F1-F5): methods are scored against each expert pair (both
experts marked it) and against the majority of all three experts (>= 2 of 3
marked it). The third expert, scored against each pair, is the human control
("Expert"): it shares its reference with the method bars beside it. The two
references are different tests -- the pair references hold fewer, smaller
objects, and no expert is independent of the majority -- so each gets its own
row of panels (A pairs, B majority) and they never share an axis.
"""
from __future__ import annotations

import inspect
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import figure_draw  # noqa: E402
import figure_style  # noqa: E402
from writer import read_sheets  # noqa: E402

HEADLINE_TAU = figure_style.HEADLINE_TAU
PAIR_PREFIX = "pair_"
SYNTHETIC_REF = "synthetic_gt"


# ------------------------------------------------------------------ source tables
def _iou_headline(df):
    return df[(df.match_rule == "iou") & np.isclose(df.match_param.astype(float), HEADLINE_TAU)]


def _grouped(df):
    """Rows vs the 3-expert consensus or an expert pair, with who + ref_set columns."""
    ref = df.reference.astype(str)
    d = df[ref.eq("consensus") | ref.str.startswith(PAIR_PREFIX)].copy()
    d.insert(0, "ref_set", np.where(d.reference.astype(str).eq("consensus"), "all3", "pairs"))
    d.insert(1, "who", np.where(d.source_type == "annotator", "Expert", d.source))
    return d


def _synthetic(df):
    """Rows vs the known synthetic ground truth (methods only), with who + ref_set columns."""
    d = df[df.reference.astype(str).eq(SYNTHETIC_REF) & df.source_type.eq("method")].copy()
    d.insert(0, "ref_set", "gt")
    d.insert(1, "who", d.source)
    return d


def _bio_or_syn(rows, synthetic):
    """``_grouped`` (bio: expert pairs + 3-expert majority) or ``_synthetic``; None when there are no rows."""
    d = _synthetic(rows) if synthetic else _grouped(rows)
    return None if d.empty else d


def src_f1(S, synthetic=False):
    d = _bio_or_syn(S["detection_summary"], synthetic)
    return None if d is None else _iou_headline(d)


def src_boundary(S, synthetic=False):
    d = _bio_or_syn(S["boundary_quality"], synthetic)
    return None if d is None else _iou_headline(d)


def src_f3(S, synthetic=False):
    t = _bio_or_syn(S["tau_sweep"], synthetic)
    return None if t is None else t[t.match_rule == "iou"]


def src_f5(S, synthetic=False):
    return _bio_or_syn(S["counts_per_cell"], synthetic)


def src_f6(S, synthetic=False):
    ref = SYNTHETIC_REF if synthetic else "consensus"
    sd = S["size_distribution"]
    sd = sd[(sd.reference == ref) & (sd.source_type == "method")].copy()
    if sd.empty:
        return None
    summ = S["size_distribution_summary"]
    ks = summ[(summ.reference == ref) & (summ.side == "gt")][["dataset", "class", "source", "ks_stat"]]
    sd = sd.merge(ks, on=["dataset", "class", "source"], how="left", validate="m:1")
    sd.insert(0, "who", sd.source)
    return sd


def _syn(src):
    return lambda S: src(S, synthetic=True)


def _has_rows(df):
    return not df.drop(columns=["note", "dataset"], errors="ignore").dropna(how="all").empty


def src_f7(S):
    cnr, size = S["sensitivity_cnr"], S["sensitivity_size"]
    if not (_has_rows(cnr) and _has_rows(size)):
        return None
    parts = []
    for panel, df, lo, hi in (("cnr", cnr, "cnr_bin_lo", "cnr_bin_hi"),
                              ("size", size, "area_um2_bin_lo", "area_um2_bin_hi")):
        d = _iou_headline(df).rename(columns={lo: "bin_lo", hi: "bin_hi"})
        parts.append(d.assign(panel=panel))
    return pd.concat(parts, ignore_index=True)


def src_f8(S):
    sp = S["synthetic_spurious"]
    if not _has_rows(sp):
        return None
    return sp[(sp.cell_kind == "cell") & (sp.n_gt_objects == 0)]


def src_f9(S):
    d = _iou_headline(S["consensus_sensitivity"]).copy()
    d.insert(0, "who", d.source)
    return d


# Biological figures first (F01-F07: expert annotations), then synthetic (F08-F15: known ground truth).
# The two datasets are never drawn in one figure. The consensus-rule figure has no synthetic analogue:
# with known ground truth there are no expert masks to combine.
FIGURES = [  # (name, source builder, draw function, one-line description)
    ("F01_bio_error_taxonomy", src_f1, figure_draw.draw_f1,
     "biological: errors per GT object: missed / spurious / split / merge"),
    ("F02_bio_matched_iou", src_boundary, figure_draw.draw_f2, "biological: IoU of matched pairs"),
    ("F03_bio_tau_sweep", src_f3, figure_draw.draw_f3, "biological: F1 across IoU thresholds"),
    ("F04_bio_boundary_bias", src_boundary, figure_draw.draw_f4, "biological: area bias of matched pairs"),
    ("F05_bio_count_agreement", src_f5, figure_draw.draw_f5, "biological: Bland-Altman of object counts per cell"),
    ("F06_bio_size_distribution", src_f6, figure_draw.draw_f6,
     "biological: object size quantile-quantile vs 3-expert majority"),
    ("F07_bio_consensus_sensitivity", src_f9, figure_draw.draw_f9, "biological: F1 under three consensus rules"),
    ("F08_syn_error_taxonomy", _syn(src_f1), figure_draw.draw_f1,
     "synthetic: errors per true object: missed / spurious / split / merge"),
    ("F09_syn_matched_iou", _syn(src_boundary), figure_draw.draw_f2, "synthetic: IoU of matched pairs"),
    ("F10_syn_tau_sweep", _syn(src_f3), figure_draw.draw_f3, "synthetic: F1 across IoU thresholds"),
    ("F11_syn_boundary_bias", _syn(src_boundary), figure_draw.draw_f4, "synthetic: area bias of matched pairs"),
    ("F12_syn_count_agreement", _syn(src_f5), figure_draw.draw_f5,
     "synthetic: Bland-Altman of object counts per cell"),
    ("F13_syn_size_distribution", _syn(src_f6), figure_draw.draw_f6,
     "synthetic: object size quantile-quantile vs the true objects"),
    ("F14_syn_detection_sensitivity", src_f7, figure_draw.draw_f7, "synthetic: detection vs CNR and size"),
    ("F15_syn_spurious_empty_cells", src_f8, figure_draw.draw_f8, "synthetic: detections in condensate-free cells"),
]


# ------------------------------------------------------------------ scripts
def _style_source():
    return inspect.getsource(figure_style).rstrip() + "\n"


def script_text(name, draw, title, xlsx):
    fn = inspect.getsource(draw)
    fn = fn.replace(f"def {draw.__name__}(", "def draw(", 1)
    return (
        f'"""{name}: {title}\n\n'
        f"Standalone: reads {name}_source.csv next to this file and writes {name}.svg.\n"
        f"Generated by tools/benchmark/figures.py from {xlsx.parent.name}/{xlsx.name}; edit freely.\n"
        '"""\n'
        + _style_source() + "\n\n" + fn.rstrip() + "\n\n\n"
        + 'if __name__ == "__main__":\n'
        + "    here = Path(__file__).resolve().parent\n"
        + f'    draw(pd.read_csv(here / "{name}_source.csv"), here / "{name}.svg")\n'
    )


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        raise SystemExit("usage: figures.py <benchmark.xlsx>")
    xlsx = Path(argv[0]).resolve()
    S = read_sheets(xlsx)
    out = xlsx.parent / "figures"
    out.mkdir(exist_ok=True)
    failed = []
    for name, src, draw, title in FIGURES:
        rows = src(S)
        if rows is None or rows.empty:
            print(f"  {name}: skipped — no rows (synthetic sheets empty?)")
            continue
        rows.to_csv(out / f"{name}_source.csv", index=False, lineterminator="\n")
        script = out / f"{name}.py"
        script.write_text(script_text(name, draw, title, xlsx), encoding="utf-8")
        r = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True)
        if r.returncode or not (out / f"{name}.svg").exists():
            failed.append(name)
            print(f"  {name}: SCRIPT FAILED\n{r.stderr[-2000:]}")
        else:
            print(f"  {name}: {len(rows)} source rows")
    print(f"figures -> {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
