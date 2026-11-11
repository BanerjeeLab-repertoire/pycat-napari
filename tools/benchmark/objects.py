"""Per-object measurements for objects_gt / objects_pred.

Intensity comes from the RAW GFP image, never from a method's output, so an
object's CNR is a property of the object (spec: what makes curve #15 valid).
Local background: ring between dilation radii BG_INNER and BG_OUTER px around
the object, excluding every foreground pixel of the SAME mask the object
belongs to (spec says "excluding any other GT object"; for a prediction mask we
exclude that mask's own objects by the same rule).
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage
from skimage.measure import regionprops
from skimage.morphology import disk

BG_INNER = 3
BG_OUTER = 8
_D_IN, _D_OUT = disk(BG_INNER), disk(BG_OUTER)

OBJECT_COLUMNS = ["area_px", "area_um2", "centroid_y", "centroid_x", "equiv_diameter_px",
                  "eccentricity", "solidity", "mean_intensity", "max_intensity",
                  "bg_mean_local", "bg_std_local", "cnr"]


def measure(labels: np.ndarray, raw: np.ndarray, pixel_size_um: float):
    """One dict per positive label, sorted by label."""
    fg = labels > 0
    H, W = labels.shape
    out = []
    for rp in regionprops(labels, intensity_image=raw):
        y0, x0, y1, x1 = rp.bbox
        Y0, X0 = max(y0 - BG_OUTER, 0), max(x0 - BG_OUTER, 0)
        Y1, X1 = min(y1 + BG_OUTER, H), min(x1 + BG_OUTER, W)
        obj = labels[Y0:Y1, X0:X1] == rp.label
        ring = (ndimage.binary_dilation(obj, _D_OUT) & ~ndimage.binary_dilation(obj, _D_IN)
                & ~fg[Y0:Y1, X0:X1])
        vals = raw[Y0:Y1, X0:X1][ring]
        bg_mean = float(vals.mean()) if vals.size else np.nan
        bg_std = float(vals.std()) if vals.size > 1 else np.nan
        mean_i = float(rp.intensity_mean)
        cnr = (mean_i - bg_mean) / bg_std if bg_std and bg_std == bg_std else np.nan
        out.append(dict(
            label=int(rp.label), area_px=int(rp.area), area_um2=rp.area * pixel_size_um ** 2,
            centroid_y=float(rp.centroid[0]), centroid_x=float(rp.centroid[1]),
            equiv_diameter_px=float(rp.equivalent_diameter_area),
            eccentricity=float(rp.eccentricity), solidity=float(rp.solidity),
            mean_intensity=mean_i, max_intensity=float(rp.intensity_max),
            bg_mean_local=bg_mean, bg_std_local=bg_std, cnr=cnr,
        ))
    return out
