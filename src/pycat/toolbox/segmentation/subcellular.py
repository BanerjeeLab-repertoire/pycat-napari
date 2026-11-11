"""Subcellular-object segmentation - the orchestrator, split out of segmentation_tools (1.6.243).

segment_subcellular_objects wires the families together per cell: FZ binarization -> puncta refinement
(the SNR/kurtosis/contrast gate) -> the absolute-intensity punctate-signal gate, honouring the punctate_gate
/ image_stats controls; run_ is the viewer entry point; compare_segmentation_speed A/B-times the fast vs
slow refiner via _segment_core. Moved VERBATIM - no threshold or operation-order change. With this move
segmentation_tools.py becomes a PURE re-export shim over the toolbox/segmentation/ package. Imports the
puncta / fz / intensity / morphology families it composes.
"""
from __future__ import annotations

import math
import numpy as np
import skimage as sk
import pandas as pd
from pycat.utils.tag_registry import tags_layer
from pycat.utils.notify import show_info as napari_show_info
from pycat.utils.notify import show_warning as napari_show_warning
from pycat.utils.general_utils import dtype_conversion_func, check_contrast_func
from pycat.toolbox.image_processing_tools import rb_gaussian_bg_removal_with_edge_enhancement
from pycat.toolbox.segmentation.puncta_refinement import puncta_refinement_func
from pycat.toolbox.segmentation.fz import fz_segmentation_with_second_pass
from pycat.toolbox.segmentation.intensity import cell_has_punctate_signal, compute_image_intensity_stats
from pycat.toolbox.segmentation.morphology import cell_mask_stretching
from pycat.toolbox.segmentation.object_scale import (
    object_scale_spectrum, recommend_working_scales)
from pycat.toolbox.segmentation.reconcile import reconcile_scales
from pycat.toolbox.segmentation.boundary_refit import (BOUNDARY_LEVEL, refit_object_boundaries,
                                                       refit_regional_boundaries)
from pycat.kernel import OperationService


def _segment_one_scale(enhanced_crop, orig_crop, proc_crop, mask_crop, ball_radius,
                       min_spot_radius, refine_fast, refinement_kwargs, second_pass=False):
    """One band-pass scale, start to finish: FZ binarisation then the refinement gate.

    Split out so the SECOND (large-object) pass runs the identical code path as the
    first rather than a parallel copy of it — the divergence that let the CNR fix
    live in one refinement filter and not the other (see `puncta_refinement`) is
    exactly what a second hand-written pass would reintroduce.
    """
    puncta_mask = fz_segmentation_with_second_pass(
        enhanced_crop, mask_crop, ball_radius,
        rim_close_radius=4 * ball_radius, raw_img=orig_crop, second_pass=second_pass)
    refined = puncta_refinement_func(
        orig_crop, proc_crop, puncta_mask, mask_crop,
        min_spot_radius=min_spot_radius, fast=refine_fast, **refinement_kwargs)
    return puncta_mask, refined


def _large_object_pass(orig_crop, proc_crop, mask_crop, ball_radius,
                       min_spot_radius, refine_fast, refinement_kwargs, second_pass=False):
    """The added pass for objects the primary scale cannot see.

    It re-derives its OWN enhanced image from the RAW crop at the larger radius
    rather than reusing the primary pass's `bg_removed_crop`. That is the whole
    point: `bg_removed_crop` is the band-pass that suppressed these objects, so
    re-thresholding it at a different radius would not bring them back. Running
    `rb_gaussian_bg_removal_with_edge_enhancement` again at the large radius puts
    the pass-band around the large objects instead.
    """
    enhanced = rb_gaussian_bg_removal_with_edge_enhancement(
        orig_crop, ball_radius, mask_crop)
    if check_contrast_func(enhanced):
        empty = np.zeros(mask_crop.shape, dtype=bool)
        return empty, empty
    return _segment_one_scale(enhanced, orig_crop, proc_crop, mask_crop, ball_radius,
                              min_spot_radius, refine_fast, refinement_kwargs, second_pass)


def _drop_halo_fragments(refined, orig_crop, mask_crop, box, boundary_source, ring_rejected):
    """Remove this cell's halo fragments from ``refined``; record them in ``ring_rejected`` and clear
    their provenance. Every other object is returned exactly as it was."""
    from pycat.toolbox.segmentation.halo import reject_halo_fragments
    refined = np.asarray(refined, dtype=bool)
    free = mask_crop.astype(bool) & ~refined
    background = float(np.percentile(orig_crop[free], 20)) if free.any() else None
    kept, halo = reject_halo_fragments(refined, orig_crop, background=background)
    r0, r1, c0, c1 = box
    if halo.any():
        if boundary_source is not None:
            boundary_source[r0:r1, c0:c1][halo] = 0
        if ring_rejected is not None:
            ring_rejected[r0:r1, c0:c1] |= halo
    return kept


@tags_layer('subcellular_segment', role='labels', inputs=('image',),
            summary='Subcellular object segmentation within cells')
def segment_subcellular_objects(original_image, pre_processed_image, cell_mask, cell_label, ball_radius, cell_df=None,
                                kurtosis_threshold=-3.0, local_snr_threshold=1.0, global_snr_threshold=1.0,
                                intensity_hwhm_scale=1.17, max_area_fraction=0.25, min_spot_radius=2,
                                crop_to_cell=True, refine_fast=None,
                                image_stats=None, punctate_gate=True,
                                punctate_gate_sigma=5.0, punctate_gate_abs_sigma=3.0,
                                multiscale=True, boundary_refit=True, refit_level=0.5,
                                boundary_mode='level', boundary_source=None, second_pass=False,
                                transfected_route=False, ring_rejection=False, ring_rejected=None,
                                scale_reconciliation=False, object_contrast=False):
    """
    Segments and refines subcellular objects within a specified cell mask from microscopy images.
    The function uses pre-processed images and cell-specific metrics to remove background, enhance
    edges, and segment objects like puncta. It then refines the segmentation based on image quality
    metrics such as kurtosis and signal-to-noise ratio (SNR).

    Parameters
    ----------
    original_image : numpy.ndarray
        The original microscopy image before any processing.
    pre_processed_image : numpy.ndarray
        The image after pre-processing steps, ready for segmentation.
    cell_mask : numpy.ndarray
        A binary mask representing a single cell within which objects are to be segmented.
    cell_label : int or float
        The label identifying the current cell within `cell_df` or used for reporting.
    ball_radius : float
        The radius used in background removal and edge enhancement algorithms.
    cell_df : pandas.DataFrame, optional
        A DataFrame containing cell-specific metrics such as kurtosis and SNR. Default is None.
    multiscale : bool, optional
        Measure which object scales are actually in this cell (`object_scale`) and, when the
        image says large objects are present alongside small ones, run a SECOND segmentation
        pass at the larger scale and add its objects. Default True. This is ADDITIVE — the
        primary pass still runs at the caller's `ball_radius`, unchanged — so it can only
        recover objects, never remove one. Set False for the single-scale behaviour.
    boundary_refit : bool, optional
        Re-place each surviving object's edge at its own half-maximum contour in the RAW
        image (`boundary_refit`), instead of leaving it wherever the band-pass happened to
        cross a local threshold. Default True. See that module for why the un-refitted size
        is a property of `ball_radius` rather than of the object.
    refit_level : float, optional
        Contour level for the re-fit, as a fraction from an object's local background to its
        own peak. Default 0.5 (half maximum).
    boundary_mode : {'level', 'regional'}, optional
        'level' (default): the ``refit_level`` contour for every object. 'regional': each object
        keeps a regional boundary when it is condensate-like and its ``refit_level`` contour
        otherwise, with objects kept apart (`boundary_refit.refit_regional_boundaries`). The 2D
        cellular fluorescence workflow (`run_segment_subcellular_objects`, batch replay) uses
        'regional'; the other callers of this function keep 'level'.
    second_pass : bool, optional
        Segment again with the first pass's objects masked, to find dim objects a brighter
        neighbour hid (`fz.fz_segmentation_with_second_pass`). Default False here; the 2D
        cellular fluorescence workflow turns it on.
    transfected_route : bool, optional
        Let the punctate gate also pass a clearly transfected cell whose peak stands far above
        its pixel noise (`intensity._transfected_punctate_evidence`). Default False here; the
        2D cellular fluorescence workflow turns it on.
    boundary_source : numpy.ndarray, optional
        Full-size uint8 array owned by the caller; receives which boundary each object kept
        (`boundary_refit.BOUNDARY_REGIONAL` / `BOUNDARY_LEVEL`), for the results table.
    ring_rejection : bool, optional
        Remove optical halo fragments -- thin, dim arcs at a constant standoff outside a brighter
        object (`halo.find_halo_fragments`) -- leaving every other object's mask untouched.
        Default False here; the 2D cellular fluorescence workflow turns it on.
    scale_reconciliation : bool, optional
        Fold each coarse detection pass in object by object (`reconcile.reconcile_scales`) instead of
        a plain union: a coarse object overlapping one primary detection replaces it, one overlapping
        several is discarded. Removes the split and the merge the union makes. Default False here;
        the 2D cellular fluorescence workflow turns it on.
    ring_rejected : numpy.ndarray, optional
        Full-size bool array owned by the caller; receives the removed fragments, for the results
        table and overlay.

    Returns
    -------
    refined_puncta_mask : numpy.ndarray
        The refined binary mask of segmented subcellular objects.
    puncta_mask : numpy.ndarray
        The initial binary mask of segmented subcellular objects before refinement.

    Notes
    -----
    This function applies background removal and edge enhancement before segmenting objects.
    It assesses the quality of segmentation using contrast checks and refines the segmentation
    through a separate refinement function to ensure accurate object detection.

    ── Why there is more than one scale ────────────────────────────────────────────────
    Every scale in this path descends from `ball_radius`, which descends from ONE line the
    user drew across ONE object. Measured against constructed ground truth
    (`benchmarks/condensate_scale.py`), a field mixing 3-8 px and 11-20 px objects segmented
    at the `ball_radius` a user would derive from the small population detects 95-99% of the
    small objects and **0-18% of the large ones** — they are not mis-sized, they are absent.
    `multiscale` is the fix for that, and `boundary_refit` is the fix for the sizes of what
    is found. Both are measurements the pipeline makes for itself rather than parameters the
    user has to get right.
    """
    # Convert images to float32 for consistent processing
    original_img = dtype_conversion_func(original_image, 'float32')
    pre_processed_img = dtype_conversion_func(pre_processed_image, 'float32')
    cell_mask = cell_mask.astype(bool)  # Ensure mask is boolean

    # ── Processing region ────────────────────────────────────────────────
    # crop_to_cell=True (default) processes only the cell's bounding box plus a
    # context margin, instead of the whole frame masked to one cell. This is the
    # main speedup for multi-cell images: with N cells each occupying a fraction
    # of the frame, whole-frame-per-cell processing is ~N× redundant.
    #
    # The context-dependent operations  --  Gaussian background removal
    # (σ≈2·ball_radius, ~3σ support) and CLAHE (kernel≈4·ball_radius)  --  need
    # enough surrounding pixels to match whole-image results near the cell edge.
    # A margin of 6·ball_radius makes the cropped result numerically IDENTICAL to
    # whole-image inside the cell (verified on real data: max diff 0.0, corr
    # 1.000 at pad=6·br, vs measurable edge error at pad=1·br). This is why the
    # earlier 1·ball_radius crop was distrusted and left off by default; the
    # larger margin removes that concern while retaining most of the speedup.
    if crop_to_cell:
        rows = np.any(cell_mask, axis=1)
        cols = np.any(cell_mask, axis=0)
        row_idx = np.where(rows)[0]
        col_idx = np.where(cols)[0]
        if row_idx.size == 0 or col_idx.size == 0:
            # The cell mask is empty in this frame (e.g. a cell present in the
            # union label set but absent from this time-point). There is nothing
            # to segment — return empty results instead of crashing on the
            # np.where(...)[[0, -1]] index.
            _empty = np.zeros(cell_mask.shape, dtype=bool)
            return _empty, _empty
        r0, r1 = row_idx[[0, -1]]
        c0, c1 = col_idx[[0, -1]]
        pad = int(math.ceil(6 * ball_radius))
        r0p = max(0, r0 - pad);  r1p = min(cell_mask.shape[0], r1 + pad + 1)
        c0p = max(0, c0 - pad);  c1p = min(cell_mask.shape[1], c1 + pad + 1)
    else:
        r0p, r1p = 0, cell_mask.shape[0]
        c0p, c1p = 0, cell_mask.shape[1]

    orig_crop  = original_img[r0p:r1p, c0p:c1p]
    proc_crop  = pre_processed_img[r0p:r1p, c0p:c1p]
    mask_crop  = cell_mask[r0p:r1p, c0p:c1p]

    # ── The ABSOLUTE-INTENSITY gate. It must run BEFORE the contrast steps. ─────
    #
    # ``check_contrast_func`` **cannot catch this**: it inspects the image AFTER the
    # contrast-maximising steps (per-cell CLAHE, background removal), so it essentially
    # **never fires**. This gate runs BEFORE them, on the raw intensity image, and is
    # **the only place in the chain where absolute brightness is still available.**
    #
    # Restored after Meet reported spurious puncta returning and sent the file that
    # worked. The tree had regressed and lost it.
    if punctate_gate:
        has_signal, gate_info = cell_has_punctate_signal(
            orig_crop, mask_crop, image_stats=image_stats,
            n_sigma=punctate_gate_sigma, abs_n_sigma=punctate_gate_abs_sigma,
            min_spot_radius=min_spot_radius, transfected_route=transfected_route)
        if not has_signal:
            napari_show_info(
                f"Cell {cell_label}: no punctate signal above the absolute "
                f"intensity floor (largest blob {gate_info['largest_blob_px']}px "
                f"< {gate_info['min_area_px']}px required; peak z="
                f"{gate_info['z_local']:.1f} sigma). Skipping -- no puncta.")
            _empty = np.zeros(cell_mask.shape, dtype=bool)
            return _empty, _empty

    # Initialize a flag indicating whether to perform background removal
    perform_bg_removal = True
    # Check if conditions are met to potentially skip background removal
    if cell_df is not None and not cell_df.empty:
        cell_kurt = cell_df.loc[cell_df['label'] == cell_label, 'img_kurtosis'].values
        cell_gaussian_snr = cell_df.loc[cell_df['label'] == cell_label, 'gaussian_snr_estimate'].values
        if np.isnan(cell_kurt[0]) or cell_gaussian_snr[0] < 1.0:
            perform_bg_removal = False

    # Perform background removal on the cropped ROI.
    # If the pre-processed image already has a sparse, peaked intensity
    # distribution (median of non-zero pixels < 0.05 after normalisation),
    # the input has already been LoG/DoG enhanced and CLAHE normalised  -- 
    # running rb_gaussian_bg_removal on top would subtract the nucleoplasm
    # baseline and collapse the noise floor to zero (NaN SNR). In that case
    # we use the preprocessed image directly, as it is already optimal for
    # Felzenszwalb segmentation.
    if perform_bg_removal:
        _proc_norm = proc_crop.astype(np.float32)
        _pmax = float(_proc_norm.max())
        if _pmax > 0:
            _proc_norm = _proc_norm / _pmax
        _nz = _proc_norm[(_proc_norm > 0.001) & mask_crop]
        _already_enhanced = (len(_nz) > 10 and float(np.median(_nz)) < 0.05)
        if _already_enhanced:
            # Input is LoG/CLAHE preprocessed  --  background is already near-zero.
            # Apply a light CLAHE pass only to ensure consistent dynamic range
            # for Felzenszwalb, without any subtractive background removal.
            from pycat.toolbox.image_processing_tools import _safe_equalize_adapthist
            import math as _math
            _ks = max(8, _math.ceil(ball_radius * 4))
            bg_removed_crop = _safe_equalize_adapthist(
                _proc_norm, kernel_size=_ks, clip_limit=0.005).astype(np.float32)
        else:
            bg_removed_crop = rb_gaussian_bg_removal_with_edge_enhancement(
                proc_crop, ball_radius, mask_crop)
    else:
        bg_removed_crop = np.zeros_like(orig_crop)

    # Check for contrast after bg removal
    contrast_flag = check_contrast_func(bg_removed_crop)
    if contrast_flag:
        napari_show_info(f"Cell {cell_label} has low contrast, likely has no puncta...")
        puncta_mask = np.zeros_like(cell_mask)
        refined_puncta_mask = np.zeros_like(cell_mask)
    else:
        # Segment and refine on the cropped ROI. rim_close_radius is generous (vs. the 5px
        # default used when raw_img is None) because raw_img makes that safe: the raw-image
        # rim-brightness check in _bridge_fragmented_rims rejects any bridge a wider closing
        # reaches that isn't real physical continuity, regardless of how far it reaches.
        puncta_mask_crop = fz_segmentation_with_second_pass(
            bg_removed_crop, mask_crop, ball_radius,
            rim_close_radius=4 * ball_radius, raw_img=orig_crop, second_pass=second_pass)
        # ── Pass the thresholds ON. They used to stop here. ────────────────────
        #
        # This call took `min_spot_radius` and `fast` and DROPPED the other five —
        # kurtosis_threshold, local_snr_threshold, global_snr_threshold,
        # intensity_hwhm_scale, max_area_fraction. They are accepted by this
        # function, threaded down from `run_segment_subcellular_objects`, and were
        # then silently discarded here; `puncta_refinement_func` fell back to its
        # own defaults.
        #
        # Those defaults are IDENTICAL to this function's (-3.0, 1.0, 1.0, 1.17,
        # 0.25), which is exactly why nobody saw it: at defaults the bug is
        # invisible. It only bites when a user CHANGES a threshold — at which point
        # their control silently does nothing and the refinement keeps using -3.0.
        #
        # Same class as the dead SNR gate (1.5.416): a consequential decision made
        # without telling anyone. A UI control that does not reach the code it names
        # is worse than no control, because it looks like it worked.
        _refinement_kwargs = dict(
            kurtosis_threshold=kurtosis_threshold,
            local_snr_threshold=local_snr_threshold,
            global_snr_threshold=global_snr_threshold,
            intensity_hwhm_scale=intensity_hwhm_scale,
            max_area_fraction=max_area_fraction,
            object_contrast=object_contrast)
        refined_puncta_mask_crop = puncta_refinement_func(
            orig_crop, proc_crop, puncta_mask_crop, mask_crop,
            min_spot_radius=min_spot_radius, fast=refine_fast,
            **_refinement_kwargs)

        # ── The scales the IMAGE says are here, not the one line the user drew ──
        #
        # Purely ADDITIVE: the primary pass above already ran at the caller's
        # `ball_radius` and its result is untouched. A second pass is added only
        # when the measured spectrum says there is a large population the primary
        # band-pass cannot see — which is a detection failure, not a sizing one
        # (see this function's Notes and `object_scale`).
        if multiscale:
            _plan = recommend_working_scales(
                object_scale_spectrum(orig_crop, mask_crop),
                measured_object_radius=ball_radius / 1.5)
            if _plan['multiscale'] or _plan['disagreement']:
                napari_show_info(f"Cell {cell_label}: {_plan['reason']}")
            for _br in _plan['ball_radii'][1:]:
                _p2, _r2 = _large_object_pass(
                    orig_crop, proc_crop, mask_crop, _br, min_spot_radius,
                    refine_fast, _refinement_kwargs, second_pass)
                if scale_reconciliation:
                    puncta_mask_crop = reconcile_scales(puncta_mask_crop, _p2, orig_crop)
                    refined_puncta_mask_crop = reconcile_scales(refined_puncta_mask_crop, _r2, orig_crop)
                else:
                    puncta_mask_crop = puncta_mask_crop.astype(bool) | _p2.astype(bool)
                    refined_puncta_mask_crop = (refined_puncta_mask_crop.astype(bool)
                                                | _r2.astype(bool))

        # ── The EDGE, measured on the raw image rather than inherited from the
        # band-pass. Identity is already decided above; this only moves boundaries.
        if boundary_refit:
            source = boundary_source[r0p:r1p, c0p:c1p] if boundary_source is not None else None
            if boundary_mode == 'regional':
                refined_puncta_mask_crop = refit_regional_boundaries(
                    orig_crop, refined_puncta_mask_crop, mask_crop, ball_radius,
                    level=refit_level, source_out=source, join_split_objects=scale_reconciliation)
            else:
                refined_puncta_mask_crop = refit_object_boundaries(
                    orig_crop, refined_puncta_mask_crop, mask_crop, level=refit_level)
                if source is not None:
                    source[refined_puncta_mask_crop.astype(bool)] = BOUNDARY_LEVEL
        if ring_rejection:
            refined_puncta_mask_crop = _drop_halo_fragments(
                refined_puncta_mask_crop, orig_crop, mask_crop, (r0p, r1p, c0p, c1p),
                boundary_source, ring_rejected)

        # Paste cropped results back into full-size output arrays
        puncta_mask = np.zeros_like(cell_mask)
        refined_puncta_mask = np.zeros_like(cell_mask)
        puncta_mask[r0p:r1p, c0p:c1p] = puncta_mask_crop
        refined_puncta_mask[r0p:r1p, c0p:c1p] = refined_puncta_mask_crop

    return refined_puncta_mask, puncta_mask

def _show_rejected_halos(viewer, ring_rejected):
    """The removed halo fragments, in one distinct colour, so a count difference is visible and a user
    can see what was taken out (and disagree)."""
    n = int(sk.measure.label(ring_rejected).max())
    if n:
        viewer.add_image(ring_rejected.astype(np.float32), name=f"Rejected Halo Fragments ({n})",
                         colormap='magenta', blending='additive', opacity=0.8)
        napari_show_info(f"Removed {n} optical halo fragment(s) -- shown in magenta; untick "
                         f"'Reject optical halo fragments' to keep them.")


BELOW_FLOOR_LAYER = "Below Contrast Floor"


def show_below_floor(viewer, below):
    """Objects under the contrast floor, in one muted colour: still visible, so the population at the
    margin can be judged as the slider moves (dropping them to invisible would hide exactly that)."""
    data = (np.asarray(below) > 0).astype(np.float32)
    if BELOW_FLOOR_LAYER in viewer.layers:
        viewer.layers[BELOW_FLOOR_LAYER].data = data
    else:
        viewer.add_image(data, name=BELOW_FLOOR_LAYER, colormap='red', blending='additive', opacity=0.35)


def _split_at_contrast_floor(viewer, data_instance, labels, original_image, cell_masks, on, floor):
    """Measure every object's local CNR once and split at the floor (`segmentation.contrast_floor`);
    returns the objects above it, and shows the ones below."""
    from pycat.toolbox.segmentation.contrast_floor import CONTRAST_FLOOR_DEFAULT
    floor = CONTRAST_FLOOR_DEFAULT if floor is None else float(floor)
    OperationService.produce(
        'contrast_floor.measure',
        {'data_instance': data_instance, 'labels': labels, 'raw': original_image, 'cell_labels': cell_masks})
    above, below = OperationService.produce(
        'contrast_floor.apply', {'data_instance': data_instance, 'floor': floor, 'apply': on})
    show_below_floor(viewer, below)
    n_below = int(len(np.unique(below)) - 1)
    if n_below:
        napari_show_info(f"{n_below} object(s) below the contrast floor (local CNR {floor:g}) -- shown in "
                         f"red; move the floor slider to review them.")
    return above


# The settings the 2D cellular fluorescence workflow segments condensates with (the GUI runner's defaults,
# below). The time-series workflow uses the same dict, so a movie frame is segmented exactly as a 2D image.
CELLULAR_2D_SETTINGS = dict(
    kurtosis_threshold=-3.0, local_snr_threshold=1.0, global_snr_threshold=1.0,
    intensity_hwhm_scale=1.17, max_area_fraction=0.25, min_spot_radius=2,
    punctate_gate=True, punctate_gate_sigma=5.0, punctate_gate_abs_sigma=3.0,
    multiscale=True, boundary_refit=True, refit_level=0.5, boundary_mode='regional',
    second_pass=True, transfected_route=True, ring_rejection=True, scale_reconciliation=True,
    object_contrast=False)


def segment_condensates_in_cells(original_image, pre_processed_image, cell_masks, ball_radius, cell_df=None,
                                 stretch=True, on_cell=None, **settings):
    """The 2D cellular condensate segmentation of one image, every cell, with no viewer.

    What `run_segment_subcellular_objects` does between reading its layers and adding its results: the
    per-cell contrast stretch, the absolute background measured once on the raw image, then
    `segment_subcellular_objects` cell by cell with ``settings`` (`CELLULAR_2D_SETTINGS` for any key not
    given), and the rejected halo fragments removed. The contrast floor is NOT applied here -- the GUI keeps
    its measurement for the floor slider; headless callers use `contrast_floor.object_local_cnr`.

    ``stretch=False`` skips the per-cell stretch (the GUI's no-cell-mask fallback). ``on_cell(i, n, label)`` is
    called before each cell, for progress.

    Returns a dict: ``puncta`` / ``refined`` (bool masks before / after refinement), ``boundary_source``
    (uint8, which boundary each object kept), ``ring_rejected`` (bool, the removed halo fragments).
    """
    kw = {**CELLULAR_2D_SETTINGS, **settings}
    CMS_img = cell_mask_stretching(pre_processed_image, cell_masks) if stretch else np.asarray(pre_processed_image).copy()
    unique_labels = np.unique(cell_masks)
    unique_labels = unique_labels[unique_labels != 0]

    # ── Measure the ABSOLUTE background ONCE, before any per-cell renormalisation ──
    #
    # This is what lets ``segment_subcellular_objects`` tell **"this cell is empty"** apart
    # from **"this cell's noise has been stretched to look like signal"** — a distinction that
    # is destroyed the moment per-cell CLAHE runs, because it normalises every cell to unit
    # maximum.
    image_stats = None
    if kw['punctate_gate']:
        image_stats = compute_image_intensity_stats(
            original_image, cell_masks, smooth_sigma=max(0.5, kw['min_spot_radius'] / 2.0))

    total_puncta_mask = np.zeros(cell_masks.shape, dtype=bool)
    total_refined_puncta_mask = np.zeros(cell_masks.shape, dtype=bool)
    boundary_source = np.zeros(cell_masks.shape, dtype=np.uint8)
    ring_rejected = np.zeros(cell_masks.shape, dtype=bool)
    for i, label in enumerate(unique_labels):
        if on_cell is not None:
            on_cell(i, len(unique_labels), label)
        refined_puncta_mask, puncta_mask = segment_subcellular_objects(
            np.array(original_image, copy=True), CMS_img.copy(), cell_masks == label, label, ball_radius, cell_df,
            image_stats=image_stats, boundary_source=boundary_source, ring_rejected=ring_rejected, **kw)
        total_puncta_mask |= puncta_mask.astype(bool)
        total_refined_puncta_mask |= refined_puncta_mask.astype(bool)

    total_puncta_mask &= ~ring_rejected          # a rejected halo fragment is gone from both layers
    return {'puncta': total_puncta_mask, 'refined': total_refined_puncta_mask,
            'boundary_source': boundary_source, 'ring_rejected': ring_rejected}


def run_segment_subcellular_objects(pre_processed_image_layer, original_image_layer, data_instance, viewer,
                                    kurtosis_threshold=-3.0, local_snr_threshold=1.0, global_snr_threshold=1.0,
                                    intensity_hwhm_scale=1.17, max_area_fraction=0.25, min_spot_radius=2,
                                    punctate_gate=True, punctate_gate_sigma=5.0,
                                    punctate_gate_abs_sigma=3.0,
                                    multiscale=True, boundary_refit=True, refit_level=0.5,
                                    boundary_mode='regional', second_pass=True,
                                    transfected_route=True, ring_rejection=True,
                                    contrast_floor_on=True, contrast_floor=None,
                                    scale_reconciliation=True, object_contrast=False):
    """
    Orchestrates the segmentation and refinement of subcellular objects across all cells
    in an image. It utilizes the napari viewer for visualization and operates on pre-processed
    and original images to detect and refine objects such as puncta within cell masks.

    Parameters
    ----------
    import napari
    pre_processed_image_layer : napari.layers.Image
        The pre-processed image layer, ready for segmentation.
    original_image_layer : napari.layers.Image
        The original image layer before any processing.
    data_instance : object
        An instance containing a data repository with necessary parameters such as ball_radius.
    viewer : napari.Viewer
    """
    # Guard: if ball_radius is still at the hardcoded default (75) it almost
    # certainly means the user has not run Step 2 (Measure Line) since the last
    # Save & Clear. A default ball_radius of 75 is correct only for objects
    # ~100 px in diameter; for typical condensates (~5-20 px) it makes the CLAHE
    # kernel and local threshold window so large relative to the objects that
    # segmentation returns 0 objects. Warn and abort so the user knows what to do
    # rather than getting a confusing "0 objects after refinement" message.
    _br = data_instance.data_repository.get('ball_radius', 75)
    _os = data_instance.data_repository.get('object_size', 50)
    _DEFAULT_BR = 75
    _DEFAULT_OS = 50
    if abs(_br - _DEFAULT_BR) < 1 and abs(_os - _DEFAULT_OS) < 1:
        napari_show_warning(
            "Condensate segmentation: ball_radius is still at the default value "
            f"({_DEFAULT_BR} px), which means Step 2  --  Measure Line has not been run "
            "since the last Save & Clear.\n\n"
            "Please draw lines over a condensate and a cell in the viewer and click "
            "'Measure Line(s)' (Step 2) before segmenting. Using the default "
            f"ball_radius={_DEFAULT_BR} on small condensates will produce 0 objects."
        )
        return

    # Retrieve the data from the image layers and data instance
    original_image = original_image_layer.data
    pre_processed_image = pre_processed_image_layer.data
    ball_radius = data_instance.data_repository['ball_radius']

    # Labeled Cell Mask is created by the cell analyzer, if it is not in the viewer the function
    # will run on the entire image, however this is not the desired behavior hence we warn the user
    stretch = 'Labeled Cell Mask' in viewer.layers
    if stretch:
        cell_masks = viewer.layers['Labeled Cell Mask'].data # Get the labeled cell mask
        cell_df = data_instance.get_data('cell_df', pd.DataFrame()) # Get the cell_df if it is available
    else:
        cell_masks = np.ones_like(original_image).astype(int) # Create a dummy cell mask to run on the entire image
        cell_masks[0:2, 0:2] = 0 # Ensure there are 2 labels for the cell mask
        cell_df = pd.DataFrame() # Create cell_df since we assume it is not available because it is created by the cell analyzer too
        napari_show_warning("Warning: This function is intended to be used after running Cell Analyzer.\n"
              "Ignore this warning if you intend on segmenting the entire image.\n"
              "Note that this may cause unintended behavior."
              )

    # Every cell, segmented as `segment_condensates_in_cells` does it (the time-series workflow calls the
    # same function, so a movie frame and a 2D image are segmented identically).
    seg = OperationService.produce(
        'subcellular_segment.in_cells',
        {'original_image': original_image, 'pre_processed_image': pre_processed_image, 'cell_masks': cell_masks,
         'ball_radius': ball_radius, 'cell_df': cell_df},
        {'stretch': stretch,
         'on_cell': lambda i, n, label: napari_show_info(f"Processing cell... {label} of {n}"),
         'kurtosis_threshold': kurtosis_threshold, 'local_snr_threshold': local_snr_threshold,
         'global_snr_threshold': global_snr_threshold, 'intensity_hwhm_scale': intensity_hwhm_scale,
         'max_area_fraction': max_area_fraction, 'min_spot_radius': min_spot_radius,
         'punctate_gate': punctate_gate, 'punctate_gate_sigma': punctate_gate_sigma,
         'punctate_gate_abs_sigma': punctate_gate_abs_sigma, 'multiscale': multiscale,
         'boundary_refit': boundary_refit, 'refit_level': refit_level, 'boundary_mode': boundary_mode,
         'second_pass': second_pass, 'transfected_route': transfected_route, 'ring_rejection': ring_rejection,
         'scale_reconciliation': scale_reconciliation, 'object_contrast': object_contrast})
    total_puncta_mask, total_refined_puncta_mask = seg['puncta'], seg['refined']
    ring_rejected = seg['ring_rejected']

    # Which boundary each object kept, for the condensate table (`puncta_analysis_func`).
    data_instance.data_repository['boundary_source_map'] = seg['boundary_source']
    data_instance.data_repository['ring_rejected_map'] = ring_rejected

    # Count DISTINCT objects via connected components, not the boolean max.
    # total_refined_puncta_mask is a boolean OR-accumulation across cells, so its
    # .max() is always 1 when any object exists  --  it reports "at least one pixel
    # set", not the object count. Label the mask to count and to give each object
    # a unique id for downstream analysis.
    labeled_total_puncta = sk.measure.label(total_puncta_mask.astype(bool))
    labeled_total_refined = sk.measure.label(total_refined_puncta_mask.astype(bool))
    n_condensates = int(labeled_total_refined.max())
    if n_condensates == 0:
        # The Kurtosis/SNR/Intensity-scale thresholds this message used to suggest tuning are
        # all PER-OBJECT conditions in puncta_refinement_func -- they never run for a cell the
        # punctate gate (cell_has_punctate_signal, above) already skipped as "empty", using
        # RAW, pre-enhancement intensity. A cell with real but statistically weak raw signal
        # (peak just under punctate_gate_sigma/punctate_gate_abs_sigma) was unconditionally
        # dropped with no visible knob to loosen, and this message pointed at thresholds that
        # could not have helped. Reported by Meet Raval: "0 objects", console showing "no
        # punctate signal above the absolute intensity floor" for the only cell in frame.
        gate_note = (
            "  • The whole-cell punctate gate skipped every cell before refinement even ran\n"
            "    (console shows 'no punctate signal above the absolute intensity floor' or\n"
            "    'has low contrast') -- lower 'Punctate gate — local/absolute (×σ)' under\n"
            "    'Show refinement parameters', or uncheck 'Punctate gate enabled' as a last resort.\n"
            if punctate_gate else "")
        napari_show_warning(
            "Condensate segmentation found 0 objects after refinement filtering.\n"
            "Possible causes:\n"
            f"{gate_note}"
            "  • The image has not been preprocessed  --  run Pre-process and Background Removal first.\n"
            "  • Per-object thresholds are too strict FOR CELLS THE GATE ABOVE LET THROUGH  --  try\n"
            "    lowering Kurtosis threshold (e.g. -5), Local/Global SNR thresholds (e.g. 0.5), or the\n"
            "    Intensity scale (e.g. 0.8).\n"
            "  • The wrong image layer is selected in the dropdown  --  check both dropdowns point to\n"
            "    the correct pre-processed and raw layers.\n"
            "No mask layers were added to avoid cluttering the viewer with empty results."
        )
        return
    _puncta_layer = viewer.add_labels(labeled_total_puncta, name="Total Puncta Mask")
    above = _split_at_contrast_floor(viewer, data_instance, labeled_total_refined, original_image,
                                     cell_masks, contrast_floor_on, contrast_floor)
    _refined_layer = viewer.add_labels(above, name="Total Refined Puncta Mask")
    # Record lineage: both masks were produced by segment_subcellular_objects FROM the pre-processed
    # image, so downstream steps and the resolver can trace them back to their source image.
    from pycat.utils.tag_registry import tag_from_operation
    tag_from_operation(_puncta_layer, segment_subcellular_objects, source_layer=pre_processed_image_layer)
    tag_from_operation(_refined_layer, segment_subcellular_objects, source_layer=pre_processed_image_layer)
    _show_rejected_halos(viewer, ring_rejected)
    napari_show_info(
        f"Condensate segmentation complete: {n_condensates} objects found.")


def _segment_core(pre_processed_image, original_image, cell_masks, cell_df, ball_radius,
                  kurtosis_threshold=-3.0, local_snr_threshold=1.0, global_snr_threshold=1.0,
                  intensity_hwhm_scale=1.17, max_area_fraction=0.25, min_spot_radius=2,
                  fast=True):
    """
    Viewer-free core of the per-cell condensate segmentation loop. Returns
    (labeled_total_puncta, labeled_total_refined). Used both by the interactive
    runner and by the speed-comparison helper so the two never drift.

    `multiscale` and `boundary_refit` are OFF here: this core exists to time and
    compare the two refinement-filter implementations against each other, and both
    of those stages run identically either way, so including them would only add
    the same constant to both timings while diluting the ratio being measured.
    """
    CMS_img = cell_mask_stretching(pre_processed_image, cell_masks)
    unique_labels = np.unique(cell_masks)[1:]
    total_puncta_mask = np.zeros_like(cell_masks, dtype=bool)
    total_refined_puncta_mask = np.zeros_like(cell_masks, dtype=bool)
    for label in unique_labels:
        contrast_stretched_img = CMS_img.copy()
        original_img = original_image.copy()
        cell_mask_holder = np.zeros_like(cell_masks)
        cell_mask_holder[cell_masks == label] = 1
        cell_mask_holder = cell_mask_holder.astype(bool)
        refined_puncta_mask, puncta_mask = segment_subcellular_objects(
            original_img, contrast_stretched_img, cell_mask_holder, label, ball_radius, cell_df,
            kurtosis_threshold=kurtosis_threshold, local_snr_threshold=local_snr_threshold,
            global_snr_threshold=global_snr_threshold, intensity_hwhm_scale=intensity_hwhm_scale,
            max_area_fraction=max_area_fraction, min_spot_radius=min_spot_radius,
            refine_fast=fast, multiscale=False, boundary_refit=False)
        total_puncta_mask += puncta_mask
        total_refined_puncta_mask += refined_puncta_mask
    return (sk.measure.label(total_puncta_mask.astype(bool)),
            sk.measure.label(total_refined_puncta_mask.astype(bool)))


def compare_segmentation_speed(pre_processed_image_layer, original_image_layer, data_instance, viewer,
                               kurtosis_threshold=-3.0, local_snr_threshold=1.0, global_snr_threshold=1.0,
                               intensity_hwhm_scale=1.17, max_area_fraction=0.25, min_spot_radius=2):
    """
    Run condensate segmentation twice  --  once with the original refinement filter,
    once with the windowed (fast) filter  --  timing each and checking the refined
    masks are identical. Adds the fast-path result layers and reports timings and
    equivalence via a napari notification and stdout. For the Segmentation Speed
    Comparison widget.
    """
    import time as _time
    original_image = original_image_layer.data
    pre_processed_image = pre_processed_image_layer.data
    ball_radius = data_instance.data_repository['ball_radius']

    if 'Labeled Cell Mask' in viewer.layers:
        cell_masks = viewer.layers['Labeled Cell Mask'].data
        cell_df = data_instance.get_data('cell_df', pd.DataFrame())
    else:
        cell_masks = np.ones_like(original_image).astype(int)
        cell_masks[0:2, 0:2] = 0
        cell_df = pd.DataFrame()
        napari_show_warning("No 'Labeled Cell Mask'  --  comparison will run on the whole image.")

    kw = dict(kurtosis_threshold=kurtosis_threshold, local_snr_threshold=local_snr_threshold,
              global_snr_threshold=global_snr_threshold, intensity_hwhm_scale=intensity_hwhm_scale,
              max_area_fraction=max_area_fraction, min_spot_radius=min_spot_radius)

    # Original (slow) path
    _t = _time.perf_counter()
    _, slow_refined = _segment_core(pre_processed_image, original_image, cell_masks, cell_df,
                                    ball_radius, fast=False, **kw)
    t_slow = _time.perf_counter() - _t

    # Windowed (fast) path
    _t = _time.perf_counter()
    fast_puncta, fast_refined = _segment_core(pre_processed_image, original_image, cell_masks, cell_df,
                                              ball_radius, fast=True, **kw)
    t_fast = _time.perf_counter() - _t

    # Equivalence: compare as binary foreground (labels differ in numbering only).
    identical = np.array_equal(slow_refined > 0, fast_refined > 0)
    n_slow = int(slow_refined.max()); n_fast = int(fast_refined.max())
    speedup = (t_slow / t_fast) if t_fast > 0 else float('nan')

    # Show the fast result (what production uses).
    viewer.add_labels(fast_puncta, name="Total Puncta Mask (fast)")
    viewer.add_labels(fast_refined, name="Total Refined Puncta Mask (fast)")
    if not identical:
        # Surface the difference so it can be inspected.
        diff = ((slow_refined > 0) ^ (fast_refined > 0)).astype(np.uint8)
        viewer.add_labels(diff, name="Fast vs Slow DIFF")

    msg = (f"Segmentation speed comparison:\n"
           f"  original: {t_slow:.2f} s  ({n_slow} objects)\n"
           f"  fast:     {t_fast:.2f} s  ({n_fast} objects)\n"
           f"  speedup:  {speedup:.1f}×\n"
           f"  masks identical: {identical}")
    print("[PyCAT] " + msg.replace("\n", "\n[PyCAT] "))
    napari_show_info(msg)
    return {'t_slow': t_slow, 't_fast': t_fast, 'speedup': speedup,
            'identical': identical, 'n_slow': n_slow, 'n_fast': n_fast}
