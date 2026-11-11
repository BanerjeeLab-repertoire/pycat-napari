"""
PyCAT Channel Identification Utilities
========================================
Identifies fluorophore/channel identity from heterogeneous microscope
metadata, with a deterministic fallback when no metadata is available.

Different microscopes and software (Zeiss/ZEN, Andor/Fusion, Nikon/NIS,
Leica/LAS X, ImageJ/Fiji, etc.) all record channel information differently —
some store fluorophore names, some store excitation/emission wavelengths,
some store nothing useful at all. This module centralizes the logic for
inferring a human-readable, consistent channel label from whatever is
available, with a position-based fallback so behavior is always predictable.

Design
------
Three-tier strategy, in priority order:
  1. Explicit fluorophore name in metadata (e.g. "DAPI", "EGFP", "mCherry")
     — matched against a lookup table of common fluorophore name patterns.
  2. Emission wavelength in metadata — bucketed into spectral regions
     (UV/blue, green, red, far-red) and mapped to a common name.
  3. Position-based fallback — channel 0 assumed DAPI/blue, channel 1
     assumed green, channel 2 assumed red, channel 3+ assumed far-red,
     following the most common convention in fluorescence imaging.

This keeps behavior deterministic and microscope-agnostic: any file with
proper metadata gets accurate names, and any file without metadata still
gets sensible, consistent default names rather than "Channel 0/1/2".

Author
------
    Gable Wadsworth / Christian Neureuter, Banerjee Lab, SUNY Buffalo

Date
----
    2025
"""

from __future__ import annotations
import re
from typing import Optional


# ---------------------------------------------------------------------------
# Fluorophore name pattern lookup
# ---------------------------------------------------------------------------
# Each entry: (regex pattern matched case-insensitively against any
# fluorophore/channel name string, display label, spectral bucket)

_FLUOROPHORE_PATTERNS = [
    # Boundaries use (?:^|[^a-z0-9]) ... (?:[^a-z0-9]|$) rather than \b, because
    # real channel names embed the fluorophore between underscores/digits
    # (e.g. "488_GFP_CF40um_z", "594_mCherry_CF40") where \b does NOT fire
    # (underscore is a word char). This matches the token wherever it sits.
    # UV / blue (nuclear stains)
    (r"dapi",                              "DAPI",      "blue"),
    (r"hoechst",                           "Hoechst",   "blue"),
    (r"(?:^|[^a-z])draq5?(?:[^a-z]|$)",    "DRAQ",      "blue"),

    # Green
    (r"(?:^|[^a-z])egfp(?:[^a-z]|$)|(?:^|[^a-z])gfp(?:[^a-z]|$)", "EGFP", "green"),
    (r"(?:^|[^a-z0-9])alexa\s*488(?:[^0-9]|$)|(?:^|[^a-z])af488(?:[^0-9]|$)", "Alexa488", "green"),
    (r"(?:^|[^a-z])fitc(?:[^a-z]|$)",      "FITC",      "green"),
    (r"(?:^|[^a-z])green(?:[^a-z]|$)",     "Green",     "green"),

    # Red / orange
    (r"(?:^|[^a-z])mcherry(?:[^a-z]|$)",   "mCherry",   "red"),
    (r"(?:^|[^a-z])mscarlet(?:[^a-z]|$)",  "mScarlet",  "red"),
    (r"(?:^|[^a-z])tdtomato(?:[^a-z]|$)",  "tdTomato",  "red"),
    (r"(?:^|[^a-z])rfp(?:[^a-z]|$)",       "RFP",       "red"),
    (r"(?:^|[^a-z0-9])alexa\s*568(?:[^0-9]|$)|(?:^|[^a-z])af568(?:[^0-9]|$)", "Alexa568", "red"),
    (r"(?:^|[^a-z0-9])alexa\s*594(?:[^0-9]|$)|(?:^|[^a-z])af594(?:[^0-9]|$)", "Alexa594", "red"),
    (r"texas\s*red",                       "TexasRed",  "red"),
    (r"(?:^|[^a-z])tritc(?:[^a-z]|$)",     "TRITC",     "red"),
    (r"(?:^|[^a-z])red(?:[^a-z]|$)",       "Red",       "red"),

    # Far-red
    (r"(?:^|[^a-z])cy5(?:[^a-z]|$)",       "Cy5",       "far_red"),
    (r"(?:^|[^a-z0-9])alexa\s*647(?:[^0-9]|$)|(?:^|[^a-z])af647(?:[^0-9]|$)", "Alexa647", "far_red"),
    (r"(?:^|[^a-z])apc(?:[^a-z]|$)",       "APC",       "far_red"),
    (r"far\s*red",                         "FarRed",    "far_red"),

    # Transmitted / brightfield / DIC — not fluorescence. BFPreAm / BFPreAmp
    # is the Andor/Fusion brightfield-pre-amplifier channel name.
    (r"(?:^|[^a-z])dic(?:[^a-z]|$)|(?:^|[^a-z])phase(?:[^a-z]|$)|brightfield|"
     r"bfpreamp?|(?:^|[^a-z])bf(?:[^a-z]|$)|(?:^|[^a-z])pmt(?:[^a-z]|$)|transmit",
                                            "Transmitted", "transmitted"),
]

# Emission wavelength → spectral bucket (nm ranges)
_WAVELENGTH_BUCKETS = [
    (300, 480, "blue",    "DAPI/Blue"),
    (480, 560, "green",   "Green"),
    (560, 620, "red",     "Red"),
    (620, 750, "far_red", "FarRed"),
]

# Position-based fallback — index 0,1,2,3... → (bucket, label)
_POSITION_FALLBACK = [
    ("blue",    "DAPI"),
    ("green",   "Green"),
    ("red",     "Red"),
    ("far_red", "FarRed"),
]


def _match_fluorophore_name(name: Optional[str]) -> Optional[tuple[str, str]]:
    """Try to match a free-text channel/fluorophore name against known patterns.
    Returns (label, bucket) or None if no match."""
    if not name:
        return None
    name_lower = name.lower()
    for pattern, label, bucket in _FLUOROPHORE_PATTERNS:
        if re.search(pattern, name_lower):
            return label, bucket
    # Everything the table above does not list — any '<x>FP<n>' protein, every numbered dye family, sensors,
    # named stains — from the shared registry, so the reader and the layer names recognise the same reporters.
    from pycat.utils.reporters import reporter_band
    return reporter_band(name)


_GENERIC_STEM_TOKENS = frozenset({
    'image', 'img', 'stack', 'file', 'channel', 'chan', 'scan', 'series', 'untitled',
    'export', 'ome', 'tif', 'tiff', 'data', 'acquisition', 'position', 'pos', 'crop', 'copy',
})


def _stem_distinguishing_text(file_stem: Optional[str]) -> Optional[str]:
    """The part of a file stem that actually identifies the content, or ``None`` if the stem is only
    generic/numeric.

    Splits on the usual separators and keeps tokens carrying real text — not a bare number, not a generic
    word like ``image``/``stack``. ``'Image1-mysample'`` -> ``'mysample'``; ``'Image1'`` / ``'stack_001'``
    -> ``None``. This is what decides whether the user's own filename beats a generic pixel/position guess:
    a name the user chose is information; ``'Image1'`` is not.
    """
    if not file_stem:
        return None
    kept = []
    for tok in re.split(r'[^A-Za-z0-9]+', str(file_stem)):
        alpha = re.sub(r'\d+', '', tok)          # strip digits: 'image1' -> 'image'
        if len(alpha) < 2:                        # a bare number or single letter distinguishes nothing
            continue
        if alpha.lower() in _GENERIC_STEM_TOKENS:
            continue
        kept.append(tok)
    return '-'.join(kept) if kept else None


def _match_wavelength(emission_nm: Optional[float]) -> Optional[tuple[str, str]]:
    """Bucket an emission wavelength into a spectral region.
    Returns (label, bucket) or None if no match / out of range."""
    if emission_nm is None:
        return None
    try:
        emission_nm = float(emission_nm)
    except (TypeError, ValueError):
        return None
    for lo, hi, bucket, label in _WAVELENGTH_BUCKETS:
        if lo <= emission_nm < hi:
            return label, bucket
    return None


_TRANSMITTED_MODES = re.compile(r"bright\s*field|transmi|\bdic\b|phase|\bbf\b", re.I)
#: A 3-digit laser line at the start of an instrument setting name ('488_GFP_CF40um', '638_Cy5') -- the one
#: number in such a name that IS a hardware fact.
_LEADING_LINE = re.compile(r"^\s*(\d{3})(?!\d)")


def _wavelength_label(excitation_nm, emission_nm, channel_name, fallback):
    """The label for a channel identified from ACQUISITION METADATA (1.7.002).

    A fluorophore name in metadata is an instrument SETTING NAME someone typed: an Andor rep wrote 'GFP' into the
    488 setting, so every 488 acquisition on that system claims to be GFP, whether the dye was GFP, Alexa 488 or
    fluorescein. The hardware only knows the laser line. So metadata-derived fluorescence channels are labelled
    by what the hardware knows: the excitation wavelength ('488'), else a leading laser line in the setting name,
    else the emission ('Em521'), else the spectral bucket's colour name. The matched fluorophore is kept as
    ``fluorophore_hint`` -- a hint, never the label. (A fluorophore in the FILE NAME is the experimenter's own
    statement and is still used as the label.)"""
    try:
        v = float(excitation_nm)
        if 300 <= v <= 900:
            return f"{int(round(v))}"
    except (TypeError, ValueError):
        pass
    m = _LEADING_LINE.match(channel_name or '')
    if m and 300 <= int(m.group(1)) <= 900:
        return m.group(1)
    try:
        v = float(emission_nm)
        if 300 <= v <= 900:
            return f"Em{int(round(v))}"
    except (TypeError, ValueError):
        pass
    return fallback


#: Pixel-classified modality -> (label, bucket) for the Tier 2c guess.
_MODALITY_LABEL = {
    'fluorescence': ('Fluorescence', 'unknown'),
    'brightfield':  ('Brightfield', 'transmitted'),
    'dic':          ('DIC', 'transmitted'),
    'phase':        ('Phase', 'transmitted'),
    'transmitted':  ('Transmitted', 'transmitted'),
}


def _mode_identity(acquisition_mode):
    """(label, bucket) when the acquisition MODE says transmitted light -- a hardware fact that outranks any
    name/wavelength (an Andor brightfield channel records a nominal 500 nm and was otherwise named Green)."""
    if acquisition_mode and _TRANSMITTED_MODES.search(str(acquisition_mode)):
        return ("Brightfield" if re.search(r"bright", str(acquisition_mode), re.I) else "Transmitted"), "transmitted"
    return None


def _hardware_label(label, bucket, source, excitation, emission, name):
    """(label, fluorophore_hint): a metadata-derived FLUORESCENCE identity is relabelled by what the hardware
    knows (see ``_wavelength_label``); the matched fluorophore name survives only as the hint."""
    if source not in ("name", "wavelength") or bucket in ("transmitted", "unknown"):
        return label, None
    colour = {"blue": "Blue", "green": "Green", "red": "Red", "far_red": "FarRed"}.get(bucket, label)
    return _wavelength_label(excitation, emission, name, fallback=colour), (label if source == "name" else None)


def channel_needs_identity(channel_info) -> bool:
    """True when a channel has NO usable identity — it fell all the way through the fluorophore / channel-name
    / filename / emission / pixel tiers to the last-resort POSITION guess ('C0-Blue'-style). That is the only
    case the sidecar Part 4 identity prompt is shown for: a channel identified from real evidence (any other
    ``source``) is never asked about, so the prompt-only-when-genuinely-missing discipline holds."""
    if not channel_info:
        return True
    return (channel_info or {}).get('source') == 'position'


def identify_channel(
    channel_index: int,
    fluorophore_name: Optional[str] = None,
    channel_name: Optional[str] = None,
    emission_wavelength: Optional[float] = None,
    excitation_wavelength: Optional[float] = None,
    pixel_frame=None,
    file_stem: Optional[str] = None,
    acquisition_mode: Optional[str] = None,
) -> dict:
    """
    Identify a channel's display label using a three-tier strategy.

    Parameters
    ----------
    channel_index : int
        Zero-based channel index — used for the position-based fallback
        and always included in the output label for disambiguation.
    fluorophore_name : str, optional
        Explicit fluorophore name from metadata (e.g. OME 'Fluor' attribute).
    channel_name : str, optional
        Generic channel name from metadata (e.g. OME 'Name' attribute,
        IMS 'ChannelName'). Checked if fluorophore_name doesn't match.
    emission_wavelength : float, optional
        Emission wavelength in nm, used if name-based matching fails.
    excitation_wavelength : float, optional
        Excitation wavelength in nm — used only for the transmitted-light
        heuristic when emission is unavailable (PMT/transmitted channels
        often only record excitation).
    file_stem : str, optional
        The source file's stem ('Image1-GFP'). Matched below real metadata but above the pixel/
        position guess; its distinguishing text is kept when nothing else matches, so a derived
        name is never worse than the one the user gave the file.
    acquisition_mode : str, optional
        IMS ``MicroscopeMode`` etc.; a transmitted-light mode wins (``_mode_identity``). Metadata-derived
        fluorescence is labelled by excitation wavelength, its name returned as ``fluorophore_hint``.

    Returns
    -------
    dict with keys:
        label    : str   — short display label, e.g. "DAPI", "EGFP", "C2-Red"
        source   : str   — how it was determined: "name", "filename", "wavelength", "pixels", or "position"
        bucket   : str   — spectral bucket: blue/green/red/far_red/transmitted/unknown
        layer_name : str — full suggested napari layer name, e.g. "C0-DAPI"
    """
    # Tier 0: transmitted-light acquisition mode; Tier 1: explicit fluorophore name
    source = "name"
    result = _mode_identity(acquisition_mode) or _match_fluorophore_name(fluorophore_name)

    # Tier 1b: generic channel name (some software only populates this)
    if result is None:
        result = _match_fluorophore_name(channel_name)

    # Tier 1c: the FILENAME. A plain 2D TIFF often carries the fluorophore ONLY here ('Image1-GFP.tif');
    # the user's own label beats the pixel/position guess but stays under real metadata (Tiers 1/1b/2).
    if result is None and file_stem:
        result = _match_fluorophore_name(file_stem)
        if result is not None:
            source = "filename"

    # Tier 2: emission wavelength
    if result is None:
        result = _match_wavelength(emission_wavelength)
        source = "wavelength"

    # Tier 2b: if no emission but excitation suggests transmitted light
    # (PMT detectors used for transmitted/DIC often share the excitation
    # laser with a fluorescence channel but have no emission filter)
    if result is None and excitation_wavelength is not None and channel_name:
        if re.search(r"\bpmt\b|transmit|\bt\s*pmt\b", channel_name.lower()):
            result = ("Transmitted", "transmitted")
            source = "name"

    # Tier 2c: measure the PIXELS when metadata is silent. Camera-only
    # acquisitions carry no fluor/emission/name, so rather than fall straight to
    # a meaningless position guess, classify the modality from a frame
    # (fluorescence vs brightfield/DIC/phase). Only used when we have pixels and
    # nothing better matched.
    if result is None and pixel_frame is not None:
        try:
            from pycat.utils.channel_modality import classify_channel_from_pixels
            modality, conf = classify_channel_from_pixels(pixel_frame)
            if modality is not None and conf >= 0.5:
                result = _MODALITY_LABEL.get(modality)
                source = "pixels"
        except Exception:
            pass

    # Tier 3: position-based fallback
    if result is None:
        source = "position"
        if channel_index < len(_POSITION_FALLBACK):
            result = _POSITION_FALLBACK[channel_index]
        else:
            result = (f"Ch{channel_index}", "unknown")

    label, bucket = result
    label, fluorophore_hint = _hardware_label(label, bucket, source, excitation_wavelength, emission_wavelength,
                                              channel_name or fluorophore_name)

    # Never produce a name WORSE than the input: if only the modality (pixels) or a bare position was
    # found but the file stem carries real text, keep it (the bucket is retained so the colormap tracks).
    if source in ("pixels", "position"):
        stem_text = _stem_distinguishing_text(file_stem)
        if stem_text:
            label = stem_text
            source = "filename"

    layer_name = f"C{channel_index}-{label}"

    return {
        "label": label,
        "source": source,
        "bucket": bucket,
        "layer_name": layer_name,
        "raw_name": channel_name or fluorophore_name,
        "fluorophore_hint": fluorophore_hint,
    }


def suggest_colormap(bucket: str) -> str:
    """
    Suggest a napari colormap name matching the spectral bucket, so
    channels display in roughly physiologically accurate colors.
    """
    return {
        "blue":        "blue",
        "green":       "green",
        "red":         "red",
        "far_red":     "magenta",
        "transmitted": "gray",
        "unknown":     "gray",
    }.get(bucket, "gray")


# ---------------------------------------------------------------------------
# Metadata extraction helpers for specific sources
# ---------------------------------------------------------------------------

def extract_channel_info(image, channel_index: int, pixel_frame=None, file_stem=None) -> dict:
    """
    Extract whatever channel metadata AICSImage exposes (works for OME-TIFF,
    CZI, and other Bio-Formats-compatible formats) and run it through
    identify_channel().

    Parameters
    ----------
    image : AICSImage instance
    channel_index : int

    Returns
    -------
    dict — see identify_channel() return value
    """
    fluor_name = None
    chan_name  = None
    emission   = None
    excitation = None

    try:
        # aicsimageio exposes OME metadata via image.ome_metadata when available
        ome = getattr(image, "ome_metadata", None)
        if ome is not None:
            pixels = ome.images[0].pixels
            if channel_index < len(pixels.channels):
                ch = pixels.channels[channel_index]
                fluor_name = getattr(ch, "fluor", None)
                chan_name  = getattr(ch, "name", None)
                emission   = getattr(ch, "emission_wavelength", None)
                excitation = getattr(ch, "excitation_wavelength", None)
    except Exception:
        pass

    # Fallback: try channel_names property (works even without full OME parse)
    if chan_name is None:
        try:
            names = image.channel_names
            if names and channel_index < len(names):
                chan_name = names[channel_index]
        except Exception:
            pass

    return identify_channel(
        channel_index=channel_index,
        fluorophore_name=fluor_name,
        channel_name=chan_name,
        emission_wavelength=emission,
        excitation_wavelength=excitation,
        pixel_frame=pixel_frame,
        file_stem=file_stem,
    )


def extract_channel_info_from_ims(reader, channel_index: int, file_stem=None) -> dict:
    """
    Extract channel metadata from an imaris_ims_file_reader `ims` instance
    and run it through identify_channel().

    IMS files store channel metadata in HDF5 attributes under
    DataSetInfo/Channel N — commonly 'Name', 'Color', 'LSMExcitationWavelength',
    'LSMEmissionWavelength' or similar, though exact attribute names vary
    by acquisition software (Andor Fusion, Imaris itself, etc.).

    Parameters
    ----------
    reader : ims instance (from imaris_ims_file_reader.ims)
    channel_index : int

    Returns
    -------
    dict — see identify_channel() return value
    """
    chan_name  = None
    emission   = None
    excitation = None
    mode       = None

    def _decode(v):
        try:
            if hasattr(v, 'tobytes'):
                v = v.tobytes()
            if isinstance(v, (bytes, bytearray)):
                v = v.decode('ascii', errors='ignore')
            s = str(v).strip().strip('\x00').strip()
            return s or None
        except Exception:
            return None

    def _first_float(v):
        s = _decode(v)
        if not s:
            return None
        m = re.findall(r"[\d.]+", s)
        try:
            return float(m[0]) if m else None
        except (IndexError, ValueError):
            return None

    # Primary: read directly from the HDF5 DataSetInfo/Channel N group attributes.
    # This is where Imaris/Fusion actually store per-channel Name (e.g.
    # '488_GFP_CF40um_z', '594_mCherry_CF40', 'BFPreAm') and
    # LSMExcitation/LSMEmissionWavelength. The reader.metaData dict is unreliable
    # and often omits these, which forced the positional fallback.
    hf = getattr(reader, "hf", None)
    if hf is not None:
        try:
            grp = hf["DataSetInfo"][f"Channel {channel_index}"]
            attrs = grp.attrs
            chan_name = _decode(attrs.get("Name"))
            emission = (_first_float(attrs.get("LSMEmissionWavelength"))
                        or _first_float(attrs.get("EmissionWavelength")))
            excitation = (_first_float(attrs.get("LSMExcitationWavelength"))
                          or _first_float(attrs.get("ExcitationWavelength")))
            mode = _decode(attrs.get("MicroscopeMode"))
        except Exception:
            pass

    # Fallback: the older reader.metaData dict scan, for readers that expose
    # metadata that way but not via a usable h5py handle.
    if chan_name is None and emission is None and excitation is None:
        try:
            meta = getattr(reader, "metaData", None) or {}
            for key, value in meta.items():
                key_str = str(key).lower()
                if str(channel_index) not in key_str:
                    continue
                if "name" in key_str and chan_name is None:
                    chan_name = str(value)
                elif "emission" in key_str and emission is None:
                    emission = _first_float(value)
                elif "excitation" in key_str and excitation is None:
                    excitation = _first_float(value)
        except Exception:
            pass

    return identify_channel(
        channel_index=channel_index,
        channel_name=chan_name,
        emission_wavelength=emission,
        excitation_wavelength=excitation,
        file_stem=file_stem,
        acquisition_mode=mode,
    )
