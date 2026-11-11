"""VPT bead centres to sub-pixel precision -- split out of ``detection.py`` (2026-11-10).

``refine_centre`` is what the 'fast' detection mode uses: the radial-symmetry centre (Parthasarathy, Nature Methods
9:724, 2012), not the intensity centroid it replaced. A centroid over the patch (background = the patch minimum)
is pulled toward the patch centre -- the integer pixel -- by the residual background: on the expert VPT movies
13-16 % of centres sat in the tenth of a pixel at the grid point and 4 % at the half pixel ("pixel locking"), and a
2 px PSF's offset was shrunk 12-24 %. Slow beads move ~0.1 px per frame, so locking flattened the short-lag MSD,
the fit read alpha < 1 and the viscosity came out 5-25 % low. Radial symmetry is unbiased on the grid (9.4-10.4 %
in every tenth) and non-iterative.
"""
from __future__ import annotations

import numpy as np


def radial_symmetry_center(patch):
    """Sub-pixel centre ``(y, x)`` of one spot, in patch pixels, by radial symmetry (Parthasarathy, Nature
    Methods 9:724, 2012): the point that minimises the weighted distance to every line through a pixel along
    the local intensity gradient. Unbiased with respect to the pixel grid (no pixel locking), close to a
    Gaussian fit's precision, and non-iterative. ``(nan, nan)`` for a flat or degenerate patch."""
    from scipy.ndimage import uniform_filter
    p = np.asarray(patch, dtype=float)
    ny, nx = p.shape
    if ny < 3 or nx < 3:
        return float('nan'), float('nan')
    # Gradient grid: the (ny-1) x (nx-1) half-pixel points between pixels, origin at the patch centre.
    xm, ym = np.meshgrid(np.arange(nx - 1) - (nx - 2) / 2.0, np.arange(ny - 1) - (ny - 2) / 2.0)
    du = uniform_filter(p[:-1, 1:] - p[1:, :-1], 3)     # derivatives along the 45-degree diagonals
    dv = uniform_filter(p[:-1, :-1] - p[1:, 1:], 3)
    g2 = du * du + dv * dv
    sg2 = g2.sum()
    if not np.isfinite(sg2) or sg2 <= 0:
        return float('nan'), float('nan')
    with np.errstate(divide='ignore', invalid='ignore'):
        m = -(dv + du) / (du - dv)                       # slope of the gradient line through each point
    bad = ~np.isfinite(m)
    if bad.all():
        return float('nan'), float('nan')
    m[bad] = 10.0 * np.abs(m[~bad]).max() if (~bad).any() else 0.0
    b = ym - m * xm
    xc0 = (g2 * xm).sum() / sg2
    yc0 = (g2 * ym).sum() / sg2
    w = g2 / np.sqrt((xm - xc0) ** 2 + (ym - yc0) ** 2 + 1e-12) / (m * m + 1.0)
    sw, smmw, smw = w.sum(), (m * m * w).sum(), (m * w).sum()
    smbw, sbw = (m * b * w).sum(), (b * w).sum()
    det = smw * smw - smmw * sw
    if det == 0 or not np.isfinite(det):
        return float('nan'), float('nan')
    xc = (smbw * sw - smw * sbw) / det
    yc = (smbw * smw - smmw * sbw) / det
    return float(yc + (ny - 1) / 2.0), float(xc + (nx - 1) / 2.0)


def refine_centre(patch, yi, xi, half):
    """``(y, x)`` in frame pixels for the bead whose ``(2*half+1)``-px patch is centred on integer ``(yi, xi)``:
    the radial-symmetry centre; for a degenerate patch (flat, or gradient lines that do not meet, or a centre more
    than 2 px out) the intensity centroid, as before."""
    p = np.asarray(patch, dtype=np.float32)
    cy, cx = radial_symmetry_center(p)
    if np.isfinite(cy) and np.isfinite(cx) and abs(cy - half) <= 2.0 and abs(cx - half) <= 2.0:
        return (yi - half) + float(cy), (xi - half) + float(cx)
    w = p.shape[0]
    ww = np.clip(p - p.min(), 0, None)
    s = ww.sum()
    if s > 0:
        gy, gx = np.mgrid[0:w, 0:w]
        return (yi - half) + float((ww * gy).sum() / s), (xi - half) + float((ww * gx).sum() / s)
    return float(yi), float(xi)
