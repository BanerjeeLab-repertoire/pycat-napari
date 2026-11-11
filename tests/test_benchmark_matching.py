"""tools/benchmark matching core (spec: docs/audits/PyCAT_Benchmark_Spreadsheet_Spec.md).

The four synthetic cases from the spec — perfect, every object split in two,
30% missed, boundaries 1 px tight — must give F1 = 1.00 / 0.00 / 0.82 / 1.00
and splits = 0 / 30 / 0 / 0. If they do not, the matcher is wrong.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

pytestmark = pytest.mark.base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "benchmark"))
import matching  # noqa: E402

R = 8


def _discs(n=30, r=R, spacing=30):
    side = int(np.ceil(np.sqrt(n)))
    lab = np.zeros((side * spacing + spacing, side * spacing + spacing), np.int64)
    yy, xx = np.mgrid[: lab.shape[0], : lab.shape[1]]
    centres = []
    for i in range(n):
        cy, cx = spacing + (i // side) * spacing, spacing + (i % side) * spacing
        lab[(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = i + 1
        centres.append((cy, cx))
    return lab, centres


def _f1_splits(gt, pred, tau=0.5):
    pr = matching.PairResult(gt, pred)
    rows, tp = pr.rows("iou", tau)
    d = matching.detection_counts(pr.ng, pr.np_, tp)
    return d["f1"], pr.splits, pr, rows


def test_perfect():
    gt, _ = _discs()
    f1, splits, *_ = _f1_splits(gt, gt.copy())
    assert f1 == pytest.approx(1.0) and splits == 0


def test_every_object_split_in_two():
    gt, centres = _discs()
    pred = np.zeros_like(gt)
    nxt = 1
    for i, (_cy, cx) in enumerate(centres, 1):
        obj = gt == i
        left, right = obj.copy(), obj.copy()
        left[:, cx:] = False             # the centre column is the cut
        right[:, : cx + 1] = False
        pred[left], pred[right] = nxt, nxt + 1
        nxt += 2
    f1, splits, pr, rows = _f1_splits(gt, pred)
    assert round(f1, 2) == 0.00
    assert splits == 30
    # the halves are reported as split members, not as spurious detections
    types = {r["match_type"] for r in rows if np.isnan(r["gt_label"])}
    assert types == {"split_member"}


def test_misses_30_percent():
    gt, _ = _discs()
    pred = gt.copy()
    pred[np.isin(pred, np.arange(1, 10))] = 0     # drop 9 of 30
    f1, splits, *_ = _f1_splits(gt, pred)
    assert round(f1, 2) == 0.82 and splits == 0


def test_boundaries_one_pixel_tight():
    from scipy import ndimage
    gt, _ = _discs()
    pred = np.zeros_like(gt)
    for i in range(1, 31):
        pred[ndimage.binary_erosion(gt == i)] = i
    f1, splits, *_ = _f1_splits(gt, pred)
    assert f1 == pytest.approx(1.0) and splits == 0


def test_merge_is_counted_from_overlap_graph():
    gt = np.zeros((20, 40), np.int64)
    gt[5:15, 5:15], gt[5:15, 16:26] = 1, 2
    pred = np.zeros_like(gt)
    pred[5:15, 5:26] = 1
    pr = matching.PairResult(gt, pred)
    rows, tp = pr.rows("iou", 0.1)
    assert pr.merges == 1 and pr.splits == 0
    assert sorted(r["match_type"] for r in rows) == ["TP", "merge_member"]


def test_label_zero_is_never_an_object_and_ids_are_preserved():
    gt = np.zeros((10, 10), np.int64)
    gt[2:5, 2:5] = 7                      # non-compact label id
    pr = matching.PairResult(gt, gt.copy())
    assert pr.ng == 1 and pr.np_ == 1
    rows, tp = pr.rows("iou", 0.5)
    assert tp == 1 and rows[0]["gt_label"] == 7 and rows[0]["pred_label"] == 7


def test_zero_gt_objects_counts_false_positives():
    gt = np.zeros((10, 10), np.int64)
    pred = gt.copy()
    pred[1:3, 1:3] = 1
    pr = matching.PairResult(gt, pred)
    rows, tp = pr.rows("iou", 0.5)
    d = matching.detection_counts(pr.ng, pr.np_, tp)
    assert d["fp"] == 1 and np.isnan(d["precision"]) and np.isnan(d["recall"])
    assert [r["match_type"] for r in rows] == ["spurious"]


def test_zero_predictions():
    gt = np.zeros((10, 10), np.int64)
    gt[1:3, 1:3] = 1
    pr = matching.PairResult(gt, np.zeros_like(gt))
    rows, tp = pr.rows("iou", 0.5)
    d = matching.detection_counts(pr.ng, pr.np_, tp)
    assert d["recall"] == 0 and np.isnan(d["precision"]) and d["f1"] == 0


def test_hungarian_beats_greedy_at_low_tau():
    # GT a overlaps pred x strongly and pred y weakly; GT b overlaps only x.
    # Greedy takes (a, x) and leaves b unmatched; optimal pairs (a, y) and (b, x).
    iou = np.array([[0.6, 0.15], [0.5, 0.0]])
    r, c = matching.match_one_to_one(iou, 0.1)
    assert len(r) == 2


def test_centroid_match_rescues_small_puncta():
    # r = 2 disc vs the same disc shifted 1 px: IoU < 0.5 but centroids 1 px apart
    yy, xx = np.mgrid[:20, :20]
    gt = ((yy - 10) ** 2 + (xx - 10) ** 2 <= 4).astype(np.int64)
    pred = ((yy - 10) ** 2 + (xx - 11) ** 2 <= 4).astype(np.int64)
    pr = matching.PairResult(gt, pred, pixel_size_um=0.1)
    assert pr.rows("iou", 0.5)[1] == 0
    assert pr.rows("centroid", 0.5)[1] == 1      # 0.5 µm = 5 px tolerance


def test_split_merge_independent_of_assignment():
    gt, centres = _discs(n=4)
    pred = gt.copy()
    cy, cx = centres[0]
    pred[(gt == 1) & (np.arange(gt.shape[1])[None, :] > cx)] = 99   # split object 1 unevenly
    pr = matching.PairResult(gt, pred)
    _, tp = pr.rows("iou", 0.5)
    assert tp == 4 and pr.splits == 1           # TP AND a split: both recorded
