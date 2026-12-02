"""Layer names are the CHANNEL (DAPI / GFP / Ch1), not the file — and the workflow role is recorded
explicitly, so batch replay no longer has to read 'Segmentation'/'Fluorescence' out of a layer name.

The two layouts that motivated it (real filenames from the test data):
  * 'In Cell 1-DAPI.tif' + 'In Cell 1-GFP.tif' loaded as 'In_Cell' and 'In_Cell [1]';
  * 'im-6-FUS-PLD-10-RG5Dt40_Ch1.tif' + '..._Ch2.tif' loaded as 'im' and 'im [1]'.
"""
import numpy as np
import pytest

try:
    from pycat.file_io.channel_display_names import (default_roles, distinguishing_tokens, full_layer_name,
                                                     suggested_name_sets, unique)
except Exception:      # pragma: no cover - only when the io stack is truly unavailable
    pytest.skip("pycat.file_io.channel_display_names unavailable", allow_module_level=True)

pytestmark = pytest.mark.base


def _first(infos, paths, **kw):
    return suggested_name_sets(infos, paths, **kw)[0]


def test_separate_channel_files_load_as_their_channels():
    title, names = _first([{'source': 'filename', 'label': 'In-Cell-DAPI'}] * 2,
                          ['/d/In Cell 1-DAPI.tif', '/d/In Cell 1-GFP.tif'])
    assert (title, names) == ("From the file names", ['DAPI', 'GFP'])
    assert _first(None, ['/d/im-6-FUS-PLD-10-RG5Dt40_Ch1.tif', '/d/im-6-FUS-PLD-10-RG5Dt40_Ch2.tif'])[1] \
        == ['Ch1', 'Ch2']


def test_an_unknown_channel_word_is_found_by_where_the_files_differ():
    assert _first(None, ['/d/Sample 2-red.tif', '/d/Sample 2-farside.tif'])[1] == ['red', 'farside']
    assert distinguishing_tokens(['Sample 2-red', 'Sample 3-red']) is None      # another image, not a channel


def test_multichannel_metadata_offers_several_name_sets():
    infos = [{'source': 'wavelength', 'label': '405', 'bucket': 'blue'},
             {'source': 'wavelength', 'label': '488', 'bucket': 'green'}]
    sets = dict(suggested_name_sets(infos, ['/d/x.czi', '/d/x.czi']))
    assert sets["From the file's metadata"] == ['405', '488']
    assert sets["By spectral band (typical reporters)"] == ['DAPI', 'GFP']
    assert sets["Numbered"] == ['Ch1', 'Ch2']
    assert sets["Workflow roles (segmentation / fluorescence)"] == ['Segmentation Image', 'Fluorescence Image']


def test_a_positional_guess_is_never_offered_as_identity():
    # identify_channel labels channel 0 'DAPI' by POSITION with no evidence; that must not become a name
    infos = [{'source': 'position', 'label': 'DAPI', 'bucket': 'blue'},
             {'source': 'position', 'label': 'Green', 'bucket': 'green'}]
    sets = suggested_name_sets(infos, ['/d/x.tif', '/d/x.tif'])
    assert sets[0] == ("Numbered", ['Ch1', 'Ch2'])
    assert all(t != "By spectral band (typical reporters)" for t, _ in sets)


def test_names_in_a_set_are_distinct():
    assert unique(['Green', 'Green', 'DAPI']) == ['Green (Ch1)', 'Green (Ch2)', 'DAPI']
    infos = [{'source': 'wavelength', 'label': 'Green', 'bucket': 'green'}] * 2
    assert _first(infos, ['/d/x.czi', '/d/x.czi'])[1] == ['Green (Ch1)', 'Green (Ch2)']


def test_masks_get_the_mask_suffix():
    assert _first(None, ['/d/In Cell 1-DAPI.tif', '/d/In Cell 1-GFP.tif'], is_mask=True)[1] \
        == ['DAPI Mask', 'GFP Mask']


def test_full_name_keeps_the_file():
    assert full_layer_name('/d/In Cell 1-DAPI.tif', 'DAPI') == 'In Cell 1-DAPI · DAPI'


def test_default_roles():
    assert default_roles(['GFP', 'DAPI'], 2) == (1, 0)                     # the nuclear stain segments
    assert default_roles(['Ch1', 'Ch2'], 2) == (0, 1)
    assert default_roles(['Ch1', 'Ch2', 'Ch3'], 3, condensate_idx=2) == (0, 2)
    assert default_roles(['Fluorescence Image', 'Segmentation Image'], 2) == (1, 0)   # legacy names decide


# ── batch replay reads the recorded role, not the name ──────────────────────────────────────────────

def _entry(n, name, stem, role=None):
    e = {'channel_num': n, 'layer_name': name, 'source_stem': stem, 'source_suffix': '.tif'}
    if role is not None or role == '':
        e['role'] = role
    return e


def test_role_beats_name():
    from pycat.batch.steps._common import _resolve_channel_for_layer, _resolve_entry_for_role
    ca = [_entry(0, 'GFP', 'x', 'fluorescence'), _entry(1, 'DAPI', 'x', 'segmentation')]
    assert _resolve_channel_for_layer(ca, 'Segmentation') == 1
    assert _resolve_channel_for_layer(ca, 'Fluorescence') == 0
    assert _resolve_entry_for_role(ca, 'Segmentation') is ca[1]


def test_legacy_recordings_still_resolve_by_name():
    from pycat.batch.steps._common import _resolve_channel_for_layer, _resolve_entry_for_role
    ca = [_entry(0, 'Fluorescence Image', 'x'), _entry(1, 'Segmentation Image', 'x')]
    assert _resolve_channel_for_layer(ca, 'Segmentation') == 1
    plain = [_entry(0, 'In_Cell', 'x'), _entry(1, 'In_Cell [1]', 'x')]
    assert _resolve_entry_for_role(plain, 'Segmentation') is plain[0]
    assert _resolve_entry_for_role(plain, 'Fluorescence') is plain[0]      # unchanged legacy behaviour


def test_multi_file_recording_replays_each_channel_from_its_own_file(tmp_path):
    # A multi-file open records channel_num 0 for EVERY file; replay used to match by number, so the
    # fluorescence role silently resolved to the segmentation file.
    pytest.importorskip('bioio')
    import tifffile
    from pycat.batch.steps.io_steps import replay_open_image
    rec = tmp_path / 'rec'
    new = tmp_path / 'new'
    rec.mkdir()
    new.mkdir()
    tifffile.imwrite(str(new / 'Sample 7-DAPI.tif'), np.full((16, 16), 1000, np.uint16))
    tifffile.imwrite(str(new / 'Sample 7-GFP.tif'), np.full((16, 16), 3000, np.uint16))
    ca = [_entry(0, 'DAPI', 'Sample 1-DAPI', 'segmentation'), _entry(0, 'GFP', 'Sample 1-GFP', 'fluorescence')]
    st = {'_batch_pixel_size': (0.1, 'test')}   # synthetic files: no pixel size of their own
    replay_open_image(st, new / 'Sample 7-DAPI.tif',
                      {'file_path': str(rec / 'Sample 1-DAPI.tif'), 'channel_assignment': ca}, tmp_path)
    seg, fluor = float(np.mean(st['image'])), float(np.mean(st['fluorescence_image']))
    assert fluor == pytest.approx(3 * seg)                                  # GFP really came from the GFP file
    assert st['_primary_channel_name'] == 'DAPI'
    assert set(st['channels_by_name']) == {'DAPI', 'GFP'}


# ── stacks, save names, roles as TAGS ───────────────────────────────────────────────────────────────

def test_stack_label_never_uses_the_position_guess():
    from pycat.file_io.channel_display_names import stack_channel_label
    assert stack_channel_label({'source': 'wavelength', 'label': '488'}, 0) == 'C0-488'
    assert stack_channel_label({'source': 'position', 'label': 'DAPI'}, 0) == 'C0'
    assert stack_channel_label({'source': 'position', 'label': 'DAPI'}, 0, '/d/movie_mNeonGreen.tif', 1) \
        == 'C0-mNeonGreen'


def test_export_names_start_from_the_source_file():
    from types import SimpleNamespace as N
    from pycat.file_io.channel_display_names import output_stem
    assert output_stem(N(name='DAPI', metadata={'source_filename': 'In Cell 1-DAPI.tif'})) == 'In_Cell_1-DAPI'
    assert output_stem(N(name='C0-488 Stack', metadata={'source_filename': 'trial-4.ome.tif'})) \
        == 'trial-4_C0-488_Stack'
    assert output_stem(N(name='Ch1', metadata={})) == 'Ch1'


def test_single_channel_role():
    from pycat.file_io.channel_display_names import single_channel_role
    assert single_channel_role('DAPI') == 'segmentation'
    assert single_channel_role('Hoechst 33342') == 'segmentation'
    assert single_channel_role('mNeonGreen') == 'fluorescence'
    assert single_channel_role('BF') is None


def test_role_is_a_tag_and_travels_to_derived_layers():
    pytest.importorskip('napari')
    import numpy as np
    from napari.layers import Image
    from pycat.file_io.channel_display_names import stamp_full_name
    from pycat.utils.layer_tags import get_tag, mark_derived, tag_layer
    gfp = Image(np.zeros((4, 4)), name='GFP')
    stamp_full_name(gfp, '/d/In Cell 1-GFP.tif', 'GFP', 'fluorescence')
    tag_layer(gfp, 'target', 'condensate', source='user_set')
    up = Image(np.zeros((8, 8)), name='Upscaled GFP')
    mark_derived(up, gfp, via='upscale')
    assert get_tag(up, 'channel_role') == 'fluorescence'
    assert get_tag(up, 'target') == 'condensate'


def test_negative_query_term():
    pytest.importorskip('napari')
    import numpy as np
    from napari.layers import Image
    from pycat.utils.layer_tags import tag_layer
    from pycat.utils.tag_resolver import matches
    raw = Image(np.zeros((4, 4)))
    pre = Image(np.zeros((4, 4)))
    for lyr in (raw, pre):
        tag_layer(lyr, 'channel_role', 'fluorescence')
    tag_layer(pre, 'intensity_semantics', 'destroyed')
    q = {'channel_role': 'fluorescence', '!intensity_semantics': 'destroyed'}
    assert matches(raw, q) and not matches(pre, q)
