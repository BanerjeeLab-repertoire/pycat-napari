"""GLCM texture properties in one compiled pass -- the same floats as skimage's ``graycoprops`` (1.7.006).

Cell analysis reports six GLCM properties per cell over ``2 * object_size - 1`` distances x 8 angles. With
``skimage.feature.graycoprops`` that is six calls, each re-normalising and sweeping the whole 256 x 256 x D x A
matrix (53 M values for D = 101) several times: **~75 % of the 2D-cells workflow** (2.7 s per cell).

`glcm_properties` computes all six in three passes in memory order, with skimage's arithmetic: each matrix is
divided by its sum, then every property is the same per-element product added up in skimage's order (i, then j,
per distance and angle, starting from 0.0 as numpy does). Zero entries are skipped: a sum that starts at +0.0
can never become -0.0, so adding a zero term never changes it. The results are therefore bit-identical.
That order is numpy's only while the kept (distance, angle) block holds at least two values: for a single
distance and angle numpy sums one contiguous run pairwise, so that shape goes to skimage (cell analysis always
passes 8 angles).

**Safe by construction:** the first call compiles it and checks it against ``graycoprops`` on fixed random
matrices (dense, sparse, all-zero slices, one-level objects for correlation's zero-variance branch); on any
difference, or without numba, skimage is used from then on.
"""
from __future__ import annotations

import numpy as np

PROPERTIES = ('contrast', 'dissimilarity', 'homogeneity', 'ASM', 'energy', 'correlation')

_COMPILED = None        # the checked compiled kernel, or False when it is not used


def _props_py(P):
    # skimage 0.26 `graycoprops` for the six properties above, numpy's broadcasts written as loops: the outer
    # (i, j) loops follow numpy's reduction order over axes (0, 1); (d, a) is the kept, contiguous axis pair.
    L = P.shape[0]
    D = P.shape[2]
    A = P.shape[3]
    sums = np.zeros((D, A))
    for i in range(L):                                  # glcm_sums = np.sum(P, axis=(0, 1))
        for j in range(L):
            for d in range(D):
                for a in range(A):
                    v = P[i, j, d, a]
                    if v != 0.0:
                        sums[d, a] += v
    for d in range(D):
        for a in range(A):
            if sums[d, a] == 0.0:                       # glcm_sums[glcm_sums == 0] = 1
                sums[d, a] = 1.0
    con = np.zeros((D, A))
    dis = np.zeros((D, A))
    hom = np.zeros((D, A))
    asm = np.zeros((D, A))
    mean_i = np.zeros((D, A))
    mean_j = np.zeros((D, A))
    for i in range(L):
        for j in range(L):
            k = i - j
            w_con = float(k * k)                        # (I - J) ** 2
            w_dis = float(abs(k))                       # np.abs(I - J)
            w_hom = 1.0 / (1.0 + float(k * k))          # 1.0 / (1.0 + (I - J) ** 2)
            fi = float(i)
            fj = float(j)
            for d in range(D):
                for a in range(A):
                    v = P[i, j, d, a]
                    if v == 0.0:
                        continue
                    q = v / sums[d, a]                  # P /= glcm_sums
                    con[d, a] += q * w_con
                    dis[d, a] += q * w_dis
                    hom[d, a] += q * w_hom
                    asm[d, a] += q * q                  # P ** 2
                    mean_i[d, a] += fi * q              # I * P
                    mean_j[d, a] += fj * q
    var_i = np.zeros((D, A))
    var_j = np.zeros((D, A))
    cov = np.zeros((D, A))
    for i in range(L):
        fi = float(i)
        for j in range(L):
            fj = float(j)
            for d in range(D):
                for a in range(A):
                    v = P[i, j, d, a]
                    if v == 0.0:
                        continue
                    q = v / sums[d, a]
                    di = fi - mean_i[d, a]              # diff_i = I - sum(I * P)
                    dj = fj - mean_j[d, a]
                    var_i[d, a] += q * (di * di)        # P * diff_i ** 2
                    var_j[d, a] += q * (dj * dj)
                    cov[d, a] += q * (di * dj)          # P * (diff_i * diff_j)
    out = np.empty((6, D, A))
    for d in range(D):
        for a in range(A):
            out[0, d, a] = con[d, a]
            out[1, d, a] = dis[d, a]
            out[2, d, a] = hom[d, a]
            out[3, d, a] = asm[d, a]
            out[4, d, a] = np.sqrt(asm[d, a])
            std_i = np.sqrt(var_i[d, a])
            std_j = np.sqrt(var_j[d, a])
            if std_i < 1e-15 or std_j < 1e-15:
                out[5, d, a] = 1.0
            else:
                out[5, d, a] = cov[d, a] / (std_i * std_j)
    return out


def _compile():
    """`_props_py` compiled, or None without numba (uncached if the cache cannot be written; see fast_clahe)."""
    from pycat.toolbox.numba_utils import NUMBA_AVAILABLE, njit
    if not NUMBA_AVAILABLE:
        return None
    for cache in (True, False):
        fn = njit(cache=cache)(_props_py)
        try:
            fn(np.ones((2, 2, 1, 1)))
            return fn
        except OSError as exc:
            from pycat.utils.general_utils import debug_log
            debug_log('fast_glcm: numba cache not writable, compiling uncached', exc)
    return None


def _skimage(P):
    from skimage.feature import graycoprops
    return {p: graycoprops(P, p) for p in PROPERTIES}


def _self_test_cases():
    rng = np.random.default_rng(20261104)
    cases = []
    for trial in range(40):
        L = (2, 8, 32, 256)[trial % 4]
        if trial % 2:
            D, A = ((1, 2), (2, 1), (1, 8), (3, 8), (13, 8))[trial % 5]
        else:
            D, A = int(rng.integers(1, 6)), int(rng.integers(2, 9))
        P = rng.random((L, L, D, A)) * (rng.random((L, L, D, A)) < rng.choice([0.02, 0.3, 1.0]))
        if trial % 5 == 0:
            P[:, :, 0, 0] = 0.0                         # empty slice (sum 0 -> 1)
        if trial % 7 == 0:
            P[:, :, -1, -1] = 0.0
            P[L // 2, L // 2, -1, -1] = 3.0             # one gray level: zero variance -> correlation 1
        P = P + P.transpose(1, 0, 2, 3)
        totals = P.sum(axis=(0, 1), keepdims=True)
        totals[totals == 0] = 1
        cases.append(P / totals)
    return cases


def _same(a, b):
    return all(np.array_equal(a[p], b[p], equal_nan=True) for p in PROPERTIES)


def _checked():
    """The compiled kernel if it reproduces skimage on the self-test cases, else False."""
    global _COMPILED
    if _COMPILED is None:
        try:
            fn = _compile()
            ok = fn is not None and all(_same(_skimage(P), _split(fn(P))) for P in _self_test_cases())
        except Exception as exc:                        # broad-ok: optional_probe — compile/run problem: use skimage
            from pycat.utils.general_utils import debug_log
            debug_log('fast_glcm: compiled GLCM properties unavailable, using skimage', exc)
            fn, ok = None, False
        _COMPILED = fn if ok else False
    return _COMPILED


def _split(out):
    return {p: out[k] for k, p in enumerate(PROPERTIES)}


def glcm_properties(P):
    """``{prop: skimage.feature.graycoprops(P, prop)}`` for the six `PROPERTIES` -- each a (distances, angles)
    float64 array, bit-identical to skimage's."""
    P = np.asarray(P)
    fn = _checked()
    if fn is False or P.ndim != 4 or P.shape[0] != P.shape[1] or 0 in P.shape or P.shape[2] * P.shape[3] < 2:
        return _skimage(P)
    return _split(fn(np.ascontiguousarray(P, dtype=np.float64)))
