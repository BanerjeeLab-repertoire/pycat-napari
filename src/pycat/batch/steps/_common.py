"""Shared helpers for the batch replay handlers, moved out of batch_step_registry.py (decomposition,
1.6.150). ONE copy, imported by every family module — duplicating them is the failure mode to avoid."""
from __future__ import annotations

from __future__ import annotations
import traceback
from pathlib import Path
from typing import TYPE_CHECKING
import numpy as np
from pycat.file_io.image_reader import open_image


def _get_data(data_instance, key, default=None):
    """Safely retrieve a value from data_instance.data_repository."""
    return data_instance.data_repository.get(key, default)


def _derive_split_companion_path(primary_path: Path, primary_recorded_stem: str, companion_recorded_stem: str, companion_suffix: str = None) -> Path:
    """Map a recorded split-channel companion file onto the current batch sample.

    Example: recorded files `cell01_DAPI.tif` and `cell01_GFP.tif`; current
    primary is `cell17_DAPI.tif` -> companion becomes `cell17_GFP.tif`.
    """
    primary_stem = primary_path.stem
    # Longest common prefix between the recorded primary and companion.
    i = 0
    while i < min(len(primary_recorded_stem), len(companion_recorded_stem)) and primary_recorded_stem[i] == companion_recorded_stem[i]:
        i += 1
    common_prefix = primary_recorded_stem[:i]
    primary_token = primary_recorded_stem[i:]
    companion_token = companion_recorded_stem[i:]
    if primary_token and primary_stem.endswith(primary_token):
        new_stem = primary_stem[:-len(primary_token)] + companion_token
    elif common_prefix and primary_stem.startswith(common_prefix):
        new_stem = primary_stem[:len(common_prefix)] + companion_token
    else:
        # Last-resort fallback: same stem as current primary. This will only
        # work for extension-split pairs, but gives a clear FileNotFoundError if
        # not present.
        new_stem = primary_stem
    return primary_path.with_name(new_stem + (companion_suffix or primary_path.suffix))


def _source_path_for_recorded_channel(image_path: Path, channel_assignment, channel: int, entry=None) -> Path:
    """Return the actual file that should provide a recorded channel. Pass the recorded ``entry`` itself
    when you have it: a multi-file open records ``channel_num`` 0 for EVERY file, so the number alone
    cannot tell the files apart."""
    if not channel_assignment:
        return image_path
    if entry is None:
        entry = next((e for e in channel_assignment if e.get('channel_num') == channel), None)
    if not entry:
        return image_path
    source_stem = entry.get('source_stem')
    source_suffix = entry.get('source_suffix') or image_path.suffix
    primary = channel_assignment[0]
    primary_stem = primary.get('source_stem')
    # Channels from the first recorded source are read from the current batch
    # file. Channels from later recorded sources are companion split files.
    if not source_stem or source_stem == primary_stem:
        return image_path
    companion = _derive_split_companion_path(image_path, primary_stem or image_path.stem, source_stem, source_suffix)
    if not companion.exists():
        raise FileNotFoundError(
            f"Split-channel companion file not found for {image_path.name}: expected {companion.name}. "
            f"Recorded companion stem was '{source_stem}'.")
    return companion


def _ims_raw_plane(image_path, t=0, c=0, z=0):
    """One raw-count (Y, X) plane of an Imaris .ims file, and its um/px (or None).

    BioIO has no .ims reader, so ``open_image`` raised UnsupportedFileFormatError and batch could not
    open an .ims file at all -- while the GUI opens it with imaris_ims_file_reader (``_open_stack_ims``).
    This is that same reader, through the same helpers (``readers/ims_reader.py``)."""
    from imaris_ims_file_reader.ims import ims as ImsReader
    from pycat.file_io.readers.ims_reader import (_IMS_READ_LOCK, _ims_pixel_size_um,
                                                  _suppress_ims_chunk_prints)
    reader = ImsReader(str(image_path), squeeze_output=False)
    with _IMS_READ_LOCK, _suppress_ims_chunk_prints():
        raw = np.squeeze(np.asarray(reader[int(t), int(c), int(z), :, :]))
    try:
        um = _ims_pixel_size_um(reader, raw.shape[-1])
    except Exception:  # broad-ok: optional_probe -- no pixel size is reported as None
        um = None
    return raw, um, reader


def _load_image(image_path: Path, channel: int = 0):
    """
    Load a single channel of an image file using AICSImage with a tifffile
    fallback for NumPy 2.0 compatibility.

    Returns the plane as a dtype-max-normalised [0, 1] float32 — the SAME
    convention the interactive 2-D loader uses (``to_unit_float32`` /
    ``dtype_conversion_func(data, 'float32')``, see ``stack_access.py``:
    *"[0, 1] is the contract"*, declared by 17 toolbox functions). Previously
    this returned RAW counts (0-65535 for a uint16 source) while the GUI's
    layer held the same pixels divided by 65535 -- same file, same pixels, a
    factor of 65535 apart. Every self-normalising consumer (SNR, GLCM texture,
    ratios) was immune and never showed it, but ``cell_analysis_func`` /
    ``puncta_analysis_func`` report intensity directly with no internal
    normalisation, so batch's cell_df/puncta_df intensity columns came out
    ~65535x the GUI's for the exact same image. Reported by Meet Raval, with
    matching CSVs from both paths (ratio measured at 65,344-65,924x across
    intensity_mean/intensity_total on identical cells/puncta).

    Normalising HERE, once, at the single chokepoint every batch step's image
    data flows through, is what makes this fix hold everywhere rather than
    needing a scale-aware patch at every consumer (the previous, narrower
    attempt at exactly that — matching one function's absolute-threshold logic
    onto raw-counts data — corrupted the image instead, see replay_upscaling's
    history). `_raw_counts`/`_normalize_to_float` (this module) are unaffected
    in spirit: a dtype-max division is a FIXED, frame-independent, purely
    multiplicative rescale (unlike `_normalize_to_float`'s per-frame min-max,
    which shifts the pedestal and IS what the raw-counts fixes were protecting
    against) -- so it does not reintroduce the exposure-dependent partition/
    intensity-ratio bugs those fixes exist for.

    SIGNED integer sources (some camera/acquisition software writes non-negative
    counts into a SIGNED 16-bit TIFF) are cast to uint16 before normalising --
    mirroring `load_into_viewer`'s identical correction for the interactive
    path (`if signedinteger: data = data.astype(np.uint16)`). Without it,
    `to_unit_float32` divides by the SIGNED range's max (32767) instead of
    65535 -- a clean, exact 2x -- for exactly this reason: a signed-vs-unsigned
    dtype disagreement between readers (tifffile reports one TIFF's dtype as
    int16; another reader can report the SAME file differently) is a real, confirmed way for the two paths to disagree
    without either being "wrong" about the file's nominal dtype tag.

    Parameters
    ----------
    image_path : Path
    channel : int
        Which channel to load (C index). Defaults to 0. Use _load_all_channels
        when the recorded channel_assignment needs to select a specific
        non-zero channel for a given image type (e.g. Segmentation vs
        Fluorescence Image came from different channels in the GUI session).
    """
    from pycat.file_io.stack_access import to_unit_float32

    def _to_unit_float32_gui_convention(arr):
        arr = np.asarray(arr)
        if np.issubdtype(arr.dtype, np.signedinteger):
            arr = arr.astype(np.uint16)
        return to_unit_float32(arr, arr.dtype)

    # The pixel size comes back ONLY when the file's own is clearly correct, else None -- the caller then
    # takes the user's (``utils.pixel_size``: recorded in the config, else the remembered user setting).
    microns_per_pixel = None
    if Path(image_path).suffix.lower() == '.ims':
        from pycat.utils.pixel_size import file_pixel_size_if_clear
        raw, um, _ = _ims_raw_plane(image_path, c=channel)
        return _to_unit_float32_gui_convention(raw), file_pixel_size_if_clear(um)
    img = open_image(str(image_path))
    # `get_image_data` LOADS THE WHOLE SCENE (documented, both libraries). `read_plane`
    # pulls exactly one YX plane through the lazy API — which matters in batch, where this
    # runs once per file per step.
    from pycat.file_io.image_reader import read_plane, read_plane_samples
    n_samples = int(getattr(img.dims, 'S', 1) or 1)
    if n_samples > 1:
        # RGB samples are channels in the GUI (``read_2d_image_channels``: channel c's samples in
        # order), so recorded channel k is sample k % S of channel k // S -- the same pixels.
        data = read_plane_samples(img, path=str(image_path), scene=0, t=0,
                                  c=channel // n_samples)[..., channel % n_samples]
    else:
        data = read_plane(img, path=str(image_path), scene=0, t=0, c=channel)
    data = _to_unit_float32_gui_convention(data)
    try:
        from pycat.utils.pixel_size import file_pixel_size_if_clear
        px_size = img.physical_pixel_sizes
        if px_size.X and px_size.Y:
            microns_per_pixel = file_pixel_size_if_clear((float(px_size.X) + float(px_size.Y)) / 2.0, image=img)
            if microns_per_pixel is not None:
                microns_per_pixel = float(px_size.Y)       # the value batch has always used, when it is right
    except Exception:  # broad-ok: optional_probe — an unreadable scale is "not clearly correct" (None)
        pass
    if microns_per_pixel is None:      # what the reader missed, recovered as the GUI loaders do
        from pycat.batch.pixel_size_gate import recovered_pixel_size
        microns_per_pixel = recovered_pixel_size(image_path)[0]
    return data, microns_per_pixel


def _load_stack(image_path: Path, channel: int = 0):
    """One channel of the movie as a lazy (T, H, W) view in RAW counts (dtype kept), or None if not a movie.

    The movie is opened exactly as the viewer opens it (`file_io.movie_source.open_movie`: the same per-format
    lazy reader -- TIFF pages, Imaris, CZI) and read one frame at a time as the steps ask, so batch memory no
    longer holds the movie, and ``.ims`` opens in batch as it does in the viewer (1.7.006). The time-series
    analyses are written against raw counts (opto kinetics, partition, the camera offset), so the view hands
    out the source's counts -- the values this loader has always produced. ``replay_open_stack`` used to
    delegate to ``replay_open_image``, which reads ONE plane -- so a batch over a movie handed every
    time-series step a 2-D image and each skipped it as "not a (T, H, W) stack" (real-data harness, 1.7.005)."""
    from pycat.file_io.movie_source import RawCountFrames, open_movie
    source = open_movie(image_path, channel)
    return None if source is None else RawCountFrames(source)


def _load_time_stack(image_path: Path, channel: int = 0):
    """A (T, H, W) movie of one channel in raw counts, for the time-series panels' replays: the image reader's
    T axis, or -- for a TIFF whose pages ARE the frames but the reader does not call them T (an RGB time series
    reads as T=1, C=frames, S=3) -- the TIFF's own series, one sample/channel of it. None if neither is a movie."""
    stack = _load_stack(image_path, channel)
    if stack is not None:
        return stack
    if Path(image_path).suffix.lower() not in ('.tif', '.tiff'):
        return None
    import tifffile
    with tifffile.TiffFile(str(image_path)) as tif:
        series = tif.series[0]
        axes, arr = series.axes, series.asarray()
        pages = tif.pages
        if arr.ndim == 2 and len(pages) > 1 and all(p.shape == pages[0].shape for p in pages):
            # one page per frame, each its own series (a MicroManager per-page-timed TIFF): the pages ARE the
            # movie, as the GUI's page stack reads them
            return np.stack([p.asarray() for p in pages])
    if 'S' in axes:                           # RGB samples: the panel analyses one colour of the movie
        arr = np.take(arr, channel, axis=axes.index('S'))
        axes = axes.replace('S', '')
    if 'C' in axes and arr.ndim > 3:
        arr = np.take(arr, channel, axis=axes.index('C'))
        axes = axes.replace('C', '')
    return arr if arr.ndim == 3 and arr.shape[0] > 1 else None


def _session_time_stack(state: dict, image_path: Path, channel: int = 0):
    """The (T, H, W) movie a time-series panel analysed: the stack ``open_stack`` loaded (it records the frame
    count), else the file's own frames. A 3-D ``state['image']`` is NOT enough on its own -- ``open_image`` of an
    RGB frame leaves (H, W, 3) there, and taking that for a three-frame movie measured the wrong pixels."""
    image = state.get('image')
    dr = getattr(state.get('data_instance'), 'data_repository', {}) or {}
    if (image is not None and np.ndim(image) == 3 and dr.get('timeseries_n_frames') == np.shape(image)[0]
            and int(channel) == int(state.get('_stack_channel', 0))):
        return image                        # the lazy movie: FRAP / fusion / VPT / temperature read it per frame
    # another channel than the one open_stack loaded (a FRAP/fusion step recorded channel 1): that channel
    return _load_time_stack(image_path, channel)


def _resolve_entry_for_role(channel_assignment, role: str, default: int = 0):
    """The recorded ``channel_assignment`` entry that plays a workflow ROLE ('Segmentation' /
    'Fluorescence'), or None when nothing was recorded.

    New recordings carry the role explicitly (``entry['role']``): the layer names are the user's own
    (DAPI / GFP / Ch1) and say nothing about roles. Older recordings have no role field; for them the
    legacy keyword match on the name decides, then the entry for channel ``default``."""
    if not channel_assignment:
        return None
    target = role.lower()
    if any('role' in e for e in channel_assignment):
        hit = next((e for e in channel_assignment if (e.get('role') or '').lower() == target), None)
        if hit is not None:
            return hit
    hit = next((e for e in channel_assignment if target in (e.get('layer_name') or '').lower()), None)
    if hit is not None:
        return hit
    return next((e for e in channel_assignment if e.get('channel_num') == default), None)


def _resolve_channel_for_layer(channel_assignment, layer_name_substring: str, default: int = 0) -> int:
    """
    Look up which channel was assigned to a given layer name during the
    original GUI session, so batch replay uses the same channel for the
    same image type (e.g. "Segmentation Image" vs "Fluorescence Image").

    Works for any number of recorded channels (2, 3, 4+). If more than one
    channel name matches the substring (e.g. a 3+ fluorophore file where
    two layers both contain "Fluorescence"), the first match by channel
    index is used and a warning is printed — callers needing a *specific*
    additional channel beyond the primary seg/fluor pair should instead
    look it up directly from state['channels_by_name'] by its exact
    recorded layer name.

    Parameters
    ----------
    channel_assignment : list of dict or None
        The recorded 'channel_assignment' from the open_image step, each
        dict having 'channel_num' and 'layer_name' keys.
    layer_name_substring : str
        Substring to match against recorded layer_name (case-insensitive),
        e.g. "Segmentation" or "Fluorescence".
    default : int
        Channel index to use if no assignment was recorded or no match found.

    Returns
    -------
    int — the channel index to load.
    """
    if not channel_assignment:
        return default
    target = layer_name_substring.lower()
    if any('role' in e for e in channel_assignment):
        hit = next((e for e in channel_assignment if (e.get('role') or '').lower() == target), None)
        if hit is not None:
            return hit.get('channel_num', default)
    matches = [entry for entry in channel_assignment
               if target in entry.get('layer_name', '').lower()]
    if not matches:
        return default
    if len(matches) > 1:
        names = [m.get('layer_name') for m in matches]
        print(f"[PyCAT Batch]   Note: multiple channels matched '{layer_name_substring}' "
              f"({names}) — using the first: '{matches[0].get('layer_name')}'. "
              f"For files with 3+ fluorophores, reference additional channels "
              f"directly via state['channels_by_name'][exact_layer_name].")
    return matches[0].get('channel_num', default)


def _active_layer_channel_role(state: dict, active_name: str):
    """**Was the recorded active layer the primary (segmentation) channel, or a
    secondary (fluorescence / companion) one — and if secondary, which
    ``channels_by_name`` key is it?**

    ``preprocessing``/``background_removal`` used to decide this with a single
    keyword test — ``'fluorescence' in active_name`` — which only works when the
    GUI's generic placeholder names ("Segmentation Image"/"Fluorescence Image")
    were actually used. A split-file recording (two separate ``open_image``
    steps, e.g. an ``*_DAPI.tif`` + ``*_GFP.tif`` pair) or a channel-assignment
    dialog with the sample's own identity as the layer name (PyCAT's
    ``derive_layer_name``, e.g. "In_Cell"/"In_Cell [1]") never contains that
    keyword, so the check silently returned ``False`` for every step that
    genuinely ran on the companion channel — and preprocessing/background
    removal ran on the DAPI/segmentation image every time, no matter what the
    GUI recorded.

    The second, more general signal: the recorded name matches (by substring,
    the same test ``_resolve_image_layer`` already uses for named channels) a
    ``channels_by_name`` entry that is NOT the primary segmentation channel.
    That covers exactly the split-file / sample-identity-named case, without
    touching the keyword path multi-channel configs already rely on.

    "Is this the primary channel" is checked by NAME first
    (``state['_primary_channel_name']``, set once at open_image time by both
    the split-file and channel-assignment loaders) rather than array identity,
    because ``replay_upscaling`` only re-upscales a ``channels_by_name`` entry
    that is NOT (at upscale time) identical to the pre-upscale
    ``state['image']`` — so a channel-assignment recording's own segmentation-
    channel entry is deliberately left pointing at the stale pre-upscale array
    forever after, and an identity check against the CURRENT ``state['image']``
    would then wrongly call it "not primary" once upscaling has run. The
    per-entry identity check in the loop below is a second, redundant guard for
    the split-file case, where the primary is never added to
    ``channels_by_name`` at all.

    A NAIVE substring test is not enough, though: napari disambiguates a
    duplicate layer NAME with a ``" [N]"`` suffix ("In_Cell" and "In_Cell
    [1]"), so the primary's own recorded name is itself a substring of the
    companion's ("in_cell" is inside "upscaled in_cell [1]") — the companion
    would otherwise be misrouted to the primary. The LONGEST matching known
    name wins, so a companion's longer, more specific name always beats the
    shorter primary name it happens to share a prefix with.

    Returns ``(is_fluor, channel_key)`` — ``channel_key`` is ``None`` unless the
    match came from a named channel (so the caller can write processed output
    to ``channels_processed_by_name[channel_key]``, keeping later lookups of
    that recorded name in sync — mirroring what ``replay_upscaling`` already
    does for the raw channel on upscale).
    """
    if 'fluorescence' in active_name:
        return True, None
    primary = state.get('image')
    primary_name = str(state.get('_primary_channel_name') or '').lower()
    best_len, best_key = -1, None
    if primary_name and primary_name in active_name:
        best_len = len(primary_name)                  # best_key stays None: "it's the primary"
    for key, arr in (state.get('channels_by_name') or {}).items():
        if arr is primary:
            continue                      # this name IS the segmentation channel
        lk = key.lower()
        if lk and lk in active_name and len(lk) > best_len:
            best_len, best_key = len(lk), key
    return (best_key is not None), best_key


def _save_array(arr: np.ndarray, path: Path):
    """Save a numpy array as a TIFF."""
    from skimage import io
    io.imsave(str(path), arr)


def _raw_counts(arr):
    """The image in RAW detector counts. For INTENSITY measurements.

    ``_normalize_to_float`` min-max normalises to [0, 1], which is required by several
    skimage functions and is correct for SEGMENTATION. It is **fatal for any intensity
    measurement**: it maps the image MINIMUM to zero, silently subtracting an uncontrolled
    floor — the darkest noise pixel in that particular field.

    Measured on the in-vitro partition coefficient, with a **true Kp of 30** throughout:

    ==========  ====================
    noise sd    reported "partition"
    ==========  ====================
    2           **323.5**
    5           130.0
    15          44.0
    30          **22.5**
    ==========  ====================

    A 14x swing driven entirely by the exposure. Optical density is worse still, because
    it is a LOG of a ratio: the strongest condensate — the one that SETS the image minimum
    — has its OD diverge.

    Intensity ratios need raw counts. See 1.5.424 / 1.5.425.
    """
    if arr is None:
        return None
    a = np.asarray(arr).astype(np.float64)
    return a


def _normalize_to_float(arr: np.ndarray) -> np.ndarray:
    """
    Normalize an image to [0, 1] float32.
    skimage functions (equalize_adapthist, etc.) require float images in
    [-1, 1].  Raw images from file are uint16/uint8 with values up to 65535.
    """
    arr = np.asarray(arr).astype(np.float32)
    mn, mx = arr.min(), arr.max()
    if mx > 1.0 or mn < 0.0:
        arr = (arr - mn) / (mx - mn + 1e-8)
    return arr


def _resolve_image_layer(state: dict, layer_name, fallback=None):
    """
    Resolve a RECORDED napari layer name to the actual array in ``state``.

    The GUI records which layer each step operated on (e.g.
    ``"Upscaled Fluorescence Image"`` or a sample-identity name from a
    split-file recording, ``"Enhanced Background Removed Pre-Processed
    Upscaled In_Cell [1]"``). Replay must honour that recorded name instead of
    assuming a fixed channel/stage, otherwise a step can silently run on the
    wrong channel (e.g. Cellpose running on the wrong channel, or getting the
    ENHANCED image where the recording asked for the RAW one).

    Resolution uses two independent facts encoded in the layer name:

      1. WHICH CHANNEL  — the primary/segmentation channel (the "Segmentation"
         keyword, OR ``state['_primary_channel_name']`` — the recorded name a
         split-file/sample-identity recording actually uses, e.g. "In_Cell");
         "Fluorescence"; or a named extra channel from
         ``state['channels_by_name']`` (split-file companions, 3+ fluorophore
         files).
      2. WHICH STAGE    — raw (upscaled) vs preprocessed / background-removed.
         The primary/fluorescence roles each have a dedicated raw + processed
         pair of state slots (``image``/``preprocessed``,
         ``fluorescence_image``/``preprocessed_fluorescence``). A named extra
         channel gets the SAME two-slot treatment via
         ``channels_by_name`` (raw) / ``channels_processed_by_name``
         (preprocessed, then overwritten by background-removed) — a single
         shared slot per name cannot tell "raw" and "processed" apart, and a
         step recorded BEFORE preprocessing (e.g. cell_analysis reading the
         raw upscaled channel) would otherwise silently receive whatever a
         LATER-run preprocessing step left behind.

    Parameters
    ----------
    state : dict          per-file replay state.
    layer_name : str|None the recorded layer name to resolve.
    fallback : ndarray    array to return if ``layer_name`` is missing/'None'
                          or cannot be matched.

    Returns
    -------
    numpy.ndarray
    """
    if not layer_name or str(layer_name).strip().lower() == 'none':
        return fallback

    name = str(layer_name).lower()

    # --- which processing stage? (most-processed keyword wins) -------------
    is_processed = ('background removed' in name
                    or 'bg removed' in name
                    or 'pre-processed' in name
                    or 'preprocessed' in name)

    # --- which channel? ----------------------------------------------------
    if 'segmentation' in name:
        if is_processed:
            return state.get('preprocessed', state['image'])
        return state['image']

    if 'fluorescence' in name:
        if is_processed:
            return state.get('preprocessed_fluorescence',
                             state.get('fluorescence_image', state['image']))
        return state.get('fluorescence_image', state['image'])

    # --- name-based resolution (split-file / sample-identity-named configs) ---
    #
    # Napari disambiguates a duplicate layer NAME with a " [N]" suffix ("In_Cell" and
    # "In_Cell [1]"), so the primary's own recorded name can be a SUBSTRING of a
    # companion's ("in_cell" is inside "upscaled in_cell [1]") — a plain substring
    # test would misroute the companion to the primary. The LONGEST matching known
    # name wins: a companion's longer, more specific name always beats the shorter
    # primary name it happens to share a prefix with.
    primary_name = str(state.get('_primary_channel_name') or '').lower()
    channels_raw = state.get('channels_by_name') or {}
    best_len, best_key = -1, None                 # best_key stays None while the primary leads
    if primary_name and (primary_name in name or name in primary_name):
        best_len = len(primary_name)
    for key in channels_raw:
        lk = key.lower()
        if lk and (lk in name or name in lk) and len(lk) > best_len:
            best_len, best_key = len(lk), key

    if best_len >= 0 and best_key is None:
        if is_processed:
            return state.get('preprocessed', state['image'])
        return state['image']

    if best_key is not None:
        if is_processed:
            proc = (state.get('channels_processed_by_name') or {}).get(best_key)
            if proc is not None:
                return proc
        return channels_raw.get(best_key, fallback)

    return fallback


def _ivf_droplet_mask_and_image(state):
    """Fetch the in vitro droplet mask and a 2D fluorescence image from state."""
    mask = state.get('ivf_droplet_mask')
    if mask is None:
        mask = state.get('labeled_cells')
    # ── The ORIGINAL image, NOT `preprocessed` ─────────────────────────────────
    #
    # `state['preprocessed']` is the output of `pre_process_image`: a white top-hat, a LoG
    # enhancement and WBNS wavelet denoising. That chain is built for SEGMENTATION, and it
    # is designed to destroy exactly the thing an intensity measurement needs.
    #
    # Measured on a droplet field with a TRUE Kp of 30:
    #
    #     image                    I_dense   I_dilute   ratio
    #     RAW counts                3500.1      600.0    5.83
    #     after white-tophat        2914.4       14.6  199.27   <- background REMOVED
    #     after tophat + LoG          48.6       -4.1  -11.96   <- NEGATIVE
    #
    # The white top-hat removes the background — which is its purpose — so the dilute phase
    # goes to ~0 and the ratio explodes. The LoG is a SIGNED operator centred on zero, so
    # the dilute-phase mean goes NEGATIVE, and **a ratio of two numbers straddling zero is
    # not a physical quantity at all.** A negative partition coefficient.
    #
    # This is a deeper version of the normalisation bug (1.5.424-426): normalisation moved
    # the zero point, but the preprocessing chain removes the background entirely and then
    # takes a signed derivative of it. Intensity measurements need the ORIGINAL image.
    img = state.get('image')
    if img is None:
        img = state.get('preprocessed')      # nothing else available; better than failing
    img = _raw_counts(img) if img is not None else None
    if img is not None and img.ndim == 3:
        img = img[0]
    return mask, img


# The batch analysis steps that produce a per-object measurement table, and the (entity_type, state / data-
# instance key) of that table — so each such step's outcome can carry a typed AnalysisResult (typed-result-
# models), not just a status. Keyed by the _STEP_MAP step name.
_ANALYSIS_STEP_TABLES = {
    'cell_analysis':          ('cell', 'cell_df'),
    'ivf_droplet_analysis':   ('condensate', 'ivf_droplet_df'),
    'bf_condensate_analysis': ('condensate', 'bf_condensate_df'),
}


def analysis_results_for_step(step_name, state):
    """The typed ``AnalysisResult`` output(s) of a batch analysis ``step_name``, or ``()``.

    When a step produced a known per-object measurement table, wrap it in an ``AnalysisResult`` — validated
    identity (a non-empty operation_id / entity_type, a real DataFrame) — so the step's outcome carries the
    STRUCTURED result, not just a status. Additive: it reads the table the step already wrote (from the
    ``data_instance`` or ``state``), changes nothing, and never raises into the run."""
    from pycat.plugins.registry import plugin_step_tables
    spec = _ANALYSIS_STEP_TABLES.get(step_name) or plugin_step_tables().get(step_name)
    if spec is None:
        return ()
    entity_type, key = spec
    di = state.get('data_instance')
    table = di.get_data(key) if di is not None and hasattr(di, 'get_data') else None
    if table is None:
        table = state.get(key)
    if table is None or not hasattr(table, 'columns'):
        return ()
    try:
        from pycat.utils.result_models import AnalysisResult
        return (AnalysisResult(operation_id=step_name, entity_type=entity_type, measurements=table),)
    except Exception:  # broad-ok: optional_probe -- AnalysisResult is result metadata; a bad table must not fail the step
        return ()
