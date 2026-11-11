"""Per-frame label stacks go to disk when large (file_io.frame_store): values must round-trip exactly."""
import numpy as np
import pytest

pytestmark = pytest.mark.core


def test_small_stacks_stay_numpy(monkeypatch):
    from pycat.file_io.frame_store import new_frame_stack
    monkeypatch.setenv('PYCAT_FRAME_STORE_MB', '512')
    assert isinstance(new_frame_stack((3, 4, 4), np.uint16), np.ndarray)


def test_frame_store_round_trips_exactly(monkeypatch):
    pytest.importorskip('zarr')                                     # the on-disk store
    from pycat.file_io.frame_store import (
        FrameStore,
        is_frame_store,
        max_projection,
        new_frame_stack,
    )
    monkeypatch.setenv('PYCAT_FRAME_STORE_MB', '0')                 # always on disk
    rng = np.random.default_rng(1)
    ref = rng.integers(0, 60000, size=(5, 12, 9), dtype=np.uint16)
    s = new_frame_stack(ref.shape, np.uint16)
    assert is_frame_store(s) and isinstance(s, FrameStore)
    for t in range(len(ref)):
        s[t] = ref[t]
    assert s.shape == ref.shape and s.dtype == ref.dtype and len(s) == 5
    assert np.array_equal(s.as_full_array(), ref)
    assert np.array_equal(s[2], ref[2])
    assert np.array_equal(max_projection(s), ref.max(axis=0))
    assert s.max() == ref.max()
    assert np.array_equal(s.astype(np.int32).as_full_array(), ref.astype(np.int32))
    s.close()
