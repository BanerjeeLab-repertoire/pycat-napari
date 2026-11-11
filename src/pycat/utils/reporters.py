"""What a channel's reporter is called, wherever someone wrote it: a filename, a channel name in metadata, a
layer name. One registry, used by the reader's identity tiers (``channel_naming``) and by layer naming
(``file_io.channel_display_names``), so a reporter PyCAT recognises in one place it recognises everywhere.

Coverage is by FAMILY, not by a list of the reporters someone happened to use:
  * fluorescent proteins — the named ones (mNeonGreen, mTurquoise2, mScarlet-I, mKate2, ...) and ANY name built
    the conventional way, '<prefix>FP<n>' (EGFP, mTagBFP2, iRFP670, sfGFP, msfYFP ...);
  * dyes — every numbered family (Alexa / AF, Atto, DyLight, CF, Janelia Fluor / JF, Abberior STAR, SPY, iFluor,
    Cy) at any number, plus the named stains (DAPI, Hoechst, DRAQ, FITC, TRITC, TMR, rhodamine, Texas Red,
    SiR, SYTO / SYTOX, MitoTracker, BODIPY, calcein, Fluo-4, propidium iodide ...);
  * sensors and tags — GCaMP / RCaMP / jRGECO ..., HaloTag / SNAP / CLIP (no colour of their own);
  * channel tags — Ch1, C2, Channel 3, w1 (MetaMorph), laser / emission lines ('488', 'Ex561', 'Em525', '640nm');
  * transmitted light — BF, brightfield, DIC, phase, trans.

The spectral band (blue / green / red / far_red / transmitted) is returned when the reporter implies one, else
None — a channel tag or a HaloTag says WHICH channel, not what colour.

Matching is case-insensitive and bounded by non-alphanumerics, so 'GFP' is never found inside a longer word
and 'Alexa Fluor 488', 'AF488' and 'alexa-488' are all one reporter. Qt-free and dependency-free.
"""
import re

_B = r'(?<![A-Za-z0-9])'          # left boundary
_E = r'(?![A-Za-z0-9])'           # right boundary
_SEP = r'[\s_\-]?'

# (pattern, canonical label, band). Order matters only between overlapping patterns: specific first.
_NAMED = [
    # ── blue / cyan ──
    (r'dapi', 'DAPI', 'blue'),
    (r'hoechst(?:' + _SEP + r'\d{5})?', 'Hoechst', 'blue'),
    (r'(?:m?tag|e|m)?bfp\d?|azurite|sirius|mkalama\d?', 'BFP', 'blue'),
    (r'(?:e|am|mt|sc)?cfp\d?|m?cerulean\d?|m?turquoise\d?|amcyan|mtfp\d?|mi?dori(?:ishi)?' + _SEP + r'cyan',
     'CFP', 'blue'),
    (r'(?:aqua|cascade)' + _SEP + r'blue|pacific' + _SEP + r'blue|marina' + _SEP + r'blue', 'BlueDye', 'blue'),
    # ── green / yellow ──
    (r'(?:m?s?f|m?e|em|ac|av|super|t|d|m)?gfp\d?', 'GFP', 'green'),
    (r'm?neon' + _SEP + r'green|m?clover\d?|m?emerald|azami' + _SEP + r'green|m?wasabi|m?green' + _SEP
     + r'lantern|m?staygold|stay' + _SEP + r'gold', 'GreenFP', 'green'),
    (r'(?:e|s|m|ms?f)?yfp\d?|m?venus|m?citrine|ypet|topaz|ametrine', 'YFP', 'green'),
    (r'g' + _SEP + r'camp\w*|gcamp\w*|ir?gluc?snfr\w*|i?glusnfr\w*|grab\w*', 'GCaMP', 'green'),
    (r'fitc|fluorescein|calcein(?:' + _SEP + r'am)?|oregon' + _SEP + r'green|fluo' + _SEP + r'[348]\w*'
     r'|sytox' + _SEP + r'green|syto' + _SEP + r'\d*|bodipy(?:' + _SEP + r'fl)?|acridine' + _SEP + r'orange',
     'GreenDye', 'green'),
    # ── orange / red ──
    (r'm?cherry\d?|m?scarlet(?:' + _SEP + r'(?:i3?|h|3))?\d?|t?d?tomato|m?ruby\d?|m?apple|m?strawberry'
     r'|m?orange\d?|mko\d?|kusabira\w*|ds' + _SEP + r'red\w*|tag' + _SEP + r'rfp\w*|(?:m|e|t)?rfp\d?'
     r'|pa' + _SEP + r'mcherry\d?', 'RFP', 'red'),
    (r'r' + _SEP + r'camp\w*|rcamp\w*|j?r' + _SEP + r'geco\w*|jrgeco\w*', 'RCaMP', 'red'),
    (r'tritc|tamra|tmre?|tmrm|rhodamine\w*|texas' + _SEP + r'red|tx' + _SEP + r'red|propidium' + _SEP
     + r'iodide|sytox' + _SEP + r'orange|mito' + _SEP + r'tracker' + _SEP + r'(?:red|orange)\w*'
     r'|lyso' + _SEP + r'tracker' + _SEP + r'red\w*', 'RedDye', 'red'),
    # ── far red / near infrared ──
    (r'm?kate\d?|m?plum|m?raspberry|m?neptune\d?|m?cardinal\d?|m?maroon\d?|e2' + _SEP + r'crimson',
     'FarRedFP', 'far_red'),
    (r'(?:emi|mi|smu|i)rfp\d*', 'iRFP', 'far_red'),
    (r'draq' + _SEP + r'[57]|sir' + _SEP + r'(?:dna|hoechst|actin|tubulin|lysosome|lyso|mito|fast\w*|\d{3})|apc|allophycocyanin'
     r'|deep' + _SEP + r'red\w*|mito' + _SEP + r'tracker' + _SEP + r'deep' + _SEP + r'red\w*', 'FarRedDye',
     'far_red'),
    # ── self-labelling tags (colour comes from the ligand) ──
    (r'halo(?:' + _SEP + r'tag)?|snap(?:' + _SEP + r'tag)?|clip(?:' + _SEP + r'tag)?', 'Tag', None),
    # ── transmitted light ──
    (r'bf|bright' + _SEP + r'field|dic|phase(?:' + _SEP + r'contrast)?|trans(?:mitted)?|tl', 'BF', 'transmitted'),
]

#: Numbered dye families: the number is (close to) the excitation peak, which sets the band.
_DYE_FAMILY = (r'(?:alexa(?:' + _SEP + r'fluor)?|af|atto|dylight|dy|cf|jf|janelia' + _SEP + r'fluor'
               r'|abberior' + _SEP + r'star(?:' + _SEP + r'(?:red|orange|green))?|star|spy|ifluor|cy)')
_DYE = _DYE_FAMILY + _SEP + r'(\d{1,3}(?:\.5)?)x?'

#: Any fluorescent protein named the conventional way: '<prefix>FP<n>'.
_GENERIC_FP = r'([a-z]{1,6})fp\d{0,3}'

#: A numbered channel tag or a light line.
_TAG = (r'ch(?:annel)?' + _SEP + r'\d{1,2}|c\d{1,2}|w\d{1,2}'
        r'|(?:ex|em|exc|emi)' + _SEP + r'\d{3}(?:nm)?|\d{3}' + _SEP + r'nm')
_LASER_LINES = {'405', '445', '458', '473', '488', '491', '505', '514', '532', '543', '552', '555', '561', '568',
                '594', '633', '635', '638', '640', '642', '647', '660', '685', '730', '750', '785'}


def _band_from_nm(nm):
    if nm < 450:
        return 'blue'
    if nm < 530:
        return 'green'
    if nm < 610:
        return 'red'
    return 'far_red'


def _cy_band(n):
    return {'2': 'green', '3': 'red', '3.5': 'red', '5': 'far_red', '5.5': 'far_red', '7': 'far_red'}.get(n)


def _generic_fp_band(prefix):
    p = prefix.lower()
    if p.endswith('ir') or p.endswith('mir'):
        return 'far_red'
    last = p[-1:] if p else ''
    return {'b': 'blue', 'c': 'blue', 'g': 'green', 'y': 'green', 'r': 'red', 'o': 'red'}.get(last)


def _iter_matches(text):
    """Every reporter mention in ``text``: (start, end, matched text, canonical label, band)."""
    s = str(text or '')
    for pat, label, band in _NAMED:
        for m in re.finditer(_B + '(?:' + pat + ')' + _E, s, flags=re.IGNORECASE):
            yield m.start(), m.end(), m.group(0), label, band
    for m in re.finditer(_B + _DYE + _E, s, flags=re.IGNORECASE):
        fam = re.match(r'[A-Za-z]+', m.group(0)).group(0).lower()
        num = m.group(1)
        if fam == 'cy':
            band = _cy_band(num)
            if band is None:
                continue
        else:
            try:
                n = float(num)
            except ValueError:
                continue
            if not 300 <= n <= 900:
                continue
            band = _band_from_nm(n)
        yield m.start(), m.end(), m.group(0), m.group(0).replace(' ', '').replace('_', ''), band
    for m in re.finditer(_B + _GENERIC_FP + _E, s, flags=re.IGNORECASE):
        yield m.start(), m.end(), m.group(0), m.group(0), _generic_fp_band(m.group(1))
    for m in re.finditer(_B + '(?:' + _TAG + ')' + _E, s, flags=re.IGNORECASE):
        g = m.group(0)
        nm = re.search(r'\d{3}', g) if re.search(r'(?i)ex|em|nm', g) else None
        yield m.start(), m.end(), g, g, (_band_from_nm(int(nm.group(0))) if nm else None)
    for m in re.finditer(_B + r'\d{3}' + _E, s):
        if m.group(0) in _LASER_LINES:
            yield m.start(), m.end(), m.group(0), m.group(0), _band_from_nm(int(m.group(0)))


def find_reporter(text):
    """The reporter / channel mention in ``text`` — the LAST one, since channel tags are suffixes
    ('In Cell 1-DAPI', 'im-6-..._Ch1'); among mentions ending at the same place the longest wins.
    Returns ``(as_written, canonical_label, band)`` or None."""
    best = None
    for start, end, written, label, band in _iter_matches(text):
        key = (end, end - start)
        if best is None or key > best[0]:
            best = (key, (written, label, band))
    return best[1] if best else None


def is_reporter(token):
    """True when the whole of ``token`` names a reporter or a channel."""
    hit = find_reporter(token)
    return bool(hit) and hit[0].lower() == str(token).strip().lower()


def reporter_band(text):
    """(the reporter as written, band) for a free-text channel / fluorophore name, when the reporter implies a band;
    else None. For the reader's identity tiers, which need a colour."""
    hit = find_reporter(text)
    if hit and hit[2]:
        return hit[0], hit[2]
    return None
