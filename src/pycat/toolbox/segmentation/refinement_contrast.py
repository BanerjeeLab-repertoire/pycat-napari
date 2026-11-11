"""The two contrast-to-noise rejections of condensate refinement (moved out of `puncta_refinement`).

`_robust_bg` is also the background estimate of `contrast_floor`; `puncta_refinement` re-exports both."""
from __future__ import annotations

import numpy as np


def _robust_bg(vals):
    """Background level and spread as (median, MAD-sigma). **Robust on purpose.**

    A plain mean/std is contaminated by NEIGHBOURING PUNCTA in the local ring:
    measured, a bright (amp=60) punctum with 3 neighbours had its ring_std inflated
    from 5 to 18, collapsing its CNR from 6.7 to 1.7. The metric was reporting
    crowding, not contrast, and a threshold calibrated against it would have deleted
    real puncta.
    """
    v = np.asarray(vals, dtype=float).ravel()
    if v.size < 4:
        return (float(np.mean(v)) if v.size else 0.0,
                float(np.std(v)) if v.size else 1.0)
    med = float(np.median(v))
    mad = 1.4826 * float(np.median(np.abs(v - med)))
    return med, (mad if mad > 0 else float(np.std(v)) or 1.0)


def _snr_conditions(img_dilated_object_mean, img_local_bg_pixels, cell_bg_iqr,
                    local_snr_threshold, global_snr_threshold, img_object_mean=None):
    """The two SNR rejections, as CONTRAST to noise rather than a bare ratio.

    This used to be `object_mean / bg_std` — NO background subtraction. The camera
    pedestal is in the numerator and not the denominator, so the "SNR" scaled with
    the pedestal:

        pedestal 500  -> reported "SNR" 115
        pedestal 2000 -> reported "SNR" 416

    The gate rejects when SNR <= threshold, and the threshold is 1.0 — so it
    rejected only when `object_mean <= bg_std`. On any camera with a positive
    background that NEVER happens: a "punctum" of pure noise with zero contrast has
    object_mean 120 against bg_std 5, and is kept.

    The correct quantity is contrast above background in units of background NOISE,
    which is pedestal-invariant:

        CNR = (object_mean - background) / background_noise

    Calibrated against ground truth (12 fields, 8 puncta each):

        SPURIOUS (pure noise)  median CNR 0.0, 95th pct 0.4
        REAL punctum amp=8     median 0.8   (at the detection limit)
        REAL punctum amp=15    median 1.6
        REAL punctum amp=30    median 3.2
        REAL punctum amp=120   median 12.7

    Spurious detections top out at 0.4, so a threshold of 1.0 separates noise from
    real puncta. `cell_bg_iqr` is the cell background with outliers already removed.

    ``img_object_mean`` (the ``object_contrast`` setting): the GLOBAL contrast is measured on
    the object itself instead of the object grown by the ring margin. The margin adds
    background in proportion to perimeter / area, so it dilutes a thin or lobed condensate's
    contrast far more than a round spot's -- on the annotated irregular fields this test
    removed real condensates the experts drew. The local test always uses the grown object.
    """
    eps = np.finfo(np.float32).eps
    loc_med, loc_sd = _robust_bg(img_local_bg_pixels)
    cell_med, cell_sd = _robust_bg(cell_bg_iqr)
    local_cnr = (img_dilated_object_mean - loc_med) / (loc_sd + eps)
    global_mean = img_dilated_object_mean if img_object_mean is None else img_object_mean
    global_cnr = (global_mean - cell_med) / (cell_sd + eps)
    return (local_cnr <= local_snr_threshold, global_cnr <= global_snr_threshold)
