"""Batch loads what the GUI loaded (validation/load_parity.py found each of these on real files).

* A multi-channel movie: steps record the LAYER they used ('C1 Stack'); replay_open_stack registers every
  recorded channel under its layer name, so such a step reads channel 1, not channel 0.
* A FRAP/fusion step that recorded channel 1 of a movie opened on channel 0 gets channel 1.
* An RGB file: the GUI shows its samples as channels; batch's recorded channel k is sample k.
"""
import numpy as np
import pytest
import tifffile

try:
    from pycat.file_io.stack_access import materialize_stack
except Exception:      # pragma: no cover - only when the io stack is truly unavailable
    pytest.skip("pycat.file_io.stack_access unavailable", allow_module_level=True)

pytestmark = pytest.mark.base
pytest.importorskip('bioio')       # batch reads files (planes and movies) through bioio, which the CI lanes do not install


@pytest.fixture
def two_channel_movie(tmp_path):
    rng = np.random.default_rng(0)
    data = rng.integers(0, 4000, size=(4, 2, 16, 16), dtype=np.uint16)       # T, C, Y, X
    path = tmp_path / 'movie.tif'
    tifffile.imwrite(path, data, imagej=True, metadata={'axes': 'TCYX'})
    return path, data


def test_open_stack_registers_every_channel_by_layer_name(two_channel_movie):
    from pycat.batch.steps._common import _resolve_image_layer
    from pycat.batch.steps.io_steps import replay_open_stack
    path, data = two_channel_movie
    state = {'_auto_ball_radius': False, '_batch_pixel_size': (0.1, 'test')}
    replay_open_stack(state, path, {'channels': [0, 1], 'channel_names': ['C0 Stack', 'C1 Stack'],
                                    'n_timepoints': 4, 'n_z': 1}, path.parent)
    assert np.array_equal(materialize_stack(state['image'], dtype=None), data[:, 0])
    assert np.array_equal(materialize_stack(state['channels_by_name']['C1 Stack'], dtype=None), data[:, 1])
    assert np.array_equal(materialize_stack(_resolve_image_layer(state, 'C1 Stack', fallback=None), dtype=None), data[:, 1])


def test_session_time_stack_honours_a_recorded_channel(two_channel_movie):
    from pycat.batch.steps._common import _session_time_stack
    from pycat.batch.steps.io_steps import replay_open_stack
    path, data = two_channel_movie
    state = {'_auto_ball_radius': False, '_batch_pixel_size': (0.1, 'test')}
    replay_open_stack(state, path, {'channels': [0, 1], 'n_timepoints': 4, 'n_z': 1}, path.parent)
    assert np.array_equal(materialize_stack(_session_time_stack(state, path, 0), dtype=None), data[:, 0])
    assert np.array_equal(materialize_stack(_session_time_stack(state, path, 1), dtype=None), data[:, 1])


def test_rgb_channel_k_is_sample_k(tmp_path):
    from pycat.batch.steps._common import _load_image
    rgb = np.zeros((8, 8, 3), np.uint8)
    rgb[..., 0], rgb[..., 1], rgb[..., 2] = 10, 120, 250
    path = tmp_path / 'rgb.tif'
    tifffile.imwrite(path, rgb, photometric='rgb')
    for k, v in enumerate((10, 120, 250)):
        plane, _ = _load_image(path, channel=k)
        assert plane.shape == (8, 8)
        assert np.allclose(plane, v / 255.0)
