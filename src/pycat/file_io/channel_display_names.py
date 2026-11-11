"""Short layer names for loaded channels — what the user sees in the layer list and every dropdown.

A layer name is a working handle, not an archive record. People think of their channels by the reporter
(DAPI / GFP / mCherry, Cy3 / Cy5, Ch1 / Ch2), so that is what a channel loads as. The original filename is
NOT in the name: for a multichannel image every layer would share it, the shared beginning reads as noise and
the part that differs is cut off by the panel width. The explicit, fully qualified name (source file +
channel) lives in ``layer.metadata`` (``full_name`` / ``source_filename``) and outputs are rooted on the
source file stem, so nothing is lost by keeping the visible name short.

Qt-free and napari-free: the load dialog, the no-dialog load path and the tests all use it.
"""
import os
import re

#: Identity sources that are real evidence about the channel. 'position' is a bare guess from the channel
#: index (it labels channel 0 'DAPI' with no evidence) and is never shown as if it were known.
_EVIDENCE = ('name', 'wavelength', 'user', 'filename')

#: Conventional reporter for each spectral band — offered as ONE suggestion among several, never applied
#: silently (a green channel may be Alexa 488 or fluorescein, not GFP).
_BUCKET_REPORTER = {'blue': 'DAPI', 'green': 'GFP', 'red': 'RFP', 'far_red': 'Cy5', 'transmitted': 'BF'}
_BUCKET_COLOUR = {'blue': 'Blue', 'green': 'Green', 'red': 'Red', 'far_red': 'FarRed', 'transmitted': 'BF'}


def tokens(text):
    return [t for t in re.split(r'[\s_\-.]+', str(text or '')) if t]


def channel_token(stem):
    """The reporter / channel named in a filename stem, as the experimenter wrote it ('In Cell 1-DAPI' ->
    'DAPI', '..._Ch1' -> 'Ch1', 'cells_mNeonGreen' -> 'mNeonGreen', 'x_Alexa Fluor 647' -> 'Alexa Fluor 647'),
    else None. Any fluorescent protein, dye family, sensor, tag, channel tag or light line the shared registry
    (``pycat.utils.reporters``) knows; the last mention wins, since channel tags are suffixes."""
    from pycat.utils.reporters import find_reporter
    hit = find_reporter(stem)
    return hit[0] if hit else None


def distinguishing_tokens(stems):
    """For files opened together, the token at the one position where their stems differ:
    ['In Cell 1-DAPI', 'In Cell 1-GFP'] -> ['DAPI', 'GFP']. None when the stems do not line up that way
    (different token counts, more than one differing position, or only a number differs)."""
    split = [tokens(s) for s in stems]
    if len(split) < 2 or len({len(t) for t in split}) != 1:
        return None
    diff = [i for i in range(len(split[0])) if len({t[i] for t in split}) > 1]
    if len(diff) != 1:
        return None
    vals = [t[diff[0]] for t in split]
    if all(v.isdigit() for v in vals) or len(set(vals)) != len(vals):
        return None
    return vals


def sibling_token(file_path):
    """The token that tells this file apart from its partners in the same folder — the one position where
    it differs from another file of the same type ('In Cell 1-DAPI.tif' next to 'In Cell 1-GFP.tif' ->
    'DAPI'). A purely numeric difference is another image, not another channel. None if there is no single
    such position."""
    if not file_path:
        return None
    stem, ext = os.path.splitext(os.path.basename(file_path))
    toks = tokens(stem)
    diff_at = set()
    try:
        names = os.listdir(os.path.dirname(os.path.abspath(file_path)))
    except OSError:
        return None
    for f in names:
        fs, fe = os.path.splitext(f)
        if fe.lower() != ext.lower() or fs == stem:
            continue
        other = tokens(fs)
        if len(other) != len(toks):
            continue
        d = [i for i, (a, b) in enumerate(zip(toks, other, strict=True)) if a != b]
        if len(d) == 1 and not (toks[d[0]].isdigit() and other[d[0]].isdigit()):
            diff_at.add(d[0])
    return toks[diff_at.pop()] if len(diff_at) == 1 else None


def evidence_label(info):
    """The channel's label when it comes from real evidence (metadata name / wavelength, a name the user
    gave this layout, or the filename), else None. A pixel-measured transmitted modality (Brightfield / DIC /
    Phase) counts; a pixel-measured 'Fluorescence' says nothing about WHICH fluorescence and does not."""
    if not info:
        return None
    src, label = info.get('source'), info.get('label')
    if not label:
        return None
    if src == 'filename':
        # The reader's filename tier is either a channel word it found in the name (evidence) or just the
        # stem's leftover text ('In-Cell', 'Experiment-mM-NaCl'), which says nothing about the channel.
        from pycat.utils.reporters import is_reporter
        return str(label) if is_reporter(label) else None
    if src in _EVIDENCE:
        return str(label)
    if src == 'pixels' and str(label).lower() != 'fluorescence':
        return str(label)
    return None


def stack_channel_label(info, channel_idx, file_path=None, n_channels=None):
    """The channel part of a stack layer's name: 'C<i>-<reporter>' when the reporter is known (metadata, a
    remembered name, or — for a single-channel file — the filename), else just 'C<i>'. Never the position
    guess (which calls channel 0 'DAPI' with no evidence) and never the file stem. The 'C<i>' prefix is what
    ``short_channel_name`` keys result columns on, so it stays."""
    label = evidence_label(info)
    if label is None and n_channels == 1 and file_path:
        label = channel_token(os.path.splitext(os.path.basename(str(file_path)))[0])
    return f"C{channel_idx}-{label}" if label else f"C{channel_idx}"


def unique(names):
    """Make names distinct without hiding them: a repeated name gets its channel number
    (['Green', 'Green'] -> ['Green (Ch1)', 'Green (Ch2)'])."""
    names = [str(n) for n in names]
    counts = {}
    for n in names:
        counts[n.lower()] = counts.get(n.lower(), 0) + 1
    return [f"{n} (Ch{i + 1})" if counts[n.lower()] > 1 else n for i, n in enumerate(names)]


def suggested_name_sets(channel_infos, file_paths, is_mask=False):
    """Whole-set naming suggestions for channels loaded together, best first, as ``[(title, [names])]``.

    One entry per distinct suggestion; every set has one name per channel and its names are distinct.
    The first set is the default the dialog pre-fills (and the no-dialog path applies when it is all
    evidence)."""
    n = len(file_paths)
    infos = list(channel_infos or []) + [None] * max(0, n - len(channel_infos or []))
    stems = [os.path.splitext(os.path.basename(p))[0] for p in file_paths]
    distinct_files = len(set(file_paths)) > 1
    sets = []

    # 1. What the files themselves say: a channel word in each file name, else the word that differs
    #    between the files, else the reader's evidence-backed label.
    diff = distinguishing_tokens(stems) if distinct_files else None
    from_names = []
    for i in range(n):
        tok = channel_token(stems[i]) if distinct_files else None
        tok = tok or (diff[i] if diff else None) or evidence_label(infos[i])
        from_names.append(tok)
    if all(from_names):
        title = "From the file names" if distinct_files else "From the file's metadata"
        sets.append((title, unique(from_names)))
    elif any(from_names):
        sets.append(("From the metadata (unknown channels numbered)",
                     unique([f or f"Ch{i + 1}" for i, f in enumerate(from_names)])))

    # 2. Conventional reporters by spectral band — only when every channel's band is KNOWN (a positional
    #    guess assigns bands by index, which is no evidence at all).
    buckets = [(i or {}).get('bucket') if (i or {}).get('source') not in (None, 'position') else None
               for i in infos]
    if n > 1 and all(b in _BUCKET_REPORTER for b in buckets) and len(set(buckets)) == n:
        sets.append(("By spectral band (typical reporters)", [_BUCKET_REPORTER[b] for b in buckets]))
        sets.append(("By colour", [_BUCKET_COLOUR[b] for b in buckets]))

    sets.append(("Numbered", [f"Ch{i + 1}" for i in range(n)]))
    if n == 2 and not is_mask:
        sets.append(("Workflow roles (segmentation / fluorescence)",
                     ["Segmentation Image", "Fluorescence Image"]))
    if is_mask:
        sets = [(t, [f"{x} Mask" for x in names]) for t, names in sets]

    seen, out = set(), []
    for title, names in sets:
        key = tuple(x.lower() for x in names)
        if key not in seen:
            seen.add(key)
            out.append((title, names))
    return out


def full_layer_name(file_path, short_name):
    """The explicit name kept behind the scenes: '<source file stem> · <short name>'."""
    stem = os.path.splitext(os.path.basename(file_path))[0] if file_path else ''
    return f"{stem} · {short_name}" if stem else str(short_name)


def stamp_full_name(layer, file_path, short_name, role=None, role_chosen=False):
    """Keep the explicit name behind the scenes on a loaded layer: its source file, '<stem> · <short name>'
    and (for the cell workflow) its role. The visible layer name stays the short channel label. Best-effort:
    a layer without a metadata dict is left alone."""
    md = getattr(layer, 'metadata', None)
    if not isinstance(md, dict):
        return
    md['source_filename'] = os.path.basename(str(file_path))
    md['full_name'] = full_layer_name(str(file_path), short_name)
    if role:
        try:
            from pycat.utils.layer_tags import tag_layer
            tag_layer(layer, 'channel_role', role, source='user_set' if role_chosen else 'inferred',
                      overwrite=True)
        except Exception:      # broad-ok: optional_probe — tagging must not break the load
            pass


def output_stem(layer):
    """A save-name suggestion for something exported from ``layer``: '<source file stem>_<layer name>', so an
    export of the short-named 'DAPI' layer suggests 'In Cell 1-DAPI_DAPI', never a bare 'DAPI' that every image
    would share. Falls back to the layer name alone when the layer has no recorded source file."""
    name = str(getattr(layer, 'name', '') or 'layer')
    md = getattr(layer, 'metadata', None)
    src = md.get('source_filename') if isinstance(md, dict) else None
    stem = os.path.splitext(os.path.basename(str(src)))[0] if src else ''
    if stem.lower().endswith('.ome'):
        stem = stem[:-4]
    if stem and name.lower() in stem.lower():
        out = stem                     # 'In Cell 1-DAPI' already says DAPI
    else:
        out = f"{stem}_{name}" if stem else name
    return re.sub(r'[\/:*?"<>|\s]+', '_', out).strip('_')


def single_channel_role(name):
    """The workflow role of a channel loaded ON ITS OWN (split files opened one at a time): a nuclear stain
    outlines the nuclei ('segmentation'), transmitted light has no role, anything else is the fluorescence
    channel. Inferred, never locked — the naming dialog's choice, when there is one, wins."""
    from pycat.utils.reporters import find_reporter
    if re.search(r'(?<![a-z0-9])(dapi|hoechst|draq\s?5|draq\s?7|sir[\s_-]?dna|sir[\s_-]?hoechst)(?![a-z0-9])',
                 str(name), flags=re.IGNORECASE):
        return 'segmentation'
    hit = find_reporter(name)
    if hit and hit[2] == 'transmitted':
        return None
    return 'fluorescence'


def default_roles(names, n, condensate_idx=None):
    """(segmentation channel, fluorescence channel) for the cell workflow, recorded so batch replay never
    has to read a role out of a layer NAME. A name that literally says 'Segmentation' / 'Fluorescence'
    (the legacy role names, still offered as a suggestion) decides; otherwise segmentation is the first
    channel named as a nuclear stain (DAPI / Hoechst / DRAQ5), else the first channel, and fluorescence is the
    designated condensate channel, else the first other channel."""
    low = [str(x).lower() for x in names]
    seg = next((i for i, x in enumerate(low) if 'segmentation' in x), None)
    if seg is None:
        nuclear = [i for i, x in enumerate(low) if re.search(r'(?<![a-z0-9])(dapi|hoechst|draq5)(?![a-z0-9])', x)]
        if len(nuclear) == 1:
            seg = nuclear[0]
    fluor = next((i for i, x in enumerate(low) if 'fluorescence' in x), None)
    if seg is None:
        seg = 0
    if fluor is None:
        if condensate_idx is not None and 0 <= condensate_idx < n:
            fluor = condensate_idx
        else:
            fluor = next((i for i in range(n) if i != seg), seg)
    return seg, fluor
