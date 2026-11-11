"""Filename/folder -> (class, source, role, cell_id) for the benchmark data.

Every rule here is either taken from Meet's analysis (cited) or from
inspection of the folder on 2026-10-30 (marked ``# inspection``). Nothing in
this module touches the filesystem; it maps a path relative to the data root.

Sources cited:
  NB  = "Biological data/Biological comparative-analysis-1.ipynb"
  DS  = "Biological data/Downsampling code (from 1024 to 512).py"
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

CLASSES = ("small", "irregular", "large")
ANNOTATORS = ("Meet", "Shamli", "Gable")
METHODS = ("PyCAT", "CellProfiler", "Squassh")

# --- class from folder --------------------------------------------------------
# NB cell 4: "...\Biological data\Small condensates\...", "Large condensates",
# "Irregular condensates".  Synthetic folders by inspection; "irrelgular" is the
# folder's own spelling.
_CLASS_FOLDER = [
    (re.compile(r"^small condensates$", re.I), "small"),
    (re.compile(r"^large condensates$", re.I), "large"),
    (re.compile(r"^irregular condensates$", re.I), "irregular"),
    (re.compile(r"^small puncta \(3-8px rad\)$", re.I), "small"),  # inspection
    (re.compile(r"^large puncta \(10-20px rad\)$", re.I), "large"),  # inspection
    (re.compile(r"^irrelgular puncta$", re.I), "irregular"),  # inspection (sic)
]

# --- cell id from filename ----------------------------------------------------
# NB cell 2: annotator/consensus files start "Puncta Mask", index =
#   int(filename.split()[2].split('_')[0]) - 1
# NB cell 2: PyCAT and Squassh files start "In Cell", index =
#   int(filename.split()[2].split('_')[0]) - 1
# NB cell 2 (commented CellProfiler branch): "PunctaMask" + two digits.
_CELL_ID = [
    (re.compile(r"^In Cell (\d+)(?!\d)"), "exact"),                 # NB cell 2
    (re.compile(r"^(?:Small |Large |Irregular )?Puncta Mask (\d+)(?!\d)", re.I), "exact"),  # NB cell 2 / inspection
    (re.compile(r"^PunctaMask(\d{2})"), "exact"),               # NB cell 2
    (re.compile(r"^CellMask(\d{2})"), "exact"),                 # inspection
    (re.compile(r"^Syn Img (\d+)(?!\d)"), "exact"),                 # inspection
    (re.compile(r"^BG (\d+)(?!\d)"), "exact"),                      # inspection
]
# The same patterns, as one regex, for the report.
FILENAME_REGEX = (r"^(?:In Cell (\d+)|(?:Small |Large |Irregular )?Puncta Mask (\d+)"
                  r"|PunctaMask(\d{2})|CellMask(\d{2})|Syn Img (\d+)|BG (\d+))")

# --- annotator from folder ----------------------------------------------------
# NB cell 4 trial headers: "FIRST TRIAL (Done by Meet Raval)" -> "Ground Truth
# masks-Meet" / "Ground truth-Meet"; "SECOND TRIAL (Done by Shamli)" -> "Ground
# Truth masks - SHAMLI"; "Third TRIAL (Done by Gable)" -> "Ground Truth masks
# Gable" / "Ground truth Gable".  NB loads the "Tiff files" subfolder.
_ANNOTATOR_FOLDER = re.compile(r"^ground truth(?: masks)?\s*-?\s*(meet|shamli|gable)$", re.I)


@dataclass(frozen=True)
class Parsed:
    group: str            # biological / synthetic_in_cellulo / root
    parsed_class: str     # small / irregular / large / unknown
    parsed_source: str    # Meet/Shamli/Gable/PyCAT/CellProfiler/Squassh/Consensus/SyntheticGT/unknown
    kind: str             # raw_image/mask/table/analysis_script/analysis_output/notes/unknown
    role: str             # finer label, e.g. gt_mask, pred_mask, pred_mask_fullres
    scored_by_meet: bool  # True when NB cell 4 loads exactly this file for scoring
    parsed_cell_id: str   # zero-padded "01".. or ""
    parse_confidence: str  # exact / guessed / failed


def cell_id_from_name(name: str) -> tuple[str, str]:
    for rx, conf in _CELL_ID:
        m = rx.match(name)
        if m:
            return f"{int(m.group(1)):02d}", conf
    return "", "failed"


def _class_from_parts(parts) -> str:
    for p in parts:
        for rx, cls in _CLASS_FOLDER:
            if rx.match(p):
                return cls
    return "unknown"


def parse(rel_path: str) -> Parsed:
    """Classify one file by its path relative to the data root."""
    p = PurePosixPath(rel_path.replace("\\", "/"))
    parts = p.parts[:-1]
    low = [x.lower() for x in parts]
    name, ext = p.name, p.suffix.lower()
    cls = _class_from_parts(parts)
    cid, conf = cell_id_from_name(name)
    group = ("biological" if low[:1] == ["biological data"]
             else "synthetic_in_cellulo" if low[:2] == ["synthetic data", "synthetic in cellulo"]
             else "synthetic" if low[:1] == ["synthetic data"] else "root")
    is_img = ext in (".tif", ".tiff", ".png")

    def out(source, kind, role, scored=False, cell=cid, c=conf):
        if kind not in ("mask", "raw_image"):
            cell, c = (cid, conf) if cid else ("", "exact")
        return Parsed(group, cls, source, kind, role, scored, cell, c)

    # ---- Meet's analysis files (anywhere) -------------------------------
    if ext in (".ipynb", ".py"):
        return out("Meet", "analysis_script", "meet_code")
    if ext in (".cpproj",):
        return out("CellProfiler", "analysis_script", "cellprofiler_pipeline")
    if ext in (".ijm",):
        return out("Squassh", "analysis_script", "squassh_macro")
    if ext == ".txt":
        return out("unknown", "notes", "readme")
    if ext in (".xlsx", ".svg", ".ai"):
        return out("Meet", "analysis_output", "meet_table" if ext == ".xlsx" else "meet_figure")
    if "[0] figures" in low:
        return out("Meet", "analysis_output", "meet_figure")
    if "pycat_batch_results" in low:
        role = "pycat_batch_" + (re.sub(r"^(In Cell|Syn Img) \d+-DAPI_?", "", p.stem) or "dir")
        kind = "table" if ext in (".csv", ".json") else "analysis_output"
        return out("PyCAT", kind, role)
    if ext == ".json":
        return out("PyCAT", "analysis_script", "pycat_batch_config")  # inspection

    if not is_img:
        return out("unknown", "unknown", "unknown")

    # ---- biological -----------------------------------------------------
    if group == "biological":
        for x in parts:
            m = _ANNOTATOR_FOLDER.match(x)
            if m:
                ann = {"meet": "Meet", "shamli": "Shamli", "gable": "Gable"}[m.group(1).lower()]
                tif = "tiff files" in low
                return out(ann, "mask", "gt_mask" if tif else "gt_mask_png", scored=tif)  # NB cell 4
        if "concensus masks" in low:
            return out("Consensus", "mask", "consensus_mask", scored=True)  # NB cell 4, built in NB cell 7
        if "analysis" in low:
            if any(x in low for x in ("cellprofiler masks", "cell profiler masks", "cellprofiler analysis")):
                if name.startswith("PunctaMask") and ext == ".png":
                    return out("CellProfiler", "mask", "pred_mask", scored=True)  # NB cell 2/4
                return out("CellProfiler", "mask", "pred_mask_extra")  # inspection: not loaded by NB
            if "squassh masks" in low:
                return out("Squassh", "mask", "pred_mask", scored=True)  # NB cell 4
            if "pycat" in low:
                if "downsampled puncta mask" in low:
                    return out("PyCAT", "mask", "pred_mask", scored=True)  # NB cell 4, made by DS
                if "puncta mask" in low:
                    return out("PyCAT", "mask", "pred_mask_fullres")  # DS input
                if "cell mask" in low:
                    return out("PyCAT", "mask", "cell_mask")
        if "raw images" in low:
            if re.search(r"-GFP$", p.stem):
                return out("unknown", "raw_image", "raw_gfp")
            if re.search(r"-DAPI$", p.stem):
                return out("unknown", "raw_image", "raw_dapi")
        return out("unknown", "unknown", "unknown", c="failed")

    # ---- synthetic in cellulo ------------------------------------------
    if group == "synthetic_in_cellulo":
        if "puncta masks" in low and "cell profiler analysis" not in low:
            return out("SyntheticGT", "mask", "synthetic_gt")
        if "cell masked puncta" in low:
            return out("SyntheticGT", "mask", "synthetic_gt_cellmasked")
        if "background images" in low:
            return out("unknown", "raw_image", "synthetic_background")
        if "synthetic dapi images" in low:
            return out("unknown", "raw_image", "raw_dapi")
        if "synthetic images" in low:
            return out("unknown", "raw_image", "raw_dapi" if p.stem.endswith("-DAPI") else "raw_gfp")
        if "cell profiler analysis" in low:
            if "puncta masks" in low or "puncta mask" in low:
                return out("CellProfiler", "mask", "pred_mask")
            if "cell masks" in low or "cell mask" in low:
                return out("CellProfiler", "mask", "cell_mask")
            return out("CellProfiler", "mask", "pred_mask_stray")
        if "squash analysis" in low:
            if "labeled_masks" in low:
                return out("Squassh", "mask", "pred_mask")
            if "binary_masks" in low:
                return out("Squassh", "mask", "pred_mask_binary")
            return out("Squassh", "mask", "pred_mask_stray")
        if "pycat analysis" in low:
            if "puncta mask" in low:
                return out("PyCAT", "mask", "pred_mask")
            if "cell mask" in low:
                return out("PyCAT", "mask", "cell_mask")
    return out("unknown", "unknown", "unknown", c="failed")
