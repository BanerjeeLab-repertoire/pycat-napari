"""Derived sheets: pure functions of `matches` (and the objects tables for
intensities). If a derived sheet ever disagrees with `matches`, `matches` wins.
"""
from __future__ import annotations

import matching
import numpy as np
import pandas as pd
from scipy import stats

KEYS = ["dataset", "cell_id", "class", "reference", "source", "source_type"]
SETTING = ["match_rule", "match_param", "match_param_unit", "tau"]


def _is_headline(df):
    return (((df.match_rule == "iou") & np.isclose(df.match_param, matching.HEADLINE_TAU))
            | ((df.match_rule == "centroid") & np.isclose(df.match_param, matching.HEADLINE_CENTROID_UM)))


def _counts(g):
    gt = g[g.gt_label.notna()]
    pr = g[g.pred_label.notna()]
    n_gt, n_pred = len(gt), len(pr)
    tp = int((g.match_type == "TP").sum())
    d = matching.detection_counts(n_gt, n_pred, tp)
    sq = g.loc[g.match_type == "TP", "iou"].mean() if tp else np.nan
    f1 = d["f1"]
    return pd.Series(dict(
        n_gt=n_gt, n_pred=n_pred, tp=tp, fp=d["fp"], fn=d["fn"],
        splits=int((gt.n_pred_covering_gt >= 2).sum()),
        merges=int((pr.n_gt_covered_by_pred >= 2).sum()),
        n_missed=int((g.match_type == "missed").sum()),
        n_spurious=int((g.match_type == "spurious").sum()),
        n_split_member=int((g.match_type == "split_member").sum()),
        n_merge_member=int((g.match_type == "merge_member").sum()),
        precision=d["precision"], recall=d["recall"], f1=f1,
        preds_per_gt=n_pred / n_gt if n_gt else np.nan,
        sq_mean_iou=sq, pq=(sq * f1 if tp else (0.0 if f1 == f1 else np.nan)),
    ))


def detection_summary(matches):
    g = matches.groupby(KEYS + SETTING, dropna=False, sort=True)
    return g.apply(_counts, include_groups=False).reset_index()


def tau_sweep(det, complete_cells):
    """Pooled (cell_id='pooled', counts summed over cells) + per-cell rows.
    Pooled rows use only cells in complete_cells[(class, reference)]."""
    keys = ["dataset", "class", "reference", "source", "source_type"] + SETTING
    per_cell = det[keys + ["cell_id", "n_gt", "n_pred", "tp", "precision", "recall", "f1"]].copy()
    rows = []
    for k, g in det.groupby(keys, dropna=False, sort=True):
        kk = dict(zip(keys, k, strict=True))
        ok = complete_cells.get((kk["class"], kk["reference"]), set())
        g = g[g.cell_id.isin(ok)]
        n_gt, n_pred, tp = int(g.n_gt.sum()), int(g.n_pred.sum()), int(g.tp.sum())
        d = matching.detection_counts(n_gt, n_pred, tp)
        rows.append({**kk, "cell_id": "pooled", "n_gt": n_gt, "n_pred": n_pred, "tp": tp,
                     "precision": d["precision"], "recall": d["recall"], "f1": d["f1"],
                     "n_cells": len(g)})
    pooled = pd.DataFrame(rows)
    per_cell["n_cells"] = 1
    return pd.concat([pooled, per_cell], ignore_index=True).sort_values(
        keys + ["cell_id"], kind="mergesort").reset_index(drop=True)


def boundary_quality(matches):
    tp = matches[(matches.match_type == "TP") & _is_headline(matches)]
    cols = KEYS + SETTING + ["gt_label", "pred_label", "iou", "log2_area_ratio",
                             "hausdorff_px", "mean_boundary_dist_px"]
    return tp[cols].reset_index(drop=True)


def boundary_quality_summary(bq):
    keys = ["dataset", "class", "reference", "source", "source_type"] + SETTING
    rows = []
    for k, g in bq.groupby(keys, dropna=False, sort=True):
        for metric in ("iou", "log2_area_ratio", "hausdorff_px", "mean_boundary_dist_px"):
            v = g[metric].dropna()
            rows.append({**dict(zip(keys, k, strict=True)), "metric": metric, "n": len(v),
                         "median": v.median() if len(v) else np.nan,
                         "q25": v.quantile(0.25) if len(v) else np.nan,
                         "q75": v.quantile(0.75) if len(v) else np.nan,
                         "iqr": (v.quantile(0.75) - v.quantile(0.25)) if len(v) else np.nan})
    return pd.DataFrame(rows)


def counts_per_cell(matches):
    m = matches[(matches.match_rule == "iou") & np.isclose(matches.match_param, matching.HEADLINE_TAU)]
    g = m.groupby(KEYS, sort=True)
    df = pd.DataFrame({"n_gt": g.gt_label.count(), "n_pred": g.pred_label.count()}).reset_index()
    df["diff"] = df.n_pred - df.n_gt
    df["mean"] = (df.n_pred + df.n_gt) / 2
    df["pct_diff"] = np.where(df["mean"] > 0, 100 * df["diff"] / df["mean"].where(df["mean"] > 0), np.nan)
    return df


def size_distribution(matches, pixel_size_um):
    m = matches[(matches.match_rule == "iou") & np.isclose(matches.match_param, matching.HEADLINE_TAU)].copy()
    a2 = pixel_size_um ** 2
    m["area_gt_um2"] = m.area_gt_px * a2
    m["area_pred_um2"] = m.area_pred_px * a2
    return m[KEYS + SETTING + ["gt_label", "pred_label", "match_type", "area_gt_px", "area_pred_px",
                               "area_gt_um2", "area_pred_um2"]].reset_index(drop=True)


def size_distribution_summary(sd):
    """Per (class, reference, source): distribution of ALL GT and ALL predicted
    areas (every object appears once at the headline setting), KS between them."""
    keys = ["dataset", "class", "reference", "source", "source_type"]
    rows = []
    for k, g in sd.groupby(keys, sort=True):
        unit = "um2" if g.area_gt_um2.notna().any() or g.area_pred_um2.notna().any() else "px"
        gt = g[f"area_gt_{unit}"].dropna().to_numpy()
        pr = g[f"area_pred_{unit}"].dropna().to_numpy()
        ks = stats.ks_2samp(gt, pr) if len(gt) and len(pr) else None
        for side, v in (("gt", gt), ("pred", pr)):
            q = np.percentile(v, [10, 25, 50, 75, 90]) if len(v) else [np.nan] * 5
            rows.append({**dict(zip(keys, k, strict=True)), "side": side, "area_unit": unit, "n": len(v),
                         "mean": v.mean() if len(v) else np.nan, "median": q[2],
                         "p10": q[0], "p25": q[1], "p75": q[3], "p90": q[4],
                         "ks_stat": ks.statistic if ks else np.nan, "ks_p": ks.pvalue if ks else np.nan})
    return pd.DataFrame(rows)


def object_measurements(matches, objects_gt, objects_pred):
    tp = matches[(matches.match_type == "TP") & _is_headline(matches)]
    og = objects_gt[["dataset", "cell_id", "class", "reference", "gt_label", "mean_intensity", "bg_mean_local"]] \
        .rename(columns={"mean_intensity": "mean_intensity_gt", "bg_mean_local": "bg_mean_local_gt"})
    op = objects_pred[["dataset", "cell_id", "class", "source", "pred_label", "mean_intensity", "bg_mean_local"]] \
        .rename(columns={"mean_intensity": "mean_intensity_pred", "bg_mean_local": "bg_mean_local_pred"})
    df = tp[KEYS + SETTING + ["gt_label", "pred_label"]] \
        .merge(og, on=["dataset", "cell_id", "class", "reference", "gt_label"], how="left") \
        .merge(op, on=["dataset", "cell_id", "class", "source", "pred_label"], how="left")
    df["partition_coeff_local_gt"] = df.mean_intensity_gt / df.bg_mean_local_gt
    df["partition_coeff_local_pred"] = df.mean_intensity_pred / df.bg_mean_local_pred
    df["log2_intensity_ratio"] = np.log2(df.mean_intensity_pred / df.mean_intensity_gt)
    return df


CONSENSUS_RULES = {"consensus": "majority", "consensus_union": "union", "consensus_staple": "staple"}


def consensus_sensitivity(det):
    d = det[det.reference.isin(list(CONSENSUS_RULES)) & _is_headline(det)].copy()
    d.insert(d.columns.get_loc("reference") + 1, "consensus_rule", d.reference.map(CONSENSUS_RULES))
    return d.reset_index(drop=True)

