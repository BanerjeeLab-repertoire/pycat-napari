"""tools/benchmark derived sheets + writer determinism."""
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytestmark = pytest.mark.base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "benchmark"))
import derived  # noqa: E402
import matching  # noqa: E402
import writer  # noqa: E402


def _matches(gt, pred, cell="01"):
    pr = matching.PairResult(gt, pred, pixel_size_um=0.1)
    rows, _ = pr.rows("iou", 0.5)
    base = dict(dataset="t", cell_id=cell, **{"class": "large"}, reference="consensus", source="PyCAT",
                source_type="method", match_rule="iou", match_param=0.5, match_param_unit="iou", tau=0.5)
    return pd.DataFrame([{**base, **r} for r in rows])


def test_detection_summary_keeps_zero_gt_rows_and_counts_fp():
    gt = np.zeros((20, 20), np.int64)
    pred = gt.copy()
    pred[2:6, 2:6] = 1
    det = derived.detection_summary(_matches(gt, pred))
    row = det.iloc[0]
    assert row.n_gt == 0 and row.fp == 1 and np.isnan(row.precision) and np.isnan(row.recall)


def test_detection_summary_split_counted_with_tp():
    gt = np.zeros((20, 40), np.int64)
    gt[5:15, 5:25] = 1
    pred = np.zeros_like(gt)
    pred[5:15, 5:20] = 1          # 75% of the object -> TP at 0.5
    pred[5:15, 21:25] = 2         # fragment -> split
    det = derived.detection_summary(_matches(gt, pred))
    r = det.iloc[0]
    assert (r.tp, r.splits, r.n_split_member, r.n_spurious) == (1, 1, 1, 0)


def test_xlsx_is_byte_identical_across_writes(tmp_path):
    df = pd.DataFrame({"a": [1, 2, np.nan], "b": ["x", "y", "z"]})
    hashes = []
    for i in range(2):
        p = tmp_path / f"b{i}.xlsx"
        writer.write_xlsx({"s": df, "t": df}, p)
        hashes.append(hashlib.sha256(p.read_bytes()).hexdigest())
    assert hashes[0] == hashes[1]
