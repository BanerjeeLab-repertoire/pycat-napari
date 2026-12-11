"""fast_glcm.glcm_properties must equal skimage's graycoprops bit for bit (1.7.006)."""
import numpy as np
import pytest
from skimage.feature import graycoprops

from pycat.toolbox import fast_glcm
from pycat.toolbox.feature_analysis_tools import _masked_graycomatrix

ANGLES = np.array([0, np.pi/8, np.pi/4, 3*np.pi/8, np.pi/2, 5*np.pi/8, 3*np.pi/4, 7*np.pi/8])


def _assert_same(P):
    got = fast_glcm.glcm_properties(P)
    for prop in fast_glcm.PROPERTIES:
        ref = graycoprops(P, prop)
        assert got[prop].dtype == ref.dtype and got[prop].shape == ref.shape, prop
        assert np.array_equal(got[prop], ref), prop
        assert np.array_equal(np.signbit(got[prop]), np.signbit(ref)), prop


def test_compiled_kernel_is_used():
    from pycat.toolbox.numba_utils import NUMBA_AVAILABLE
    if not NUMBA_AVAILABLE:
        pytest.skip('numba not installed: skimage is used')
    assert fast_glcm._checked() is not False


@pytest.mark.parametrize('seed', range(40))
def test_masked_glcm_properties_match_skimage(seed):
    rng = np.random.default_rng(seed)
    h, w = int(rng.integers(2, 60)), int(rng.integers(2, 60))
    img = rng.integers(0, int(rng.choice([1, 2, 16, 256])), (h, w)).astype(np.uint8)
    mask = rng.random((h, w)) < rng.choice([0.0, 0.05, 0.5, 1.0])
    distances = np.arange(3, 3 + int(rng.integers(1, 20)))
    _assert_same(_masked_graycomatrix(img, mask, distances, ANGLES))


def test_object_texture_matches_skimage():
    yy, xx = np.mgrid[:90, :70]
    mask = (yy - 45) ** 2 / 40 ** 2 + (xx - 35) ** 2 / 30 ** 2 < 1
    img = np.clip(120 + 60 * np.sin(xx / 4.0) * np.cos(yy / 6.0)
                  + np.random.default_rng(3).normal(0, 12, mask.shape), 0, 255).astype(np.uint8)
    _assert_same(_masked_graycomatrix(img, mask, np.arange(3, 52), ANGLES))


@pytest.mark.parametrize('shape', [(4, 4, 1, 1), (8, 8, 1, 2), (8, 8, 2, 1)])
def test_single_and_small_kept_blocks(shape):
    # one distance x one angle is summed pairwise by numpy, so it must go to skimage; the others are compiled
    P = np.random.default_rng(1).random(shape)
    P /= P.sum(axis=(0, 1), keepdims=True)
    _assert_same(P)


def test_zero_variance_and_empty_slices():
    P = np.zeros((16, 16, 2, 8))
    P[5, 5] = 1.0                       # one gray level: correlation's zero-variance branch -> 1
    P[:, :, 1, 3] = 0.0                 # an empty slice: sum 0 is treated as 1
    _assert_same(P)
