"""Batch pixel size: the file's own only when it is clearly correct, else the user's (recorded in the config
when set in the GUI, else the last value they entered), else none -- never a silent pixels-as-microns."""
import numpy as np
import pytest
import tifffile

pytestmark = pytest.mark.base
pytest.importorskip('bioio')                     # _load_image reads through bioio (not in the CI lanes)

try:
    from pycat.batch.steps.io_steps import replay_open_image, replay_set_pixel_size
    import pycat.utils.pixel_size as ps
except Exception:      # pragma: no cover - only when the io stack is truly unavailable
    pytest.skip("pycat batch io unavailable", allow_module_level=True)


def _write(path, resolution=None, unit=None):
    kw = {}
    if resolution is not None:
        kw = dict(resolution=resolution, resolutionunit=unit)
    tifffile.imwrite(path, np.arange(64 * 64, dtype=np.uint16).reshape(64, 64), **kw)
    return path


def _open(path, remembered=None, monkeypatch=None):
    monkeypatch.setattr(ps, 'remembered_user_pixel_size', lambda: remembered)
    state = {'_auto_ball_radius': False}
    replay_open_image(state, path, {}, path.parent)
    return state, state['data_instance'].data_repository


def test_a_clear_file_scale_is_used_and_beats_a_recorded_one(tmp_path, monkeypatch):
    path = _write(tmp_path / 'ok.tif', resolution=(1e4 / 0.1, 1e4 / 0.1), unit='CENTIMETER')   # 0.1 um/px
    state, dr = _open(path, remembered=0.5, monkeypatch=monkeypatch)
    assert dr['microns_per_pixel'] == pytest.approx(0.1) and dr['pixel_size_from_metadata']
    replay_set_pixel_size(state, path, {'um_per_px': 0.069}, tmp_path)
    assert dr['microns_per_pixel'] == pytest.approx(0.1)


def test_no_scale_takes_the_saved_user_value_then_the_recorded_one(tmp_path, monkeypatch):
    path = _write(tmp_path / 'none.tif')                       # tifffile's unitless 1/1 placeholder
    state, dr = _open(path, remembered=0.25, monkeypatch=monkeypatch)
    assert dr['microns_per_pixel'] == pytest.approx(0.25) and dr['pixel_size_confirmed']
    replay_set_pixel_size(state, path, {'um_per_px': 0.069}, tmp_path)
    assert dr['microns_per_pixel'] == pytest.approx(0.069) and dr['microns_per_pixel_sq'] == pytest.approx(0.069 ** 2)


def test_a_corrupt_scale_is_not_used(tmp_path, monkeypatch):
    # ImageJ Substack overflow: 4294967295 px per micron
    path = tmp_path / 'corrupt.tif'
    tifffile.imwrite(path, np.zeros((32, 32), np.uint8), imagej=True, resolution=(4294967295, 4294967295),
                     metadata={'unit': 'um'})
    _, dr = _open(path, remembered=None, monkeypatch=monkeypatch)
    assert not dr['pixel_size_from_metadata'] and not dr['pixel_size_confirmed']
    assert np.isnan(ps.pixel_size_um(dr))                      # unknown -> NaN, not a fabricated number


def test_nothing_known_is_unscaled_not_one_micron(tmp_path, monkeypatch):
    path = _write(tmp_path / 'none.tif')
    _, dr = _open(path, remembered=None, monkeypatch=monkeypatch)
    assert dr['microns_per_pixel_sq'] == 1.0 and not dr['pixel_size_confirmed']
    assert np.isnan(ps.pixel_size_um(dr))
