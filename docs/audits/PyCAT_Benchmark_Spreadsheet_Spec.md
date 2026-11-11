# Spec — Benchmark evaluation → spreadsheet → figures

**Goal:** turn the segmentation comparison (PyCAT / CellProfiler / Squassh vs three annotators) into a single spreadsheet from which every figure can be regenerated without recomputing anything.

**Hard contract, and the reason the whole thing is split in two:**

```
tools/benchmark/evaluate.py   data  ──────────────▶  benchmark.xlsx   (+ CSV mirror)
tools/benchmark/figures.py    benchmark.xlsx ─────▶  figures/*.svg,*.png
```

`figures.py` takes **one argument — the path to the spreadsheet** — and reads nothing else. No image files, no re-segmentation, no `skimage.measure`. If a figure needs a number, that number is a column in the spreadsheet. This is the requirement, and it is also the test: if a plot cannot be drawn from the sheets alone, a column is missing and `evaluate.py` is what gets changed.

**Paths**

| | |
|---|---|
| **Data + Meet's analysis** (read-only) | `C:\Users\gmwadsworth\Box\[0] PyCAT manuscript\[3] Experimental data\New benchmarking (24th Oct 2026)` |
| Prior round, if an old-vs-new comparison is wanted | `C:\Users\gmwadsworth\Box\[0] PyCAT manuscript\[3] Experimental data\Biological data comparison` |
| Reference deck | `C:\Users\gmwadsworth\Documents\GitHub\pycat-napari\docs\audits\Pycat_updates.pptx` |
| Scripts | `C:\Users\gmwadsworth\Documents\GitHub\pycat-napari\tools\benchmark\` |
| Outputs | `C:\Users\gmwadsworth\Documents\GitHub\pycat-napari\docs\audits\benchmark_<YYYYMMDD>\` |

**Never write anything into the Box folder.** Open every source file read-only. This matters more than usual here: the folder holds Meet's working analysis, not just data.

**Meet's analysis lives in the same folder as the data, and that changes the plan.** His scripts and outputs are the authoritative statement of how files map to cells, classes, annotators and methods, and of how the consensus was built — all things this spec would otherwise have to guess at. They also make the new metrics falsifiable: if we cannot reproduce his published confusion matrices and %-of-union bars from the same inputs, our loader differs from his and every new number is suspect. Hence Phase 0.5 below, which is a gate, not a nicety.

> **Windows path warning — this will bite.** `[0] PyCAT manuscript` contains `[` and `]`, which are glob metacharacters; `Path.glob()`, `glob.glob()` and `fnmatch` will silently match **nothing** on this path and return success. The new folder also has `(`, `)` and spaces. Use `os.scandir` / `Path.iterdir()` recursion, or `glob.escape()` on the base before joining. Build every path with `pathlib.Path`, never string concatenation, and never pass these paths through a shell.

---

# Phase 0 — Inventory first. Stop and report.

**Do not compute any metric until this is done and I have seen it.** I have not seen the folder; every assumption below about how files are named or organised is a guess and must be replaced with what is actually there.

`evaluate.py --inventory-only` walks the data folder and writes **`inventory.csv`** plus a short console summary, then exits.

One row per file:

| column | content |
|---|---|
| `path` | full path |
| `rel_path` | path relative to the data root |
| `ext`, `bytes`, `mtime` | as found |
| `kind` | `raw_image` / `mask` / `table` / `analysis_script` / `analysis_output` / `notes` / `unknown` — inferred, flagged for review |
| `parsed_cell_id` | the field/cell identifier parsed from the name |
| `parsed_class` | `small` / `irregular` / `large` / `unknown` |
| `parsed_source` | `Meet` / `Shamli` / `Gable` / `PyCAT` / `CellProfiler` / `Squassh` / `unknown` |
| `parse_confidence` | `exact` / `guessed` / `failed` |
| `shape`, `dtype` | from the file header, without loading the full array where possible |
| `n_labels` | `len(unique) - 1` for mask-like files |
| `is_binary` | True if values ⊆ {0, 1} or {0, 255} |
| `pixel_size_um` | from metadata, or **`NaN`** |
| `sha256` | first 1 MB + size, for change detection |

**Read Meet's analysis rather than reverse-engineering it.** Before writing any parsing rule, open whatever scripts, notebooks and output tables are in the folder and extract, verbatim where possible:

- the filename → (cell, class, annotator/method) mapping he uses
- **how the consensus is constructed** (union? intersection? majority? STAPLE?) — this is the single assumption that most changes the results, and it is currently unknown to me
- how he defines the FN and FP fractions of union, exactly
- any preprocessing before scoring: cropping, masking to a nuclear ROI, size filtering, label relabelling, downsampling
- whether a nuclear/cell ROI restricts the background, which is what makes the confusion matrix's BG row interpretable at all
- the pixel size he assumed, and where it came from

Anything taken from his code goes into `tools/benchmark/naming.py` and `run_metadata` as an explicit, cited table — `# from Meet's <file>:<line>` — not as a scattered regex and not as our own invention.

Then **stop** and report:

1. The filename convention actually in use, as a regex, and whether it came from his code or from inspection.
2. The complete cross-tab: cells × classes × sources — **including which cells are missing which sources.** An incomplete grid changes what can be compared and must be known before any averaging.
3. How many masks are **binary** rather than **labelled**. This is the single most important thing to learn in Phase 0: if the annotator masks are binary, touching objects are fused and every object-level metric in this spec is measuring something different from what it claims. If any mask is binary, say so and stop again — we decide together whether to split by watershed (and accept the artifact) or restrict the analysis.
4. Whether pixel size is recoverable per file, or must be supplied as a constant.
5. **Meet's consensus rule and preprocessing, stated plainly**, with the file and line it came from — or an explicit "could not determine" if his code does not say.
6. Whether the folder also contains the prior round's data, or only the new one, and whether an `old` vs `new` comparison is therefore runnable from here.
7. Anything that does not fit the pattern.

---

# Phase 0.5 — Reproduce Meet's numbers before adding any new ones. This is a gate.

Implement his two existing metrics first, from our loader, and compare against the values on slides 2 and 3 of `Pycat_updates.pptx`:

- the **pixel-level confusion matrix**, row-normalised by true class, per (cell set, class, annotator, method) — the four 2×2 panels
- the **FN and FP fractions of union**, per (class, method, annotator) — the bar values and the per-annotator dots

Write both into a sheet called **`reproduction`**, with columns `metric, class, reference, source, value_ours, value_meet, abs_diff, within_tolerance`. Fill `value_meet` by transcribing the deck (two decimal places is all it shows) and record in `run_metadata` that these came from the slides, not from his tables — unless his output tables are in the folder, in which case use those and say so.

**Tolerance: ±0.02 on the confusion-matrix cells, ±2 percentage points on the union fractions.**

If the numbers reproduce, the loader, the consensus and the class assignments are all confirmed in one step, and everything downstream rests on something checked. If they do not, **stop and report the discrepancy before computing any object-level metric** — a mismatch here means we are reading different pixels than he is, and no amount of better metrics fixes that. The most likely causes, in order: a different consensus rule, a nuclear-ROI restriction we did not apply, a different class→cell assignment, and binary-vs-labelled mask handling.

Keep `reproduction` in the final spreadsheet. It is the provenance link between the new figures and the ones Meet has already shown, and it is the first thing to point at if a number changes.

---

# Conventions that apply everywhere

**Keys.** Every sheet carries the same key columns so the plotting code can group uniformly:

`dataset` · `cell_id` · `class` ∈ {small, irregular, large} · `reference` (what was scored against) · `source` · `source_type` ∈ {method, annotator}

**`dataset` makes old-vs-new a filter rather than a second run.** Set it from the source folder — `new_2026-10-24` for the current round, `prior` for `Biological data comparison` if that round is also processed. The deck's entire framing is old vs new, so every figure should be able to facet on it without rerunning anything. If only the new round is processed, the column is still present with a single value.

**Annotators are scored as methods.** This is the point of evaluation #11 and it must be built into the data model, not bolted on. Each annotator is scored **leave-one-out**: `Meet` is scored against the consensus of `{Shamli, Gable}`, through the identical code path as PyCAT. Those rows land in the same sheets with `source_type = "annotator"`. A figure then plots four bars without special-casing anything.

**Pixel size.** Report areas in **both** `_px` and `_um2`. If pixel size is unknown, the `_um2` columns are **`NaN`** — never a 1.0 fallback. Same honesty rule as the rest of PyCAT; a fabricated scale here would propagate into every size figure. Record the value and its provenance (`file_metadata` / `user_supplied` / `unknown`) in `run_metadata`.

**Determinism.** Fixed seed, sorted file iteration, sorted label order. Two runs on unchanged input must produce a byte-identical spreadsheet apart from the timestamp.

---

# The matching algorithm — get these four things right

Most of the risk in this task is here. Everything else is bookkeeping.

### 1. One-to-one assignment must be optimal, not greedy

Greedy descending-IoU is adequate at τ ≥ 0.5 (above 0.5 a prediction can only overlap one GT object enough to match), but the τ sweep goes down to 0.1, where greedy and optimal diverge and greedy will overstate F1. Use the Hungarian algorithm:

```python
import numpy as np
from scipy.optimize import linear_sum_assignment

def iou_matrix(gt_lab, pred_lab):
    """Dense IoU between every GT label and every prediction label."""
    ng, npd = int(gt_lab.max()), int(pred_lab.max())
    g, p = gt_lab.ravel(), pred_lab.ravel()
    sel = (g > 0) & (p > 0)
    inter = np.zeros((ng + 1, npd + 1), np.int64)
    np.add.at(inter, (g[sel], p[sel]), 1)
    ga = np.bincount(g, minlength=ng + 1).astype(np.int64)
    pa = np.bincount(p, minlength=npd + 1).astype(np.int64)
    union = ga[:, None] + pa[None, :] - inter
    with np.errstate(divide='ignore', invalid='ignore'):
        iou = np.where(union > 0, inter / union, 0.0)
    return iou[1:, 1:], inter[1:, 1:], ga[1:], pa[1:]

def match_one_to_one(iou, tau):
    r, c = linear_sum_assignment(-iou)            # maximise total IoU
    keep = iou[r, c] >= tau
    return list(zip(r[keep] + 1, c[keep] + 1)), iou[r[keep], c[keep]]
```

### 2. Splits and merges are computed from the overlap graph, **before** and **independent of** the one-to-one assignment

This is the error that would quietly defeat the whole exercise. After one-to-one matching, a split looks like one TP plus one spurious prediction — the over-segmentation signal is destroyed by the very step meant to measure it. Compute them from the full overlap matrix:

```python
COVER = 0.10   # a prediction "covers" a GT object if it holds >=10% of that object's area

def split_merge(inter, gt_area, pred_area, cover=COVER):
    covers_gt   = inter >= cover * gt_area[:, None]    # (n_gt, n_pred) bool
    covers_pred = inter >= cover * pred_area[None, :]
    n_pred_per_gt = covers_gt.sum(axis=1)
    n_gt_per_pred = covers_pred.sum(axis=0)
    splits = int((n_pred_per_gt >= 2).sum())           # GT objects broken apart
    merges = int((n_gt_per_pred >= 2).sum())           # predictions spanning >=2 GT objects
    return splits, merges, n_pred_per_gt, n_gt_per_pred
```

Record `COVER` in `run_metadata` and emit a sensitivity row at 0.05 / 0.10 / 0.20 — it is a free parameter and a reviewer will ask.

### 3. Small puncta match on centroid distance, not IoU

For a disc of radius *r*, a one-pixel boundary disagreement gives IoU = (r−1)²/r² — **0.25 at r = 2, 0.44 at r = 3.** Under τ = 0.5 every small punctum fails the match on a one-pixel difference the annotation cannot adjudicate. So:

- `class == "small"` → match by centroid distance, Hungarian on the distance matrix, tolerance **in µm** (default 0.5 µm; if pixel size is unknown, fall back to px and say so in the sheet).
- `class ∈ {irregular, large}` → IoU matching.
- Record `match_rule` and `match_param` as **columns on every row**, so no figure can silently mix the two.
- Run **both** rules for every class anyway and store both. The comparison is itself a result, and it costs one extra pass.

### 4. Consensus construction, and its own artifact

Pixel-wise majority vote (≥2 of 3), then `scipy.ndimage.label` to relabel. Also build `union` and `STAPLE` (SimpleITK's `STAPLE` filter) for the sensitivity check (#13).

**Log the artifact this creates:** pixel-level voting can split one annotator's object into two, or fuse two into one, before any method is involved. Write `n_objects` for the consensus and for each annotator into `consensus_audit`, and flag any cell where the consensus object count differs from the median annotator count by more than 10%. If that flag fires often, the consensus rule is distorting the ground truth and we deal with it before reading any result.

---

# Spreadsheet layout

`benchmark.xlsx`, every sheet **tidy long-format** — one observation per row, no wide blocks, no merged cells, no formatting. Mirror every sheet to `csv/<sheet>.csv` (plotting is simpler from CSV, and xlsx has row limits that `matches` could reach).

**`matches` is the atomic table. Sheets 5–11 are derived from it.** If a derived sheet ever disagrees with `matches`, `matches` wins, and anything can be rebuilt from it.

### 0. `reproduction`
Phase 0.5 output — our values vs Meet's for his two metrics, with the tolerance verdict. Kept permanently as the provenance link to the existing figures.

### 1. `inventory`
Phase 0 output, carried through, including the `analysis_script` / `analysis_output` rows for Meet's files.

### 2. `objects_gt` — one row per ground-truth object
`cell_id, class, reference, gt_label, area_px, area_um2, centroid_y, centroid_x, equiv_diameter_px, eccentricity, solidity, mean_intensity, max_intensity, bg_mean_local, bg_std_local, cnr`

`cnr = (mean_intensity − bg_mean_local) / bg_std_local`, with local background from a ring between dilation radius 3 and 8 px around the object, excluding any other GT object. Computed from the **raw image** against the **GT mask**, so it is a property of the object and not of any method — which is what makes sensitivity curve #15 valid.

### 3. `objects_pred` — one row per predicted object
Same columns, `source`/`source_type` in place of `reference`, plus `pred_label`.

### 4. `matches` — **the atomic table**
One row per matched pair *and* one row per unmatched object on either side:

`cell_id, class, reference, source, source_type, match_rule, match_param, tau, gt_label, pred_label, match_type, iou, centroid_dist_px, centroid_dist_um, area_gt_px, area_pred_px, log2_area_ratio, n_pred_covering_gt, n_gt_covered_by_pred`

`match_type` ∈ `TP` · `missed` (GT, no match) · `spurious` (pred, no match) · `split_member` · `merge_member`. A row can be both `TP` and part of a split — keep `match_type` single-valued and let `n_pred_covering_gt ≥ 2` carry the split flag.

Write rows for **every τ in the sweep**, with `tau` as a column. That is what makes #4 plottable without recomputation.

### 5. `detection_summary` — one row per (cell, class, reference, source, tau, match_rule)
`n_gt, n_pred, tp, fp, fn, splits, merges, precision, recall, f1, preds_per_gt, sq_mean_iou, pq`

Annotator leave-one-out rows live here too, with `source_type = "annotator"`. → figures #1, #2, #3, #6, #11

### 6. `tau_sweep`
`class, reference, source, source_type, match_rule, tau, precision, recall, f1` — pooled across cells, plus a `cell_id` variant so the spread can be shown. → #4

### 7. `boundary_quality`
Per matched pair: `iou`, `log2_area_ratio`, `hausdorff_px`, `mean_boundary_dist_px`. Plus a per-group summary: median and IQR of each. → #5, #7

### 8. `counts_per_cell`
`cell_id, class, reference, source, source_type, n_gt, n_pred, diff, mean, pct_diff` → #8 (Bland–Altman)

### 9. `size_distribution`
Long: one row per matched object with `area_gt_um2`, `area_pred_um2`. Plus a summary block per group: `mean, median, p10, p25, p75, p90, ks_stat, ks_p, n`. → #9

### 10. `object_measurements`
Per matched object, the downstream quantity: `mean_intensity_gt`, `mean_intensity_pred`, and partition coefficient if computable. → #10

### 11. `consensus_sensitivity`
`detection_summary` recomputed under `majority` / `union` / `staple`, with a `consensus_rule` column. → #13

### 12. `consensus_audit`
Per (cell, class): object count under each annotator, under each consensus rule, and the discrepancy flag from above.

### 13–15. Synthetic only — `synthetic_spurious`, `sensitivity_cnr`, `sensitivity_size`
- `synthetic_spurious`: per cell, `n_gt_objects`, `n_detections`, `detections_per_condensate_free_cell`. Restrict the headline number to cells with `n_gt_objects == 0`. → #14
- `sensitivity_cnr`: GT objects binned by `cnr` (bins in `run_metadata`), `n_gt`, `n_detected`, `detection_prob`, Wilson 95% CI. → #15
- `sensitivity_size`: same, binned by `area_um2`. → #16

### 16. `run_metadata`
Key/value: timestamp, git SHA of the repo, PyCAT version, Python and package versions, every threshold (`COVER`, τ list, centroid tolerance, CNR bins, dilation radii), pixel size and its provenance, consensus rule, random seed, data-root sha256 manifest, and the count of files skipped with reasons.

---

# `figures.py`

Reads the spreadsheet only. One function per figure, each emitting SVG + 300 dpi PNG into `figures/`, and each writing the exact rows it used to `figures/<name>_source.csv` — so any number in a figure can be traced to a row.

| Figure | Sheet | Form |
|---|---|---|
| F1 — error taxonomy | `detection_summary` @ τ=0.5 | stacked bar: missed/spurious/split/merge per GT object; one panel per class; four bars (3 methods + annotator LOO) |
| F2 — matched-IoU | `boundary_quality` | violin per source, annotator first |
| F3 — τ sweep | `tau_sweep` | F1 vs τ, one line per source |
| F4 — boundary bias | `boundary_quality` | log₂(area ratio) violin, zero line marked |
| F5 — count agreement | `counts_per_cell` | Bland–Altman, bias and ±1.96 SD |
| F6 — size distribution | `size_distribution` | QQ vs consensus + KS annotation |
| F7 — detection sensitivity | `sensitivity_cnr`, `sensitivity_size` | detection probability vs CNR and vs size, with CI ribbons |
| F8 — spurious on synthetic | `synthetic_spurious` | bar, condensate-free cells only |
| F9 — consensus sensitivity | `consensus_sensitivity` | F1 under three consensus rules (supplementary) |

Plot rules: show the individual cell points over every bar (n is small); annotator LOO in a distinct neutral colour, always leftmost; no colour-only encoding; identical axis limits across classes within a figure so panels are comparable.

---

# Build order

1. **Phase 0 inventory, including a read of Meet's analysis → stop and report.** Nothing else starts until the naming convention, the completeness grid, the consensus rule and the binary-vs-labelled question are settled.
2. `naming.py` + loaders, with a test that round-trips every filename in the inventory.
3. Consensus + `consensus_audit`, built to Meet's rule as found in step 1. Read the audit before going further.
4. **Phase 0.5 reproduction gate.** Confusion matrix and %-of-union only. Do not proceed past a mismatch.
5. Matching core (`iou_matrix`, `match_one_to_one`, `split_merge`, centroid variant) **with unit tests first** — reuse the four synthetic cases that exposed the problem: perfect · every object split in two · misses 30% · boundaries 1 px tight. Expected: F1 = 1.00 / 0.00 / 0.82 / 1.00 and splits = 0 / 30 / 0 / 0. If the implementation does not reproduce those, it is wrong, and `metric_demo.py` should be committed as that test.
6. `objects_gt` / `objects_pred` / `matches`.
7. Derived sheets, each as a pure function of `matches`.
8. Writer (xlsx + CSV mirror) and `run_metadata`.
9. `figures.py`.

**CLI**

```
# Phase 0 — inventory the data AND Meet's analysis, then stop
python tools/benchmark/evaluate.py --data "C:\Users\gmwadsworth\Box\[0] PyCAT manuscript\[3] Experimental data\New benchmarking (24th Oct 2026)" ^
    --out docs/audits/benchmark_20261030 --inventory-only

# Phase 0.5 — reproduce Meet's two metrics, then stop
python tools/benchmark/evaluate.py --data "<as above>" --out docs/audits/benchmark_20261030 --reproduce-only

# Full run
python tools/benchmark/evaluate.py --data "<as above>" --out docs/audits/benchmark_20261030 ^
    --dataset new_2026-10-24 [--pixel-size-um 0.065] [--classes small,irregular,large]

# Optional second round, appended under a different dataset key
python tools/benchmark/evaluate.py --data "...\Biological data comparison" --out docs/audits/benchmark_20261030 ^
    --dataset prior --append

python tools/benchmark/figures.py docs/audits/benchmark_20261030/benchmark.xlsx
```

`--pixel-size-um` is accepted but never defaulted; omitted means `NaN` in the `_um2` columns. `--append` adds rows under a new `dataset` value and must refuse to overwrite an existing one.

---

# Things that will go wrong, and the required behaviour

| Risk | Required behaviour |
|---|---|
| Masks are binary, not labelled | **Stop in Phase 0 and ask.** Do not silently watershed — touching objects would be fused and every object metric would mean something else. |
| Meet's numbers do not reproduce | **Stop at Phase 0.5.** Report the discrepancy and the suspected cause; do not compute object-level metrics on a loader that disagrees with his. |
| Meet's code does not state the consensus rule | Say so explicitly rather than assuming majority. Run all three rules, report the reproduction result under each, and use whichever reproduces his published values — then record that inference as an inference in `run_metadata`. |
| His pipeline restricts scoring to a nuclear ROI | Replicate it. Without the ROI the background is the whole field and the confusion matrix's BG row is even more degenerate than it already is; results will not reproduce. |
| Writing into the Box folder | Nothing is written there, including caches and `__pycache__`. Run the scripts with `PYTHONDONTWRITEBYTECODE=1` or from the repo, never from inside the data folder. |
| Annotator and method masks are on different grids (crop, pad, transpose) | Verify shapes match per cell; refuse the cell and log it. Never resize a mask to make it fit. |
| A cell is missing one method or one annotator | Keep it, mark it in `inventory`, and **exclude it from any pooled average that needs the full set** — log which averages dropped which cells. Do not quietly average over a ragged grid. |
| Pixel size unknown | `_um2` columns `NaN`; centroid tolerance falls back to px with `match_param_unit = "px"`. No 1.0 default anywhere. |
| An image has zero GT objects | Legitimate and important (figure F8). `n_gt = 0`, precision undefined → `NaN`, recall `NaN`, **`fp` still counted.** Never drop these rows. |
| A method returns zero objects | `recall = 0`, `precision = NaN`, `f1 = 0`. |
| Label 0 treated as an object | Explicit guard + test. |
| `matches` exceeds the xlsx row limit | CSV mirror is authoritative; write a truncation note into `run_metadata` and never silently drop rows. |

---

# Acceptance

- **The `reproduction` sheet is within tolerance of Meet's published values on slides 2 and 3.** Nothing downstream is trustworthy without this.
- `figures.py <xlsx>` regenerates every figure on a machine with no access to the Box folder.
- The four synthetic matching cases reproduce the expected F1 and split counts.
- `run_metadata` contains every threshold used, and names the source of every rule taken from Meet's code — no magic number and no inherited assumption lives only in code.
- Two consecutive runs on unchanged data produce identical spreadsheets apart from the timestamp.
- Nothing in the Box folder has changed (verify with the sha256 manifest from Phase 0).
