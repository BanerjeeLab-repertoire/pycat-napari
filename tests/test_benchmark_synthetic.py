"""tools/benchmark synthetic generator, synthetic sheets, and the expert-pair references."""
import sys
from pathlib import Path

import numpy as np
import pytest
from skimage.measure import label

pytestmark = pytest.mark.base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "benchmark"))
import consensus  # noqa: E402
import synthetic  # noqa: E402
import synthetic_eval  # noqa: E402


def _two_cells():
    cells = np.zeros(synthetic.SHAPE, np.uint16)
    cells[100:400, 100:400] = 1
    cells[500:800, 500:800] = 2
    return cells


@pytest.mark.parametrize("cls", ["small", "large", "irregular"])
def test_generated_objects_are_separate_instances_inside_cells(cls):
    cells = _two_cells()
    gt, obj_img, rows, free = synthetic.generate_image(cls, cells, np.random.default_rng(1))
    ids = np.unique(gt)[1:]
    assert len(ids) == len(rows) > 0
    # one connected component per label, and no two labels touch (GAP_PX gap)
    assert label(gt > 0, connectivity=2).max() == len(ids)
    assert np.all(cells[gt > 0] > 0)
    for r in rows:
        assert synthetic.OBJ_INTENSITY[0] <= r["intensity"] <= synthetic.OBJ_INTENSITY[1]
        assert cells[int(round(r["centroid_y"])), int(round(r["centroid_x"]))] == r["cell_label"]
        assert r["cell_label"] not in free
    assert len(free) >= 1


def test_generation_is_deterministic():
    cells = _two_cells()
    a = synthetic.generate_image("irregular", cells, np.random.default_rng(7))[0]
    b = synthetic.generate_image("irregular", cells, np.random.default_rng(7))[0]
    assert np.array_equal(a, b)


def test_render_noise_matches_recipe():
    rng = np.random.default_rng(0)
    img = synthetic.render(np.zeros(synthetic.SHAPE), np.zeros(synthetic.SHAPE), rng)
    assert img.min() == synthetic.NOISE[0] and img.max() == synthetic.NOISE[1]
    assert abs(img.mean() - 20.5) < 0.1


def test_wilson_interval():
    lo, hi = synthetic_eval.wilson(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-3) and hi == pytest.approx(0.7634, abs=1e-3)
    assert all(np.isnan(synthetic_eval.wilson(0, 0)))


def test_spurious_counts_detections_in_condensate_free_cells():
    cells = np.zeros((60, 60), np.int64)
    cells[:, :30], cells[:, 30:] = 1, 2
    gt = np.zeros_like(cells)
    gt[10:15, 10:15] = 1                       # cell 1 has one object, cell 2 none
    pred = np.zeros_like(cells)
    pred[10:15, 10:15] = 1
    pred[40:44, 40:44] = 2                     # spurious, in the empty cell
    im = synthetic_eval.SynImage("small", "Syn Img 1", raw=np.random.default_rng(0).normal(100, 5, cells.shape), gt=gt, cells=cells,
                                 preds={"PyCAT": pred})
    r = synthetic_eval.compute([im], "t", 0.1)
    sp = r["synthetic_spurious"].set_index("cell_label")
    assert sp.loc[2, "detections_per_condensate_free_cell"] == 1
    assert np.isnan(sp.loc[1, "detections_per_condensate_free_cell"])
    cnr, size = synthetic_eval.sensitivity(r["matches"], r["objects_gt"])
    assert cnr[cnr.match_rule == "iou"].n_detected.sum() == 1


def test_pair_references_need_both_experts():
    a = np.zeros((10, 10), np.int64)
    b = np.zeros_like(a)
    c = np.zeros_like(a)
    a[1:3, 1:3] = 1                            # only Gable
    a[5:7, 5:7] = b[5:7, 5:7] = 2              # Gable and Meet
    refs = consensus.build_references({"Gable": a, "Meet": b, "Shamli": c})
    assert set(consensus.pair_refs()) == {"pair_Gable+Meet", "pair_Gable+Shamli", "pair_Meet+Shamli"}
    assert set(consensus.pair_refs()) <= set(refs)
    assert consensus.n_objects(refs["pair_Gable+Meet"]) == 1
    assert consensus.n_objects(refs["pair_Gable+Shamli"]) == 0
    assert consensus.third_expert("pair_Gable+Meet") == "Shamli"
    assert consensus.third_expert("consensus") is None
