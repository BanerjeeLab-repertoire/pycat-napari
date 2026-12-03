"""Batch pixel size: the file's own only when it is clearly correct, else the one set when the workflow was
recorded, else the one given at the batch-start gate -- else the file is refused. Never 1.0, never a saved
setting applied without asking."""
import numpy as np
import pytest
import tifffile

pytestmark = pytest.mark.base
pytest.importorskip('bioio')                     # _load_image reads through bioio (not in the CI lanes)

try:
    from pycat.batch.steps.io_steps import replay_open_image, replay_set_pixel_size
    from pycat.batch import pixel_size_gate as gate
    from pycat.utils.errors import MetadataUnavailableError
    import pycat.utils.pixel_size as ps
except Exception:      # pragma: no cover - only when the io stack is truly unavailable
    pytest.skip("pycat batch io unavailable", allow_module_level=True)


def _write(path, resolution=None, unit=None):
    kw = {}
    if resolution is not None:
        kw = dict(resolution=resolution, resolutionunit=unit)
    tifffile.imwrite(path, np.arange(64 * 64, dtype=np.uint16).reshape(64, 64), **kw)
    return path


def _open(path, config=None):
    state = {'_auto_ball_radius': False, '_batch_pixel_size': gate.run_pixel_size(config or {})}
    replay_open_image(state, path, {}, path.parent)
    return state, state['data_instance'].data_repository


def _recorded(um):
    return {'steps': [{'step': 'open_image', 'params': {}}, {'step': 'set_pixel_size', 'params': {'um_per_px': um}}]}


def test_a_clear_file_scale_is_used_and_beats_a_recorded_one(tmp_path):
    path = _write(tmp_path / 'ok.tif', resolution=(1e4 / 0.1, 1e4 / 0.1), unit='CENTIMETER')   # 0.1 um/px
    state, dr = _open(path, _recorded(0.069))
    assert dr['microns_per_pixel'] == pytest.approx(0.1) and dr['pixel_size_from_metadata']
    replay_set_pixel_size(state, path, {'um_per_px': 0.069}, tmp_path)
    assert dr['microns_per_pixel'] == pytest.approx(0.1)
    assert gate.files_without_pixel_size([path], {}) == []


def test_no_scale_takes_the_recorded_one_at_open(tmp_path):
    path = _write(tmp_path / 'none.tif')                       # tifffile's unitless 1/1 placeholder
    _, dr = _open(path, _recorded(0.069))
    assert dr['microns_per_pixel'] == pytest.approx(0.069) and dr['pixel_size_confirmed']
    assert dr['microns_per_pixel_sq'] == pytest.approx(0.069 ** 2)
    assert 'recorded' in dr['pixel_size_source']


def test_no_scale_takes_the_value_given_at_the_gate(tmp_path):
    path = _write(tmp_path / 'none.tif')
    _, dr = _open(path, {gate.RUN_PIXEL_SIZE_KEY: 0.25})
    assert dr['microns_per_pixel'] == pytest.approx(0.25) and dr['pixel_size_confirmed']
    assert 'batch was started' in dr['pixel_size_source']


def test_a_recorded_value_outranks_the_gate_value():
    cfg = dict(_recorded(0.069), **{gate.RUN_PIXEL_SIZE_KEY: 0.25})
    assert gate.run_pixel_size(cfg)[0] == pytest.approx(0.069)


@pytest.mark.parametrize('resolution, unit, kw', [
    ((4294967295, 4294967295), None, dict(imagej=True, metadata={'unit': 'um'})),   # ImageJ Substack overflow
    ((10.24, 10.24), 'INCH', {}),             # px per micron written under an inch unit: reads as 2480 um/px
])
def test_a_corrupt_scale_is_not_used_and_the_file_is_refused(tmp_path, resolution, unit, kw):
    path = tmp_path / 'corrupt.tif'
    extra = dict(resolutionunit=unit) if unit else {}
    tifffile.imwrite(path, np.zeros((32, 32), np.uint8), resolution=resolution, **extra, **kw)
    assert gate.probe_file_pixel_size(path)[0] is None
    assert [p for p, _ in gate.files_without_pixel_size([path], {})] == [path]
    with pytest.raises(MetadataUnavailableError):
        _open(path)


def test_nothing_known_is_refused_not_one_micron_and_not_the_saved_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, 'remembered_user_pixel_size', lambda: 0.5)   # a saved value is NOT used unasked
    path = _write(tmp_path / 'none.tif')
    with pytest.raises(MetadataUnavailableError, match='no pixel size was set'):
        _open(path)


def test_runs_without_the_gui_must_name_a_pixel_size(tmp_path):
    good = _write(tmp_path / 'ok.tif', resolution=(1e4 / 0.1, 1e4 / 0.1), unit='CENTIMETER')
    bad = _write(tmp_path / 'none.tif')
    with pytest.raises(MetadataUnavailableError, match='none.tif'):
        gate.require_pixel_sizes([good, bad], {})
    gate.require_pixel_sizes([good, bad], {gate.RUN_PIXEL_SIZE_KEY: 0.1})
    gate.require_pixel_sizes([good, bad], _recorded(0.1))


def test_a_bluelake_calibration_is_read_by_batch_and_the_gui_helper(tmp_path):
    import json
    from pycat.file_io.naming import _bluelake_pixel_size_um
    path = tmp_path / 'bf.tiff'                      # a C-Trap camera TIFF: JSON description, no resolution tags
    tifffile.imwrite(path, np.zeros((2, 32, 32), np.uint8),
                     description=json.dumps({'Pixel calibration (nm/pix)': 85.696, 'Framerate (Hz)': 20.0}))
    assert _bluelake_pixel_size_um(path) == pytest.approx(0.085696)
    um, why = gate.probe_file_pixel_size(path)
    assert um == pytest.approx(0.085696) and 'Bluelake' in why
    _, dr = _open(path)                              # no gate answer needed: the file states its scale
    assert dr['microns_per_pixel'] == pytest.approx(0.085696) and dr['pixel_size_from_metadata']
