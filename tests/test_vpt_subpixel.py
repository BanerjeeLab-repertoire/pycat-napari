"""VPT 'fast' sub-pixel centres are not pixel-locked.

The fast mode refined centres with an intensity centroid (background = patch minimum), which the residual
background pulls toward the patch centre -- the integer pixel. On the expert VPT movies that put 13-16 % of centres
in the tenth of a pixel at the grid point and 4 % at the half pixel, flattened slow beads' short-lag MSD, and read
viscosity 5-25 % low. The centre is now the radial-symmetry estimate (Parthasarathy 2012).
"""
import numpy as np
import pytest

pytestmark = pytest.mark.base


def _spot(cy, cx, size=9, sigma=1.4, amp=1000.0, bg=200.0):
    yy, xx = np.mgrid[:size, :size]
    return amp * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * sigma ** 2)) + bg


def test_radial_symmetry_recovers_the_true_centre():
    from pycat.toolbox.vpt.detection import radial_symmetry_center
    rng = np.random.default_rng(1)
    err = []
    for _ in range(200):
        cy, cx = 4 + rng.uniform(-0.5, 0.5), 4 + rng.uniform(-0.5, 0.5)
        y, x = radial_symmetry_center(_spot(cy, cx))
        err.append(np.hypot(y - cy, x - cx))
    assert np.max(err) < 0.03


def test_fast_mode_centres_are_not_pulled_to_the_pixel_grid():
    """A bead PSF ~2 px wide with camera noise, as on the VPT movies: the error must not shrink the true offset
    toward the integer pixel. The patch-minimum centroid this replaced shrank it by 16 % here (slope -0.16)."""
    from pycat.toolbox.vpt.detection import score_beads_template
    rng = np.random.default_rng(2)
    yy, xx = np.mgrid[:30, :30]
    offsets = rng.uniform(-0.5, 0.5, size=300)
    errs = []
    for dx in offsets:
        tx = 15 + dx
        frame = (200.0 + 1000.0 * np.exp(-((yy - 15) ** 2 + (xx - tx) ** 2) / (2 * 2.0 ** 2))
                 + rng.normal(0, 20, (30, 30)))
        out = score_beads_template(frame, [(15, 15)], None, half=4, subpixel=True)[0]
        errs.append(out['x'] - tx)
    slope = np.polyfit(offsets, np.asarray(errs), 1)[0]
    assert abs(slope) < 0.03
