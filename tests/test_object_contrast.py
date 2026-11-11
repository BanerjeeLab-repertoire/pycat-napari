"""`object_contrast`: the global contrast test measured on the object itself (irregular condensates).

The grown-object mean dilutes a thin condensate's contrast by the background the margin adds; with
``object_contrast`` the global test uses the object's own mean. Off by default, so every recorded config
without the key segments exactly as before."""
import inspect

import numpy as np
import pytest

pytestmark = pytest.mark.base


def test_the_global_test_uses_the_object_mean_only_when_asked():
    from pycat.toolbox.segmentation.puncta_refinement import _snr_conditions
    rng = np.random.default_rng(0)
    bg = 100 + 5 * rng.standard_normal(400)
    # a thin condensate: its own mean is 8 sigma up; grown by the margin, mostly background, 0.6 sigma up
    local_d, global_d = _snr_conditions(103.0, bg, bg, 1.0, 1.0)
    local_o, global_o = _snr_conditions(103.0, bg, bg, 1.0, 1.0, img_object_mean=140.0)
    assert global_d and not global_o
    assert local_d == local_o                      # the local test always uses the grown object


def test_default_off_everywhere_it_is_threaded():
    from pycat.batch.steps.analysis_steps import _condensate_refit_kwargs
    from pycat.toolbox.segmentation import puncta_refinement as pr
    from pycat.toolbox.segmentation import subcellular as sc
    assert _condensate_refit_kwargs({})['object_contrast'] is False
    assert _condensate_refit_kwargs({'object_contrast': True})['object_contrast'] is True
    assert sc.CELLULAR_2D_SETTINGS['object_contrast'] is False
    for fn in (pr.puncta_refinement_func, pr.puncta_refinement_filtering_func,
               pr.puncta_refinement_filtering_func_fast, sc.segment_subcellular_objects,
               sc.run_segment_subcellular_objects):
        assert inspect.signature(fn).parameters['object_contrast'].default is False, fn.__name__


def test_a_thin_condensate_is_kept_with_object_contrast():
    from pycat.toolbox.segmentation.puncta_refinement import puncta_refinement_filtering_func_fast
    rng = np.random.default_rng(1)
    img = (100 + 4 * rng.standard_normal((80, 80))).astype(np.float32)
    rod = np.zeros(img.shape, bool)
    rod[38:41, 20:60] = True                       # 3 px wide, 40 px long
    img[rod] += 14
    cell = np.zeros(img.shape, bool)
    cell[5:75, 5:75] = True
    lab = rod.astype(np.int32)
    kw = dict(kurtosis_threshold=-100.0, local_snr_threshold=-100.0, global_snr_threshold=1.0)
    out_d = puncta_refinement_filtering_func_fast(img, img, rod, cell, lab, 1, **kw)
    out_o = puncta_refinement_filtering_func_fast(img, img, rod, cell, lab, 1, object_contrast=True, **kw)
    assert out_o[rod].any()
    assert out_o[rod].sum() >= out_d[rod].sum()
