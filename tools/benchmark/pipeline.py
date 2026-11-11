"""Full run: loaders -> consensus -> reproduction -> objects -> matches ->
derived sheets -> benchmark.xlsx + csv mirror + run_metadata.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import importlib.metadata as md
import platform
import subprocess
from pathlib import Path

import consensus
import derived
import inventory
import loaders
import matching
import naming
import numpy as np
import objects
import pandas as pd
import reproduction
import synthetic_eval
import writer

SEED = 0   # no stochastic step exists; recorded so a future one inherits a fixed seed
METHODS = naming.METHODS
SWEEP_REFS = ("consensus",) + consensus.pair_refs()
HEADLINE_REFS = naming.ANNOTATORS + ("consensus_union", "consensus_staple")

MATCH_COLUMNS = ["dataset", "cell_id", "class", "reference", "source", "source_type", "match_rule",
                 "match_param", "match_param_unit", "tau", "gt_label", "pred_label", "match_type", "iou",
                 "centroid_dist_px", "centroid_dist_um", "area_gt_px", "area_pred_px", "log2_area_ratio",
                 "n_pred_covering_gt", "n_gt_covered_by_pred", "hausdorff_px", "mean_boundary_dist_px"]

SYNTHETIC_NOTE = ("not computed: the synthetic GT in this round is not instance-labelled "
                  "(values 1..10 spread over hundreds of components) and PyCAT has masks for the small "
                  "class only; regenerate synthetic data with per-object labels first (decision 2026-10-30)")


def _pairs(cell_annotators):
    """[(reference, source, source_type, settings_kind)] for one cell."""
    out = []
    for ref in SWEEP_REFS:
        for m in METHODS:
            out.append((ref, m, "method", "sweep"))
        held = consensus.third_expert(ref)
        if held is not None and held in cell_annotators:
            out.append((ref, held, "annotator", "sweep"))
    for ref in HEADLINE_REFS:
        for m in METHODS:
            out.append((ref, m, "method", "headline"))
    return out


def _settings(kind, ps_known):
    unit = "um" if ps_known else "px"
    if kind == "sweep":
        iou = [("iou", t, "iou", t) for t in matching.TAUS]
        cen = [("centroid", t, unit, np.nan) for t in matching.CENTROID_TOLS_UM]
    else:
        iou = [("iou", matching.HEADLINE_TAU, "iou", matching.HEADLINE_TAU)]
        cen = [("centroid", matching.HEADLINE_CENTROID_UM, unit, np.nan)]
    return iou + cen


def _is_headline_setting(rule, param):
    return (rule == "iou" and np.isclose(param, matching.HEADLINE_TAU)) or \
           (rule == "centroid" and np.isclose(param, matching.HEADLINE_CENTROID_UM))


def compute(cells, dataset, ps_override=None):
    obj_gt, obj_pred, match_rows, audit, sm_sens, log = [], [], [], [], [], []
    for c in cells:
        for src, ev, detail in c.log:
            log.append(dict(dataset=dataset, cell_id=c.cell_id, **{"class": c.cls}, source=src,
                            event=ev, detail=detail))
        if c.refused or len(c.annotators) < 3:
            continue
        ps = ps_override if ps_override is not None else c.pixel_size_um
        refs = consensus.build_references(c.annotators)
        audit += consensus.audit_rows(c.cls, c.cell_id, c.annotators, refs, c.consensus_meet)
        base = dict(dataset=dataset, cell_id=c.cell_id, **{"class": c.cls})
        for ref in sorted(refs):
            for o in objects.measure(refs[ref], c.raw, ps):
                obj_gt.append({**base, "reference": ref, "gt_label": o.pop("label"), **o})
        sources = {**{m: ("method", c.preds[m]) for m in c.preds},
                   **{a: ("annotator", c.annotators[a]) for a in c.annotators}}
        for s in sorted(sources):
            st, lab = sources[s]
            for o in objects.measure(lab, c.raw, ps):
                obj_pred.append({**base, "source": s, "source_type": st, "pred_label": o.pop("label"), **o})
        for ref, src, st, kind in _pairs(c.annotators):
            if src not in sources:
                continue
            pr = matching.PairResult(refs[ref], sources[src][1], ps)
            key = {**base, "reference": ref, "source": src, "source_type": st}
            for cover in matching.COVER_SENSITIVITY:
                s_, m_ = pr.split_merge_at(cover)
                sm_sens.append({**key, "cover": cover, "n_gt": pr.ng, "n_pred": pr.np_,
                                "splits": s_, "merges": m_})
            for rule, param, unit, tau in _settings(kind, ps == ps):
                rows, _ = pr.rows(rule, param, boundary=_is_headline_setting(rule, param))
                for r in rows:
                    match_rows.append({**key, "match_rule": rule, "match_param": param,
                                       "match_param_unit": unit, "tau": tau, **r})
    sort = lambda df, k: df.sort_values(k, kind="mergesort").reset_index(drop=True)  # noqa: E731
    matches = pd.DataFrame(match_rows, columns=MATCH_COLUMNS)
    matches["_side"] = np.where(matches.gt_label.notna(), 0, 1)
    matches = sort(matches, ["dataset", "class", "cell_id", "reference", "source", "match_rule",
                             "match_param", "_side", "gt_label", "pred_label"]).drop(columns="_side")
    return dict(
        matches=matches,
        objects_gt=sort(pd.DataFrame(obj_gt), ["dataset", "class", "cell_id", "reference", "gt_label"]),
        objects_pred=sort(pd.DataFrame(obj_pred), ["dataset", "class", "cell_id", "source", "pred_label"]),
        consensus_audit=pd.DataFrame(audit).assign(dataset=dataset),
        split_merge_sensitivity=sort(pd.DataFrame(sm_sens), ["dataset", "class", "cell_id", "reference",
                                                             "source", "cover"]),
        loader_log=pd.DataFrame(log, columns=["dataset", "cell_id", "class", "source", "event", "detail"]),
    )


def complete_cells(cells):
    """(class, reference) -> cells that have every method and every annotator (so pair refs exist)."""
    ok = {}
    for c in cells:
        full = not c.refused and set(c.annotators) == set(naming.ANNOTATORS) and set(c.preds) == set(METHODS)
        if full:
            for ref in SWEEP_REFS + HEADLINE_REFS:
                ok.setdefault((c.cls, ref), set()).add(c.cell_id)
    return ok


def _git_sha(repo: Path):
    try:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


def _ver(pkg):
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return "not installed"


def run_synthetic(args):
    """Synthetic sheets + rows to append to the shared sheets, or None without --synthetic."""
    if args.synthetic is None:
        return None
    root = args.synthetic.resolve()
    images = synthetic_eval.load_synthetic(root, tuple(s.strip() for s in args.classes.split(",") if s.strip()))
    r = synthetic_eval.compute(images, args.synthetic_dataset, args.synthetic_pixel_size_um)
    r["sensitivity_cnr"], r["sensitivity_size"] = synthetic_eval.sensitivity(r["matches"], r["objects_gt"])
    ok = {}
    for cls in {im.cls for im in images}:
        present = set().union(*(im.preds for im in images if im.cls == cls))
        ok[(cls, synthetic_eval.REFERENCE)] = {im.cell_id for im in images
                                              if im.cls == cls and set(im.preds) == present}
    r["complete"] = ok
    r["methods_present"] = {cls: sorted(set().union(*(im.preds for im in images if im.cls == cls)))
                            for cls in sorted({im.cls for im in images})}
    r["root"], r["n_images"] = root, len(images)
    manifest = "\n".join(f"{p.relative_to(root).as_posix()}\t{p.stat().st_size}" for p in loaders.walk_sorted(root))
    r["manifest"] = hashlib.sha256(manifest.encode()).hexdigest()
    return r


def synthetic_metadata(args, syn):
    if syn is None:
        return [("synthetic_sheets", SYNTHETIC_NOTE)]
    cfg = syn["root"] / "generation_config.json"
    import json
    seed = json.loads(cfg.read_text(encoding="utf-8")).get("seed") if cfg.exists() else "unknown"
    return [
        ("synthetic_dataset", args.synthetic_dataset),
        ("synthetic_root", str(syn["root"])),
        ("synthetic_manifest_sha256", syn["manifest"]),
        ("synthetic_generator", "tools/benchmark/synthetic.py (see generation_config.json in synthetic_root)"),
        ("synthetic_seed", seed),
        ("synthetic_images", syn["n_images"]),
        ("synthetic_methods_present", "; ".join(f"{k}: {','.join(v) or 'none'}" for k, v in syn["methods_present"].items())),
        ("synthetic_pixel_size_um", args.synthetic_pixel_size_um),
        ("synthetic_pixel_size_provenance", "user_supplied (generated TIFFs carry none)"),
        ("synthetic_reference", f"'{synthetic_eval.REFERENCE}': the generator's instance labels (pre-blur footprints)"),
        ("synthetic_pycat_masks", "<class>/method masks/PyCAT/<img>-DAPI/<img>-DAPI_condensate_labels.tiff, used as-is (1024, no decimation)"),
        ("synthetic_cell_assignment", "an object belongs to the cell under its rounded centroid; 0 = extracellular"),
        ("synthetic_spurious_headline", "detections_per_condensate_free_cell: cells (label > 0) with n_gt_objects == 0"),
        ("sensitivity_detected_rule", "GT object is detected if its match_type is TP at the headline setting of that match_rule"),
        ("sensitivity_cnr_bins", ",".join(map(str, synthetic_eval.CNR_BINS))),
        ("sensitivity_area_um2_bins", ",".join(map(str, synthetic_eval.AREA_UM2_BINS))),
        ("sensitivity_ci", "Wilson score interval, 95%"),
    ]


def run_metadata(args, data, cells, ps, ps_prov, inv_rows, truncated, dropped, repro_failed, syn=None):
    repo = Path(__file__).resolve().parents[2]
    manifest = hashlib.sha256("\n".join(f"{r['rel_path']}\t{r['sha256']}" for r in inv_rows).encode()).hexdigest()
    skipped = [(c.cls, c.cell_id, c.refused) for c in cells if c.refused]
    kv = [
        ("timestamp", _dt.datetime.now().isoformat(timespec="seconds")),
        ("dataset", args.dataset),
        ("data_root", str(data)),
        ("data_root_manifest_sha256", manifest),
        ("data_root_manifest_note", "sha256 over (rel_path, sha256(first 1 MB + size)) of every file in inventory"),
        ("git_sha", _git_sha(repo)),
        ("pycat_version_repo", _ver("pycat-napari")),
        ("pycat_version_scored_masks", "1.7.5 (data folder 'Read Me.txt')"),
        ("python", platform.python_version()),
        *[(f"version_{p}", _ver(p)) for p in ("numpy", "scipy", "scikit-image", "pandas", "SimpleITK",
                                              "openpyxl", "tifffile", "matplotlib")],
        ("seed", SEED),
        ("pixel_size_um", ps),
        ("pixel_size_provenance", ps_prov),
        ("cover", matching.COVER),
        ("cover_sensitivity", ",".join(map(str, matching.COVER_SENSITIVITY))),
        ("taus", ",".join(map(str, matching.TAUS))),
        ("headline_tau", matching.HEADLINE_TAU),
        ("centroid_tols", ",".join(map(str, matching.CENTROID_TOLS_UM))),
        ("centroid_tol_unit", "um" if ps == ps else "px (pixel size unknown)"),
        ("headline_centroid_tol", matching.HEADLINE_CENTROID_UM),
        ("one_to_one_assignment", "Hungarian (scipy.optimize.linear_sum_assignment) on -IoU or on distance"),
        ("split_merge_rule", "from the full overlap matrix before assignment: pred covers GT if it holds >= cover of GT area"),
        ("match_rule_policy", "both 'iou' and 'centroid' rules computed for every class; match_rule column on every row"),
        ("sweep_references", ",".join(SWEEP_REFS)),
        ("headline_only_references", ",".join(HEADLINE_REFS)),
        ("bg_ring_radii_px", f"{objects.BG_INNER},{objects.BG_OUTER}"),
        ("bg_ring_exclusion", "all foreground of the object's own mask"),
        ("cnr_definition", "(mean_intensity - bg_mean_local) / bg_std_local on the raw GFP image"),
        ("partition_coeff_definition", "mean_intensity / bg_mean_local (local dilute phase); no cell mask for GT"),
        ("consensus_rule", "majority: >= 2 of 3 annotators per pixel, then skimage.measure.label (8-conn)"),
        ("consensus_rule_source", "Meet's 'Biological data/Biological comparative-analysis-1.ipynb' cell 7 "
                                  "(majority_threshold = 2; label(consensus_binary))"),
        ("consensus_rule_verified", "our majority masks are identical (pixels and labels) to Meet's "
                                    "'Concensus masks/*_consensus_labeled.tif' - see consensus_audit"),
        ("consensus_sensitivity_rules", f"union (>=1 of 3); STAPLE (SimpleITK, p >= {consensus.STAPLE_THRESHOLD})"),
        ("pair_reference_rule", f"pair_<A>+<B>: those two experts, >= {consensus.PAIR_VOTES} votes (both marked it; "
                                "Meet's absolute majority threshold applied to two). Methods are scored against the "
                                "3-expert consensus and every pair; the third expert against each pair = human control."),
        ("pixel_metric_source", "Meet's NB cells 2/18/19/42: mask > 0; per-image CM summed over cells; row-normalised; "
                                "FN/FP fraction = FN or FP / (TP+FP+FN); no ROI (whole 512x512 frame)"),
        ("reproduction_value_meet_source", "Meet's output tables (in-cell Comparative Analysis-*.xlsx raw counts; "
                                           "FP_and_FN_fractions.xlsx), NOT transcribed from the slides"),
        ("reproduction_tolerance", f"counts exact; normalised CM +-{reproduction.CM_TOL}; fractions +-{reproduction.FRAC_TOL} pp"),
        ("reproduction_failures", repro_failed),
        ("pycat_object_rule", f"full-size (1024) binary mask labelled {loaders.PYCAT_LABEL_CONNECTIVITY}-conn, then "
                              f"labels decimated [::{loaders.PYCAT_DECIMATION}, ::{loaders.PYCAT_DECIMATION}] "
                              "(== Meet's 'Downsampling code (from 1024 to 512).py' cv2 INTER_NEAREST); decision 2026-10-30"),
        ("pycat_object_rule_evidence", "every pycat_batch_results condensate_labels has #labels == #8-connected components"),
        ("cellprofiler_squassh_objects", "labelled PNGs used as-is"),
        ("annotator_objects", "labelled 'Tiff files' masks used as-is (PNG twins identical, 81/81)"),
        ("raw_mask_pairing", "content-verified 27/27 (see pairing_check)"),
        ("files_skipped", len(skipped)),
        ("files_skipped_reasons", "; ".join(f"{a} {b}: {r}" for a, b, r in skipped) or "none"),
        ("pooled_averages_dropped_cells", dropped or "none (grid complete)"),
        ("xlsx_truncation", "; ".join(f"{k}: {v} rows only in csv/" for k, v in truncated.items()) or "none"),
        *synthetic_metadata(args, syn),
    ]
    return pd.DataFrame(kv, columns=["key", "value"]).astype({"value": str})


def full_run(args, data: Path, out: Path):
    classes = tuple(s.strip() for s in args.classes.split(",") if s.strip())
    bad = set(classes) - set(naming.CLASSES)
    if bad:
        raise SystemExit(f"unknown classes: {sorted(bad)}")
    out.mkdir(parents=True, exist_ok=True)
    if args.append and (out / "csv" / "run_metadata.csv").exists():
        prev = pd.read_csv(out / "csv" / "matches.csv", usecols=["dataset"])
        if args.dataset in set(prev.dataset):
            raise SystemExit(f"--append refuses: dataset '{args.dataset}' already present")
        raise SystemExit("--append onto an existing run is not implemented yet (only one round is in scope)")

    print("inventory ...", flush=True)
    inv_rows = inventory.build_inventory(data)
    print("loading cells ...", flush=True)
    cells = loaders.load_biological(data, classes)
    ps_vals = {c.pixel_size_um for c in cells if not c.refused}
    if args.pixel_size_um is not None:
        ps, ps_prov = float(args.pixel_size_um), "user_supplied"
    elif len(ps_vals) == 1 and next(iter(ps_vals)) == next(iter(ps_vals)):
        ps = next(iter(ps_vals))
        ps_prov = next(c.pixel_size_provenance for c in cells if not c.refused) + " (raw GFP TIFF, every cell identical)"
    else:
        ps, ps_prov = float("nan"), f"unknown (per-file values {sorted(map(str, ps_vals))})"

    print("reproduction gate ...", flush=True)
    repro = pd.DataFrame(reproduction.reproduction_rows(cells, data))
    failed = repro[repro.within_tolerance.eq(False)]
    if len(failed):
        print(failed.to_string())
        raise SystemExit("reproduction gate FAILED - not computing object-level metrics (spec Phase 0.5)")

    print("objects + matches ...", flush=True)
    sheets = compute(cells, args.dataset, ps if args.pixel_size_um is not None else None)
    m = sheets["matches"]
    ok = complete_cells(cells)
    all_cells = {(c.cls, c.cell_id) for c in cells}
    dropped = "; ".join(f"{cls}/{ref}: {sorted(cid for (k, cid) in all_cells if k == cls and cid not in ids)}"
                        for (cls, ref), ids in sorted(ok.items())
                        if any(k == cls and cid not in ids for (k, cid) in all_cells))

    syn = None
    if args.synthetic is not None:
        print("synthetic ...", flush=True)
        syn = run_synthetic(args)
        for k in ("matches", "objects_gt", "objects_pred", "split_merge_sensitivity", "loader_log"):
            sheets[k] = pd.concat([sheets[k], syn[k]], ignore_index=True)
        m = sheets["matches"]
        ok.update(syn["complete"])

    print("derived sheets ...", flush=True)
    det = derived.detection_summary(m)
    bq = derived.boundary_quality(m)
    sd = derived.size_distribution(m, ps)
    pairing = pd.DataFrame(loaders.verify_pairing(cells)).rename(columns={"cls": "class"})
    empty_syn = {
        "synthetic_spurious": ["dataset", "cell_id", "class", "source", "n_gt_objects", "n_detections",
                               "detections_per_condensate_free_cell", "note"],
        "sensitivity_cnr": ["dataset", "class", "reference", "source", "cnr_bin_lo", "cnr_bin_hi", "n_gt",
                            "n_detected", "detection_prob", "ci95_lo", "ci95_hi", "note"],
        "sensitivity_size": ["dataset", "class", "reference", "source", "area_um2_bin_lo", "area_um2_bin_hi",
                             "n_gt", "n_detected", "detection_prob", "ci95_lo", "ci95_hi", "note"],
    }
    ordered = {
        "reproduction": repro.assign(dataset=args.dataset),
        "inventory": pd.DataFrame(inv_rows, columns=inventory.INVENTORY_COLUMNS),
        "objects_gt": sheets["objects_gt"],
        "objects_pred": sheets["objects_pred"],
        "matches": m,
        "detection_summary": det,
        "tau_sweep": derived.tau_sweep(det, ok),
        "boundary_quality": bq,
        "boundary_quality_summary": derived.boundary_quality_summary(bq),
        "counts_per_cell": derived.counts_per_cell(m),
        "size_distribution": sd,
        "size_distribution_summary": derived.size_distribution_summary(sd),
        "object_measurements": derived.object_measurements(m, sheets["objects_gt"], sheets["objects_pred"]),
        "consensus_sensitivity": derived.consensus_sensitivity(det),
        "consensus_audit": sheets["consensus_audit"],
        "split_merge_sensitivity": sheets["split_merge_sensitivity"],
        **({k: syn[k] for k in empty_syn} if syn is not None else
           {k: pd.DataFrame([{c: (SYNTHETIC_NOTE if c == "note" else np.nan) for c in cols}])
            .assign(dataset=args.dataset) for k, cols in empty_syn.items()}),
        "pairing_check": pairing.assign(dataset=args.dataset),
        "loader_log": sheets["loader_log"],
    }
    print("writing ...", flush=True)
    writer.write_csvs(ordered, out)
    truncated = {k: len(v) - writer.XLSX_MAX_ROWS for k, v in ordered.items() if len(v) > writer.XLSX_MAX_ROWS}
    meta = run_metadata(args, data, cells, ps, ps_prov, inv_rows, truncated, dropped, len(failed), syn)
    ordered["run_metadata"] = meta
    writer.write_csvs({"run_metadata": meta}, out)
    writer.write_xlsx(ordered, out / "benchmark.xlsx")
    for k, v in ordered.items():
        print(f"  {k:<26} {len(v):>8} rows")
    print(f"wrote {out / 'benchmark.xlsx'}")
    return 0
