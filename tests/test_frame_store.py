"""Large per-frame outputs (label stacks) live on disk, frame by frame, with exact values (1.7.006)."""
import gc
import os

import numpy as np
import pytest

from pycat.file_io import frame_store as fs


@pytest.fixture
def on_disk(monkeypatch):
    monkeypatch.setenv('PYCAT_FRAME_STORE_MB', '0')


def _labels(shape, seed=0):
    rng = np.random.default_rng(seed)
    return ((rng.random(shape) < 0.03) * rng.integers(1, 4000, shape)).astype(np.int32)


def test_small_stacks_stay_numpy():
    a = fs.new_frame_stack((5, 32, 32), np.int32)
    assert isinstance(a, np.ndarray) and a.dtype == np.int32 and not a.any()


def test_large_stacks_round_trip_exactly(on_disk):
    ref = _labels((15, 70, 90))
    s = fs.new_frame_stack(ref.shape, np.int32)
    assert isinstance(s, fs.FrameStore) and s.shape == ref.shape and s.dtype == ref.dtype and len(s) == 15
    for t in range(15):
        s[t] = ref[t]
    assert np.array_equal(np.asarray(s), ref)
    assert np.array_equal(s[4, 10:40, 3:77], ref[4, 10:40, 3:77])
    assert np.array_equal(s.max(axis=0), ref.max(axis=0)) and s.max() == ref.max()
    cast = s.astype(np.uint16)
    assert np.array_equal(np.asarray(cast), ref.astype(np.uint16)) and cast.dtype == np.uint16
    assert np.array_equal(fs.max_projection(s), ref.max(axis=0))
    assert not np.asarray(fs.new_frame_stack((3, 8, 8), np.uint16)).any()      # zero-filled


def test_temp_directory_is_removed(on_disk):
    s = fs.new_frame_stack((3, 16, 16), np.uint16)
    d = s._dir
    assert os.path.isdir(d)
    del s
    gc.collect()
    assert not os.path.exists(d)


def test_in_vitro_labels_and_relabel_identical_on_disk(on_disk, monkeypatch):
    import pandas as pd
    from pycat.toolbox.timeseries_invitro_tools import relabel_stack_by_track, segment_stack_per_frame
    ref = _labels((12, 40, 50), seed=3)
    seg = lambda frame, t: ref[t]                                       # noqa: E731
    on = segment_stack_per_frame(ref.astype(np.float32), seg)
    assert isinstance(on, fs.FrameStore) and np.array_equal(np.asarray(on), ref)
    threaded = segment_stack_per_frame(ref.astype(np.float32), seg, n_workers=3)
    assert np.array_equal(np.asarray(threaded), ref)
    linked = pd.DataFrame({'frame': [0, 0, 5], 'object_id': [int(ref[0].max()), 1, int(ref[5].max())],
                           'track_id': [4, 9, 2]})
    monkeypatch.setenv('PYCAT_FRAME_STORE_MB', '512')
    expect = relabel_stack_by_track(ref, linked)                      # the in-memory path
    monkeypatch.setenv('PYCAT_FRAME_STORE_MB', '0')
    assert np.array_equal(np.asarray(relabel_stack_by_track(on, linked)), expect)
