"""Shared low-level segmentation helpers - split out of segmentation_tools (1.6.240).

_to_uint16_safe rescales an arbitrary-dtype image into a safe uint16 for the OpenCV/skimage paths that
require it. Moved VERBATIM; imported by the watershed and puncta-refinement families.
"""
from __future__ import annotations

import numpy as np
import scipy.stats as stats
import skimage as sk


def _to_uint16_safe(image):
    """Convert any image to uint16 without clipping float values outside [-1, 1].

    ``sk.util.img_as_uint`` requires float input in [-1, 1] and raises or clips
    outside that range. Background-removed and CLAHE-processed images are often
    float32 with values well outside that range. This helper normalises the input
    to [0, 1] first so the uint16 conversion is always valid, preserving relative
    intensity differences (which is all the refinement filter needs for kurtosis,
    std-dev, and SNR checks).
    """
    arr = np.asarray(image, dtype=np.float32)
    mn, mx = float(arr.min()), float(arr.max())
    if mx - mn < 1e-12:
        return np.zeros_like(arr, dtype=np.uint16)
    normed = (arr - mn) / (mx - mn)
    return sk.util.img_as_uint(normed)


def _kurtosis_condition(img_pixels, processed_pixels, threshold):
    """``kurtosis(img) < threshold or kurtosis(processed) < threshold`` (scipy's Fisher kurtosis).

    That kurtosis is ``m4 / m2**2 - 3`` with ``m4 >= m2**2``, so it is never below -2 (a constant region is NaN,
    -3 in old scipy, and the callers have already dropped those at std < 2). At a threshold of -3 or lower --
    the default everywhere -- the condition cannot hold, and the two scipy calls per object are skipped: ~4 500
    per 2048 x 2048 frame, mostly scipy's argument-checking wrapper (1.7.006)."""
    if threshold <= -3.0:
        return False
    return stats.kurtosis(img_pixels) < threshold or stats.kurtosis(processed_pixels) < threshold
