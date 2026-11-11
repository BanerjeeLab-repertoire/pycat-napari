"""Opening an HDF5 file: PyCAT looks inside and sends each kind of content where it is used (file_io.ctrap_h5).

BioIO has no HDF5 reader, so a dropped C-Trap .h5 stopped at "no reader installed for .h5 files" (2026-11-10).
"""
import numpy as np
import pytest

h5py = pytest.importorskip('h5py')

pytestmark = pytest.mark.base


def _bluelake(path):
    with h5py.File(path, 'w') as h:
        h.attrs['Bluelake version'] = '2.6.0'
        rec = np.zeros(50, dtype=[('Timestamp', '<i8'), ('Value', '<f8')])
        rec['Timestamp'] = np.arange(50) * 10 ** 7
        rec['Value'] = np.linspace(0, 10, 50)
        for name in ('Force LF/Force 1x', 'Force LF/Force 2x', 'Distance/Distance 1', 'Bead position/Bead 1 X'):
            h[name] = rec
        h['Photon count/Red'] = np.arange(1000, dtype=np.uint32)
        h.create_group('Scan')
        h.create_group('Kymograph')


def test_a_bluelake_file_is_recognised_for_what_it_holds(tmp_path):
    from pycat.file_io.ctrap_h5 import inspect_h5
    p = tmp_path / 'ctrap.h5'
    _bluelake(p)
    info = inspect_h5(p)
    assert info['bluelake'] and info['fd']
    assert 'Distance/Distance 1' in info['distance_channels']
    assert info['images'] == [] and info['scans'] == []
    assert set(info['streams']) >= {'Bead position', 'Photon count'}


def test_a_plain_hdf5_image_dataset_is_an_image(tmp_path):
    from pycat.file_io.ctrap_h5 import inspect_h5
    p = tmp_path / 'plain.h5'
    with h5py.File(p, 'w') as h:
        h['data/movie'] = np.zeros((3, 32, 40), np.uint16)
        h['data/trace'] = np.arange(10.0)
        h['data/tiny'] = np.zeros((2, 2))
    info = inspect_h5(p)
    assert info['images'] == [('data/movie', (3, 32, 40), 'uint16')]
    assert not info['bluelake'] and not info['fd']


def test_open_h5_routes_images_to_layers_and_fd_to_the_panel(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pycat.file_io import ctrap_h5
    monkeypatch.setattr('pycat.utils.notify.show_info', lambda *a, **k: None)
    monkeypatch.setattr('pycat.utils.notify.show_warning', lambda *a, **k: None)

    class Viewer:
        def __init__(self):
            self.added = []
            self.layers = SimpleNamespace(clear=lambda: self.added.clear())

        def add_image(self, data, name=None, **k):
            self.added.append((name, np.asarray(data).shape))
            return SimpleNamespace(metadata={})
    loaded = []
    ui = SimpleNamespace(load_path=loaded.append)
    ami = SimpleNamespace(current_analysis_ui=ui, _switch_to_fd_curve_analysis=lambda: None)
    fio = SimpleNamespace(viewer=Viewer(), central_manager=SimpleNamespace(analysis_methods_ui=ami))

    p = tmp_path / 'ctrap.h5'
    _bluelake(p)
    ctrap_h5.open_h5(fio, str(p))
    assert loaded == [str(p)] and fio.viewer.added == []

    q = tmp_path / 'plain.h5'
    with h5py.File(q, 'w') as h:
        h['movie'] = np.ones((4, 16, 16), np.float32)
    loaded.clear()
    ctrap_h5.open_h5(fio, str(q))
    assert fio.viewer.added == [('plain.h5: movie', (4, 16, 16))] and loaded == []
