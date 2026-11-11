"""Object matching: optimal one-to-one assignment, split/merge from the overlap
graph, centroid matching for small puncta, boundary distances.

Spec section "The matching algorithm" — the four rules:
  1. one-to-one assignment is Hungarian (optimal), never greedy;
  2. splits/merges come from the FULL overlap matrix, before and independent
     of the assignment (otherwise a split looks like TP + spurious);
  3. small puncta can be matched on centroid distance (IoU of a 2-3 px disc
     collapses on a one-pixel boundary disagreement);
  4. label 0 is background and never an object.
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import linear_sum_assignment

COVER = 0.10                    # a prediction "covers" a GT object if it holds >= 10% of its area
COVER_SENSITIVITY = (0.05, 0.10, 0.20)
TAUS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
HEADLINE_TAU = 0.5
CENTROID_TOLS_UM = (0.25, 0.5, 1.0)
HEADLINE_CENTROID_UM = 0.5


def _labels(lab):
    """Sorted positive labels present (label 0 is background, explicitly)."""
    u = np.unique(lab)
    return u[u > 0]


def compact(lab):
    """Relabel to 1..n in sorted order of the original labels. Returns (compact, original_ids)."""
    ids = _labels(lab)
    lut = np.zeros(int(lab.max()) + 1 if lab.size else 1, np.int64)
    lut[ids] = np.arange(1, len(ids) + 1)
    return lut[lab], ids


def iou_matrix(gt_lab, pred_lab):
    """Dense IoU between every GT label and every prediction label (labels must be 1..n compact)."""
    ng, npd = int(gt_lab.max()), int(pred_lab.max())
    g, p = gt_lab.ravel(), pred_lab.ravel()
    sel = (g > 0) & (p > 0)
    inter = np.zeros((ng + 1, npd + 1), np.int64)
    np.add.at(inter, (g[sel], p[sel]), 1)
    ga = np.bincount(g, minlength=ng + 1).astype(np.int64)
    pa = np.bincount(p, minlength=npd + 1).astype(np.int64)
    union = ga[:, None] + pa[None, :] - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        iou = np.where(union > 0, inter / np.maximum(union, 1), 0.0)
    return iou[1:, 1:], inter[1:, 1:], ga[1:], pa[1:]


def match_one_to_one(iou, tau):
    """Hungarian on -IoU, then keep pairs with IoU >= tau. 0-based indices."""
    if iou.size == 0:
        return np.zeros(0, int), np.zeros(0, int)
    r, c = linear_sum_assignment(-iou)
    keep = iou[r, c] >= tau
    return r[keep], c[keep]


def split_merge(inter, gt_area, pred_area, cover=COVER):
    covers_gt = inter >= cover * gt_area[:, None]      # pred holds >= cover of the GT object
    covers_pred = inter >= cover * pred_area[None, :]  # GT holds >= cover of the pred object
    covers_gt &= inter > 0
    covers_pred &= inter > 0
    n_pred_per_gt = covers_gt.sum(axis=1)
    n_gt_per_pred = covers_pred.sum(axis=0)
    splits = int((n_pred_per_gt >= 2).sum())
    merges = int((n_gt_per_pred >= 2).sum())
    return splits, merges, n_pred_per_gt, n_gt_per_pred, covers_gt, covers_pred


def centroids(lab_compact, n):
    """(n, 2) centroid (y, x) per label 1..n."""
    if n == 0:
        return np.zeros((0, 2))
    ys, xs = np.nonzero(lab_compact)
    ls = lab_compact[ys, xs]
    cnt = np.bincount(ls, minlength=n + 1)[1:].astype(float)
    cy = np.bincount(ls, weights=ys, minlength=n + 1)[1:] / np.maximum(cnt, 1)
    cx = np.bincount(ls, weights=xs, minlength=n + 1)[1:] / np.maximum(cnt, 1)
    return np.stack([cy, cx], axis=1)


def distance_matrix(cg, cp):
    if len(cg) == 0 or len(cp) == 0:
        return np.zeros((len(cg), len(cp)))
    return np.sqrt(((cg[:, None, :] - cp[None, :, :]) ** 2).sum(-1))


def match_centroid(dist, tol):
    """Hungarian on distance; pairs further than tol are disallowed. 0-based indices."""
    if dist.size == 0:
        return np.zeros(0, int), np.zeros(0, int)
    big = 1e9
    cost = np.where(dist <= tol, dist, big)
    r, c = linear_sum_assignment(cost)
    keep = cost[r, c] < big
    return r[keep], c[keep]


def boundary_distances(gt_c, pred_c, gi, pj, pad=2):
    """(hausdorff_px, mean_boundary_dist_px) between GT object gi and pred object pj (1-based compact)."""
    from scipy import ndimage
    a, b = gt_c == gi, pred_c == pj
    ys, xs = np.nonzero(a | b)
    y0, y1 = max(ys.min() - pad, 0), ys.max() + pad + 1
    x0, x1 = max(xs.min() - pad, 0), xs.max() + pad + 1
    a, b = a[y0:y1, x0:x1], b[y0:y1, x0:x1]
    ba = a & ~ndimage.binary_erosion(a)
    bb = b & ~ndimage.binary_erosion(b)
    if not ba.any() or not bb.any():
        return np.nan, np.nan
    da = ndimage.distance_transform_edt(~ba)
    db = ndimage.distance_transform_edt(~bb)
    d_ab, d_ba = db[ba], da[bb]
    return float(max(d_ab.max(), d_ba.max())), float(np.concatenate([d_ab, d_ba]).mean())


def detection_counts(n_gt, n_pred, tp):
    """precision / recall / f1 with the spec's empty-set rules."""
    fp, fn = n_pred - tp, n_gt - tp
    if n_gt == 0:
        precision, recall = np.nan, np.nan
        f1 = np.nan if n_pred == 0 else 0.0
    elif n_pred == 0:
        precision, recall, f1 = np.nan, 0.0, 0.0
    else:
        precision, recall = tp / n_pred, tp / n_gt
        f1 = 2 * tp / (n_gt + n_pred)
    return dict(tp=tp, fp=fp, fn=fn, precision=precision, recall=recall, f1=f1)


class PairResult:
    """Everything computed once for one (GT labels, pred labels) pair; rows per setting."""

    def __init__(self, gt_lab, pred_lab, pixel_size_um=float("nan")):
        self.gt_c, self.gt_ids = compact(gt_lab)
        self.pr_c, self.pr_ids = compact(pred_lab)
        self.ng, self.np_ = len(self.gt_ids), len(self.pr_ids)
        self.iou, self.inter, self.ga, self.pa = iou_matrix(self.gt_c, self.pr_c)
        (self.splits, self.merges, self.n_pred_per_gt, self.n_gt_per_pred,
         self.covers_gt, self.covers_pred) = split_merge(self.inter, self.ga, self.pa)
        self.cg, self.cp = centroids(self.gt_c, self.ng), centroids(self.pr_c, self.np_)
        self.dist = distance_matrix(self.cg, self.cp)
        self.ps = pixel_size_um

    def split_merge_at(self, cover):
        s, m, *_ = split_merge(self.inter, self.ga, self.pa, cover)
        return s, m

    def assign(self, rule, param):
        """rule 'iou' (param = tau) or 'centroid' (param = tolerance; µm if pixel size known, else px)."""
        if rule == "iou":
            return match_one_to_one(self.iou, param)
        tol_px = param / self.ps if self.ps == self.ps else param
        return match_centroid(self.dist, tol_px)

    def rows(self, rule, param, boundary=False):
        r, c = self.assign(rule, param)
        matched_g, matched_p = set(r.tolist()), set(c.tolist())
        ps = self.ps
        out = []

        def base(gi, pj):
            ag = int(self.ga[gi]) if gi is not None else np.nan
            ap = int(self.pa[pj]) if pj is not None else np.nan
            d = float(self.dist[gi, pj]) if gi is not None and pj is not None else np.nan
            return dict(
                gt_label=int(self.gt_ids[gi]) if gi is not None else np.nan,
                pred_label=int(self.pr_ids[pj]) if pj is not None else np.nan,
                iou=float(self.iou[gi, pj]) if gi is not None and pj is not None else np.nan,
                centroid_dist_px=d, centroid_dist_um=d * ps,
                area_gt_px=ag, area_pred_px=ap,
                log2_area_ratio=float(np.log2(ap / ag)) if gi is not None and pj is not None else np.nan,
                n_pred_covering_gt=int(self.n_pred_per_gt[gi]) if gi is not None else np.nan,
                n_gt_covered_by_pred=int(self.n_gt_per_pred[pj]) if pj is not None else np.nan,
                hausdorff_px=np.nan, mean_boundary_dist_px=np.nan,
            )

        for gi, pj in sorted(zip(r.tolist(), c.tolist(), strict=True)):
            row = base(gi, pj)
            row["match_type"] = "TP"
            if boundary:
                row["hausdorff_px"], row["mean_boundary_dist_px"] = boundary_distances(
                    self.gt_c, self.pr_c, gi + 1, pj + 1)
            out.append(row)
        for gi in range(self.ng):
            if gi in matched_g:
                continue
            row = base(gi, None)
            merged = np.any(self.covers_pred[gi] & (self.n_gt_per_pred >= 2))
            row["match_type"] = "merge_member" if merged else "missed"
            out.append(row)
        for pj in range(self.np_):
            if pj in matched_p:
                continue
            row = base(None, pj)
            split = np.any(self.covers_gt[:, pj] & (self.n_pred_per_gt >= 2))
            row["match_type"] = "split_member" if split else "spurious"
            out.append(row)
        return out, len(r)
