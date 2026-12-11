"""The compiled/vectorised stand-ins on the cellular time-series hot path must reproduce skimage exactly:
CLAHE's histogram clipping (fast_clahe), the mean-colour RAG (fz.rag_mean_color_fast) and the label-mean image
(fz.label_mean_image). (1.7.006)"""
import numpy as np
import pytest
import skimage as sk

import pycat.toolbox  # noqa: F401  (installs the compiled clip)
from pycat.toolbox.image_processing import fast_clahe
from pycat.toolbox.segmentation.fz import label_mean_image, rag_mean_color_fast

pytestmark = pytest.mark.base


def test_clip_is_installed_and_checked():
    from skimage.exposure import _adapthist
    assert _adapthist.clip_histogram is fast_clahe.clip_histogram
    assert fast_clahe._ORIGINAL is not None and fast_clahe._ORIGINAL is not fast_clahe.clip_histogram
    fast_clahe._checked()
    assert fast_clahe._COMPILED is not False, 'the compiled clip failed its self-test against skimage'


def test_clip_histogram_matches_skimage_on_hard_cases():
    assert fast_clahe._checked() is not False      # the compiled path, not the fallback, is under test
    rng = np.random.default_rng(7)
    original = fast_clahe._ORIGINAL
    for trial in range(3000):
        nb = int(rng.choice([8, 64, 128, 256]))
        h = (rng.integers(0, 3, nb) if trial % 3 == 0 else
             rng.poisson(rng.uniform(0.05, 2000), nb) if trial % 3 == 1 else
             np.bincount(rng.integers(0, nb, int(rng.integers(1, 20000))), minlength=nb)).astype(np.intp)
        clim = int(rng.integers(1, max(2, int(h.sum()) // 3 + 2)))
        expected = original(h.copy(), clim)
        got = fast_clahe.clip_histogram(h.copy(), clim)
        assert got.dtype == expected.dtype and np.array_equal(got, expected), (trial, clim)


def test_equalize_adapthist_bit_identical_with_and_without_the_compiled_clip():
    from skimage.exposure import _adapthist
    assert fast_clahe._checked() is not False
    rng = np.random.default_rng(3)
    img = sk.filters.gaussian(rng.random((300, 260)), 3)
    img[100:140, 80:200] += 0.8
    img = (img - img.min()) / (img.max() - img.min())
    for kw in (dict(kernel_size=10, clip_limit=0.0025), dict(kernel_size=31, clip_limit=0.01),
               dict(clip_limit=0.03), dict(kernel_size=(17, 40), clip_limit=0.0025, nbins=128)):
        fast = sk.exposure.equalize_adapthist(img, **kw)
        _adapthist.clip_histogram = fast_clahe._ORIGINAL
        try:
            slow = sk.exposure.equalize_adapthist(img, **kw)
        finally:
            _adapthist.clip_histogram = fast_clahe.clip_histogram
        assert np.array_equal(fast, slow), kw


def _same_graph(a, b):
    assert list(a.nodes) == list(b.nodes) and a.max_id == b.max_id
    assert [type(n) for n in a.nodes] == [type(n) for n in b.nodes]
    for n in a.nodes:
        assert list(a.adj[n]) == list(b.adj[n]), n
        da, db = a.nodes[n], b.nodes[n]
        assert da.keys() == db.keys() and da['labels'] == db['labels'] and da['pixel count'] == db['pixel count']
        for k in ('total color', 'mean color'):
            assert da[k].dtype == db[k].dtype and np.array_equal(da[k], db[k]), (n, k)
    ea, eb = list(a.edges(data=True)), list(b.edges(data=True))
    assert [(x, y) for x, y, _ in ea] == [(x, y) for x, y, _ in eb]
    assert all(d1 == d2 for (_, _, d1), (_, _, d2) in zip(ea, eb))


@pytest.mark.parametrize('seed', range(40))
def test_rag_mean_color_fast_is_skimages_graph(seed):
    rng = np.random.default_rng(seed)
    h, w = int(rng.integers(3, 70)), int(rng.integers(3, 70))
    img = rng.random((h, w)).astype(np.float32)
    if seed % 3 == 0:
        img = np.round(img * 3) / 3                        # quantised: exact ties in the weights
    seg = sk.segmentation.felzenszwalb(img, scale=float(rng.uniform(1, 50)), sigma=0.5, min_size=2)
    if seg.max() == 0:
        assert rag_mean_color_fast(img, seg) is None
        return
    _same_graph(sk.graph.rag_mean_color(img, seg, mode='distance'), rag_mean_color_fast(img, seg))


def test_rag_falls_back_where_skimage_differs():
    assert rag_mean_color_fast(np.zeros((5, 5), np.float32), np.zeros((5, 5), int)) is None          # one region
    assert rag_mean_color_fast(np.zeros((5, 5, 3)), np.zeros((5, 5), int)) is None   # colour image
    island = np.ones((6, 6), int)                          # a label touching nothing is impossible in 2-D...
    island[2:4, 2:4] = 2                                   # ...but a nested one has exactly one neighbour
    flat = np.zeros((6, 6), np.float32)
    _same_graph(sk.graph.rag_mean_color(flat, island, mode='distance'), rag_mean_color_fast(flat, island))


@pytest.mark.parametrize('seed', range(30))
def test_label_mean_image_is_label2rgb_avg_channel_0(seed):
    rng = np.random.default_rng(seed)
    h, w = int(rng.integers(1, 60)), int(rng.integers(1, 60))
    img = (rng.random((h, w)) * rng.choice([1.0, 1000.0, 1e-3])).astype(np.float32 if seed % 2 else np.float64)
    lab = (sk.measure.label(img > np.median(img)) if seed % 3 == 0
           else rng.integers(0, int(rng.integers(1, 40)), (h, w)))
    expected = sk.color.label2rgb(lab, img, kind='avg', bg_label=0)[..., 0]
    got = label_mean_image(lab, img)
    assert got.dtype == expected.dtype and np.array_equal(got, expected)


def test_kurtosis_condition_skips_only_where_it_cannot_hold():
    import scipy.stats as stats
    from pycat.toolbox.segmentation.puncta_refinement import _kurtosis_condition
    rng = np.random.default_rng(11)
    lowest = np.inf
    for trial in range(2000):
        n = int(rng.integers(2, 400))
        a = (rng.choice([0.0, 1.0], n) if trial % 3 == 0 else rng.random(n) ** rng.uniform(0.1, 5)) * 1000
        b = rng.normal(size=n)
        ka, kb = stats.kurtosis(a), stats.kurtosis(b)
        lowest = min(lowest, ka, kb)
        for t in (-3.0, -2.5, -1.9, -1.0, 0.0, 2.0):
            expected = bool(ka < t or kb < t)
            assert bool(_kurtosis_condition(a, b, t)) == expected, (trial, t)
    assert lowest >= -2.0 - 1e-9          # the bound the default-threshold shortcut relies on
