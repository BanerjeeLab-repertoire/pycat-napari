"""Consensus ground truth and its audit.

Rules:
  majority  >= 2 of 3 annotators per pixel, then skimage.measure.label
            (default connectivity = 8 in 2-D).  # from Meet's NB cell 7:
            "majority_threshold = 2", "vote_count >= majority_threshold",
            "consensus_labeled_mask = label(consensus_binary)"
  union     >= 1 of 3, then label.             (sensitivity, spec #13)
  staple    SimpleITK STAPLE on the 3 binary masks, probability >= 0.5,
            then label.                        (sensitivity, spec #13)

Pair consensus, one per expert pair (pair_<A>+<B>): the two experts with the
SAME absolute vote threshold Meet uses (>= 2 votes), i.e. a pixel both marked.
Methods are scored against the 3-expert consensus AND against every pair
consensus; the third expert is scored against each pair consensus as the human
control, so an expert and a method are always compared on an identical
reference (user's design, 2026-11-03).
"""
from __future__ import annotations

import numpy as np
from skimage.measure import label

MAJORITY_VOTES = 2          # from Meet's NB cell 7
STAPLE_THRESHOLD = 0.5
PAIR_VOTES = 2              # same absolute threshold as MAJORITY_VOTES: both experts marked it
PAIR_PREFIX = "pair_"
AUDIT_FLAG_FRACTION = 0.10  # spec: flag when consensus count differs from median annotator by >10%


def _label(binary):
    return label(binary).astype(np.int64)


def majority(masks, votes=MAJORITY_VOTES):
    v = np.sum([m > 0 for m in masks], axis=0)
    return _label(v >= votes)


def union(masks):
    return _label(np.any([m > 0 for m in masks], axis=0))


def staple(masks, threshold=STAPLE_THRESHOLD):
    import SimpleITK as sitk
    imgs = [sitk.GetImageFromArray((m > 0).astype(np.uint8)) for m in masks]
    f = sitk.STAPLEImageFilter()
    f.SetForegroundValue(1.0)
    prob = sitk.GetArrayFromImage(f.Execute(imgs))
    return _label(prob >= threshold)


def build_references(annotators: dict):
    """{reference_name: labels}. annotators: {name: labels} with all three present."""
    names = sorted(annotators)
    ms = [annotators[n] for n in names]
    refs = {n: annotators[n] for n in names}
    refs["consensus"] = majority(ms)
    refs["consensus_union"] = union(ms)
    refs["consensus_staple"] = staple(ms)
    for held in names:
        rest = [n for n in names if n != held]
        refs[pair_name(rest)] = majority([annotators[n] for n in rest], votes=PAIR_VOTES)
    return refs


def pair_name(pair):
    return PAIR_PREFIX + "+".join(sorted(pair))


def pair_refs(annotators=None):
    """Every pair reference name, for the given (or the standard) three experts."""
    import naming
    names = sorted(annotators or naming.ANNOTATORS)
    return tuple(pair_name([n for n in names if n != held]) for held in names)


def third_expert(ref, annotators=None):
    """The expert NOT in a pair reference (scored against it as the human control), else None."""
    if not ref.startswith(PAIR_PREFIX):
        return None
    import naming
    pair = set(ref[len(PAIR_PREFIX):].split("+"))
    rest = [n for n in (annotators or naming.ANNOTATORS) if n not in pair]
    return rest[0] if len(rest) == 1 else None


def n_objects(lab):
    u = np.unique(lab)
    return int((u > 0).sum())


def audit_rows(cls, cell_id, annotators, refs, consensus_meet=None):
    counts = {a: n_objects(annotators[a]) for a in sorted(annotators)}
    med = float(np.median(list(counts.values())))
    rows = []
    for a, n in counts.items():
        rows.append(dict(cell_id=cell_id, **{"class": cls}, mask=a, mask_type="annotator",
                         n_objects=n, median_annotator_n=med, rel_diff_vs_median=np.nan, flag=False))
    for r in ("consensus", "consensus_union", "consensus_staple"):
        n = n_objects(refs[r])
        rel = (n - med) / med if med else np.nan
        rows.append(dict(cell_id=cell_id, **{"class": cls}, mask=r, mask_type="consensus",
                         n_objects=n, median_annotator_n=med, rel_diff_vs_median=rel,
                         flag=bool(med and abs(rel) > AUDIT_FLAG_FRACTION)))
    for r in sorted(k for k in refs if k.startswith(PAIR_PREFIX)):
        n = n_objects(refs[r])
        rel = (n - med) / med if med else np.nan
        rows.append(dict(cell_id=cell_id, **{"class": cls}, mask=r, mask_type="pair_consensus",
                         n_objects=n, median_annotator_n=med, rel_diff_vs_median=rel,
                         flag=bool(med and abs(rel) > AUDIT_FLAG_FRACTION)))
    if consensus_meet is not None:
        same = bool(np.array_equal(consensus_meet, refs["consensus"]))
        rows.append(dict(cell_id=cell_id, **{"class": cls}, mask="consensus_meet_file",
                         mask_type="consensus", n_objects=n_objects(consensus_meet),
                         median_annotator_n=med,
                         rel_diff_vs_median=(n_objects(consensus_meet) - med) / med if med else np.nan,
                         flag=not same, identical_to_ours=same))
    return rows
