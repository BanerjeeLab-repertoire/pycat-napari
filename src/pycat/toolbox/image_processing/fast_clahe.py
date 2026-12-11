"""CLAHE's histogram clipping, compiled -- the same integers as skimage, ~30x faster (1.7.006).

``skimage.exposure.equalize_adapthist`` clips every tile's histogram with ``clip_histogram``, whose
redistribution loop is pure Python: per tile, up to ``nbins`` passes, each a ``count_nonzero`` over the whole
histogram. PyCAT runs CLAHE per cell with small kernels (thousands of tiles per call), so on the cellular time
series that loop was **55 % of the run** (95 k tiles in three 2048 x 2048 frames of the dissolution movie).

`clip_histogram` below is a line-for-line port: the same operations in the same order on the same integers, so
the clipped histogram -- and therefore every CLAHE output -- is bit-identical. `install` swaps it into skimage's
module (``_clahe`` looks ``clip_histogram`` up there on every call), process-wide, so it covers every CLAHE call
site, PyCAT's own and the ones inside skimage-calling helpers, in the GUI and in the frame-worker processes alike.

**Safe by construction:** the first call compiles it and checks it against skimage's own function on a fixed set
of histograms (flat, spiky, sparse, all-under-limit, tiny limits); on any difference, or without numba, skimage's
function is put back and used from then on. Nothing is patched if skimage no longer has ``clip_histogram``.
"""
from __future__ import annotations

import numpy as np

_ORIGINAL = None        # skimage's clip_histogram, once installed
_COMPILED = None        # the checked compiled port, or False when it is not used


def _clip_py(hist, clip_limit):
    # skimage 0.26 `clip_histogram`, statement by statement (numpy's mask ops become loops in the same order).
    n = hist.size
    n_excess = 0
    n_over = 0
    for i in range(n):                              # excess_mask = hist > clip_limit
        if hist[i] > clip_limit:
            n_excess += hist[i]
            n_over += 1
            hist[i] = clip_limit
    n_excess -= n_over * clip_limit
    bin_incr = n_excess // n
    upper = clip_limit - bin_incr
    n_low = 0
    for i in range(n):                              # low_mask = hist < upper; hist[low_mask] += bin_incr
        if hist[i] < upper:
            hist[i] += bin_incr
            n_low += 1
    n_excess -= n_low * bin_incr
    for i in range(n):                              # mid_mask, evaluated on the INCREMENTED hist as numpy does
        if hist[i] >= upper and hist[i] < clip_limit:
            n_excess += hist[i] - clip_limit
            hist[i] = clip_limit
    while n_excess > 0:                             # redistribute the remaining excess
        prev_n_excess = n_excess
        for index in range(n):
            n_under = 0
            for i in range(n):
                if hist[i] < clip_limit:
                    n_under += 1
            step_size = n_under // n_excess
            if step_size < 1:
                step_size = 1
            added = 0
            for j in range(index, n, step_size):    # the under-mask is read before these increments, and a
                if hist[j] < clip_limit:            # strided slice never visits a bin twice
                    hist[j] += 1
                    added += 1
            n_excess -= added
            if n_excess <= 0:
                break
        if prev_n_excess == n_excess:
            break
    return hist


def _compile():
    """`_clip_py` compiled, or None without numba. A cache that cannot be written (a read-only install, a path
    past Windows' 260 characters) falls back to an uncached compile rather than to the slow function."""
    from pycat.toolbox.numba_utils import NUMBA_AVAILABLE, njit
    if not NUMBA_AVAILABLE:
        return None
    for cache in (True, False):
        fn = njit(cache=cache)(_clip_py)
        try:
            fn(np.array([5, 0, 9], np.intp), np.intp(3))     # compiles (and writes the cache) now
            return fn
        except OSError as exc:
            from pycat.utils.general_utils import debug_log
            debug_log('fast_clahe: numba cache not writable, compiling uncached', exc)
    return None


def _self_test_cases():
    rng = np.random.default_rng(20261104)
    cases = []
    for trial in range(400):
        nb = (16, 64, 100, 128, 255, 256)[trial % 6]
        kind = trial % 4
        if kind == 0:
            h = rng.integers(0, 50, nb)
        elif kind == 1:
            h = np.zeros(nb, np.int64)
            h[rng.integers(0, nb, 3)] = rng.integers(100, 100000, 3)
        elif kind == 2:
            h = rng.poisson(rng.uniform(0.1, 500), nb)
        else:
            h = np.bincount(rng.integers(0, nb, int(rng.integers(1, 40000))), minlength=nb)
        h = h.astype(np.intp)
        total = max(1, int(h.sum()))
        clim = int(max(1, rng.uniform(0.0005, 0.2) * total)) if trial % 7 else int(rng.integers(1, 5))
        cases.append((h, clim))
    return cases


def _checked():
    """The compiled port if it reproduces skimage's function on the self-test cases, else False."""
    global _COMPILED
    if _COMPILED is None:
        try:
            fn = _compile()
            ok = fn is not None and all(
                np.array_equal(_ORIGINAL(h.copy(), c), fn(h.copy(), np.intp(c))) for h, c in _self_test_cases())
        except Exception as exc:                        # broad-ok: optional_probe — compile/run problem: use skimage
            from pycat.utils.general_utils import debug_log
            debug_log('fast_clahe: compiled clip_histogram unavailable, using skimage', exc)
            fn, ok = None, False
        _COMPILED = fn if ok else False
    return _COMPILED


def clip_histogram(hist, clip_limit):
    """Drop-in for ``skimage.exposure._adapthist.clip_histogram`` (same arguments, in place, returns hist)."""
    fn = _checked()
    if fn is False or not isinstance(hist, np.ndarray) or hist.ndim != 1 or hist.dtype.kind not in 'iu':
        return _ORIGINAL(hist, clip_limit)
    return fn(hist, np.intp(clip_limit))


def install():
    """Route skimage's CLAHE histogram clipping through `clip_histogram`. Idempotent; a no-op if skimage's
    internals moved."""
    global _ORIGINAL
    try:
        from skimage.exposure import _adapthist
    except Exception:                                   # broad-ok: optional_probe — skimage layout changed: leave it
        return False
    current = getattr(_adapthist, 'clip_histogram', None)
    if current is None or current is clip_histogram:
        return current is clip_histogram
    _ORIGINAL = current
    _adapthist.clip_histogram = clip_histogram
    return True
