"""Per-frame outputs of a movie analysis, kept on disk when they would not fit comfortably in RAM (1.7.006).

A time-series analysis produces one label image per frame (condensates, droplets, tracks). Held as one
(T, H, W) array, that output grows with the movie -- 10 000 frames of 512 x 512 int32 labels are 10 GB --
even when the movie itself is read lazily. `new_frame_stack` returns an ordinary zeroed numpy array when the
stack is small, and otherwise a `FrameStore`: the same shape and dtype, written and read one frame at a time,
held in a temporary zarr store (one compressed chunk per frame -- label images are mostly background) that is
deleted with the object. Values round-trip exactly.

`FrameStore` supports what the analyses do with a label stack: ``s[t] = frame``, ``s[t]``, ``s[t, rows, cols]``,
``shape``/``dtype``/``ndim``/``len``, ``max()`` and ``astype()`` (frame by frame), and ``as_full_array()`` (an
explicit full read). ``np.asarray(s)`` refuses, like every lazy wrapper (`lazy_guard`): napari reads it by frame.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import weakref

import numpy as np

#: Stacks larger than this many bytes go to disk. ``PYCAT_FRAME_STORE_MB`` overrides it (0 = always on disk).
DEFAULT_LIMIT_MB = 512


def _limit_bytes():
    try:
        return float(os.environ.get('PYCAT_FRAME_STORE_MB', DEFAULT_LIMIT_MB)) * 2 ** 20
    except ValueError:
        return DEFAULT_LIMIT_MB * 2 ** 20


def new_frame_stack(shape, dtype):
    """A zeroed (T, H, W) stack of ``dtype``: a numpy array if it is small, else a disk-backed `FrameStore`."""
    shape = tuple(int(v) for v in shape)
    nbytes = int(np.prod(shape, dtype=np.int64)) * np.dtype(dtype).itemsize
    if nbytes <= _limit_bytes():
        return np.zeros(shape, dtype=dtype)
    return FrameStore(shape, dtype)


def is_frame_store(obj):
    return isinstance(obj, FrameStore)


def max_projection(stack):
    """``np.asarray(stack).max(axis=0)`` one frame at a time (max is order-free: the same array)."""
    if isinstance(stack, np.ndarray):
        return stack.max(axis=0)
    out = None
    for t in range(len(stack)):
        frame = np.asarray(stack[t])
        out = frame.copy() if out is None else np.maximum(out, frame, out=out)
    return out


class FrameStore:
    """A (T, H, W) array on disk, one frame per chunk. See the module docstring."""

    def __init__(self, shape, dtype, directory=None):
        import zarr
        self.shape = tuple(int(v) for v in shape)
        if len(self.shape) != 3:
            raise ValueError(f'FrameStore holds (T, H, W) stacks, not {self.shape}')
        self.dtype = np.dtype(dtype)
        self.ndim = 3
        self._dir = tempfile.mkdtemp(prefix='pycat_frames_', dir=directory)
        self._finalizer = weakref.finalize(self, shutil.rmtree, self._dir, True)
        self._z = zarr.create_array(store=self._dir, shape=self.shape, dtype=self.dtype,
                                    chunks=(1,) + self.shape[1:], fill_value=0)

    @property
    def size(self):
        return int(np.prod(self.shape, dtype=np.int64))

    @property
    def nbytes(self):
        return self.size * self.dtype.itemsize

    def __len__(self):
        return self.shape[0]

    def __getitem__(self, idx):
        return np.asarray(self._z[idx])

    def __setitem__(self, idx, value):
        self._z[idx] = np.asarray(value, dtype=self.dtype)

    def as_full_array(self, dtype=None, progress_callback=None):
        """The whole stack in RAM, read frame by frame -- the EXPLICIT full read (``materialize_stack`` calls it)."""
        out = np.empty(self.shape, self.dtype if dtype is None else dtype)
        for t in range(self.shape[0]):
            out[t] = self._z[t]
            if progress_callback is not None:
                progress_callback(t + 1, self.shape[0])
        return out

    def __array__(self, dtype=None, copy=None):
        """**Refuse.** An on-disk stack read whole by accident (a thumbnail, a contrast estimate) is the bug
        `lazy_guard` exists for; say ``as_full_array()`` / ``materialize_stack`` when that is meant."""
        from pycat.file_io.lazy_guard import refuse_implicit_full_read
        refuse_implicit_full_read(self)

    def __reduce__(self):
        # A pickle carries the VALUES, as a plain array: the temporary store does not outlive this process.
        return (np.asarray, (self.as_full_array(),))

    def __iter__(self):
        for t in range(self.shape[0]):
            yield self[t]

    def max(self, axis=None):
        if axis is None:
            return max((self[t].max() for t in range(self.shape[0])), default=self.dtype.type(0))
        if axis == 0:
            return max_projection(self)
        raise ValueError('FrameStore.max supports axis=None or axis=0')

    def astype(self, dtype, copy=True):
        """The stack cast to ``dtype``, frame by frame (on disk again if it is still large)."""
        out = new_frame_stack(self.shape, dtype)
        for t in range(self.shape[0]):
            out[t] = self[t].astype(dtype)
        return out

    def close(self):
        self._finalizer()
