"""Batch opens a movie with the viewer's own lazy readers (file_io.movie_source, 1.7.006): the raw-count view
must hand out exactly the file's pixels, frame by frame, without reading the movie."""
import numpy as np
import pytest
import tifffile

from pycat.file_io.movie_source import RawCountFrames, _EXACT_BACK, _to_raw, open_movie
from pycat.file_io.stack_access import to_unit_float32


@pytest.mark.parametrize('dtype', [np.uint8, np.uint16])
def test_raw_counts_come_back_exactly_for_every_value(dtype):
    info = np.iinfo(dtype)
    values = np.arange(info.min, info.max + 1).astype(dtype)
    assert np.array_equal(_to_raw(to_unit_float32(values, dtype), dtype), values)


def test_signed_sources_are_not_inverted():
    # skimage maps a signed min and min + 1 both to -1: no exact way back, so those read the plane raw
    assert np.dtype(np.int16) not in _EXACT_BACK and np.dtype(np.int8) not in _EXACT_BACK


@pytest.fixture
def movie(tmp_path):
    rng = np.random.default_rng(4)
    arr = rng.integers(0, 65535, (9, 40, 56), dtype=np.uint16)
    path = tmp_path / 'movie.tif'
    tifffile.imwrite(path, arr, imagej=True, metadata={'axes': 'TYX'})
    return path, arr


def test_frames_are_the_file_pixels(movie):
    path, arr = movie
    raw = RawCountFrames(open_movie(path))
    assert raw.shape == arr.shape and raw.dtype == arr.dtype and len(raw) == 9 and raw.ndim == 3
    for t in (0, 4, 8, -1):
        assert np.array_equal(raw[t], arr[t])
    assert np.array_equal(raw[3, 5:20, 7:30], arr[3, 5:20, 7:30])
    assert np.array_equal(raw.as_full_array(), arr)
    assert np.array_equal(np.asarray(raw), arr)          # batch-only: an array request is the whole movie
    with pytest.raises(IndexError):
        raw[9]


def test_frame_range_and_rectangle_stay_lazy(movie):
    path, arr = movie
    raw = RawCountFrames(open_movie(path))
    reads = []
    original = raw._full_frame
    raw._full_frame = lambda t: reads.append(t) or original(t)
    view = raw[2:7][:, 4:30, 10:50]                      # what set_frame_range does
    assert isinstance(view, RawCountFrames) and view.shape == (5, 26, 40) and reads == []
    assert np.array_equal(view[1], arr[3, 4:30, 10:50])
    assert np.array_equal(view[1:3, 2:5, 1:4].as_full_array(), arr[3:5, 6:9, 11:14])
    assert np.array_equal(view[::2].as_full_array(), arr[2:7:2, 4:30, 10:50])
    assert np.array_equal(raw[[1, 5]][0], arr[1])        # an index list is a lazy view too


def test_not_a_movie(tmp_path):
    path = tmp_path / 'plane.tif'
    tifffile.imwrite(path, np.zeros((20, 20), np.uint16))
    assert open_movie(path) is None


def test_batch_open_stack_is_lazy_and_raw(movie):
    from pycat.batch.steps._common import _load_stack
    path, arr = movie
    stack = _load_stack(path, 0)
    assert isinstance(stack, RawCountFrames)
    assert np.array_equal(stack.as_full_array(), arr)
