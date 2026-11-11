"""One movie loader for the viewer and batch: the panel's own lazy readers, without Qt (1.7.006).

The viewer opens a (T, Y, X) movie with a lazy per-frame reader chosen by format -- ``_TiffPageStack``
for TIFF / OME-TIFF, ``_ImsReaderTYX`` for Imaris, libCZI through the structured reader (or BioFormats for
a fast-streaming CZI) -- and nothing reads more than the frame asked for. Batch used to read every frame
into one array through a different path, which held the whole movie in RAM, could not open ``.ims`` at all
and read CZI at ~1 s per plane. `open_movie` makes the SAME reader choice the viewer's stack openers make
(``stack_openers._open_stack_generic`` / ``_open_stack_ims`` / ``_open_czi_streaming``), so a movie loads the
same way wherever it is opened.

The readers hand out frames in [0, 1] (``to_unit_float32``), as the viewer's layers hold them.
`RawCountFrames` is the view batch replays use: the same reader's frames, in the source's raw counts and
dtype, exactly what batch has always analysed. For uint8 / uint16 sources that is the [0, 1] frame scaled
back (exact for every value -- pinned in the tests); for other dtypes it reads the plane raw.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from pycat.utils.general_utils import debug_log


@dataclass
class MovieSource:
    """One channel of a (T, Y, X) movie, read lazily. ``frames[t]`` is a [0, 1] float32 plane."""
    frames: Any
    path: str
    channel: int
    n_t: int
    n_c: int
    shape: tuple
    src_dtype: np.dtype
    microns_per_pixel: float = 1.0
    image: Any = None                   # the structured reader, when there is one (raw-plane fallback)
    retain: list = field(default_factory=list)

    def close(self):
        for obj in [self.frames, *self.retain]:
            closer = getattr(obj, 'close', None)
            if callable(closer):
                try:
                    closer()
                except Exception as exc:        # broad-ok: optional_probe — closing a reader is best effort
                    debug_log('movie_source: close failed', exc)


def _ims_source(path, channel):
    import hdf5plugin  # noqa: F401  registers the LZ4 / zstd filters Imaris writes with
    from imaris_ims_file_reader.ims import ims as ImsReader

    from pycat.file_io.readers.ims_reader import _ims_pixel_size_um, _ImsReaderTYX
    reader = ImsReader(path, squeeze_output=False)
    T, C, Z, H, W = reader.shape
    if Z != 1 or T < 2 or not 0 <= channel < C:
        return None
    try:
        mpp = _ims_pixel_size_um(reader, W) or 1.0
    except Exception as exc:                    # broad-ok: optional_probe — as the viewer: 1.0 µm/px
        debug_log('movie_source: IMS pixel size unreadable, using 1.0 µm/px', exc)
        mpp = 1.0
    return MovieSource(_ImsReaderTYX(reader, channel), path, channel, int(T), int(C), (int(T), int(H), int(W)),
                       np.dtype(reader.dtype), float(mpp), retain=[reader])


def _czi_streaming_source(path, channel, image):
    from pycat.file_io.readers import czi_bioformats as czibf
    if not czibf.bioformats_available():
        raise RuntimeError(f'{os.path.basename(path)} is a Zeiss fast-streaming CZI, which libCZI cannot '
                           'decode: install the BioFormats extra (pip install pycat-napari[bioformats]).')
    reader = czibf.CziBioFormatsReader(path)
    if reader.n_t < 2 or not 0 <= channel < reader.n_c:
        return None
    px = getattr(image, 'physical_pixel_sizes', None)
    mpp = float(px.Y) if px is not None and px.Y else 1.0
    return MovieSource(czibf._CziChannelStack(reader, channel), path, channel, reader.n_t, reader.n_c,
                       (reader.n_t, reader.H, reader.W), np.dtype(reader.src_dtype), mpp, image=image,
                       retain=[reader])


def open_movie(path, channel=0, scene=None):
    """The movie at ``path``, one channel, as the viewer would open it -- or None if it is not a (T, Y, X)
    movie (a single plane, a z-stack, a T-Z stack, or no such channel)."""
    from pycat.file_io.lazy_sources import _LazyArraySource, _TiffPageStack
    from pycat.file_io.naming import _ome_pixel_size_um, _tiff_pixel_size_um
    from pycat.file_io.readers.stack_layer_builders import (
        build_tifffile_fallback_wrapper,
        build_timeseries_wrapper,
    )
    from pycat.file_io.readers.stack_metadata import read_stack_structure

    path = str(path)
    ext = os.path.splitext(path)[1].lower()
    if ext == '.ims':
        return _ims_source(path, channel)
    if ext == '.czi':
        from pycat.file_io.readers import czi_bioformats as czibf
        can_read, image = czibf.probe_libczi(path)
        if not can_read:
            return _czi_streaming_source(path, channel, image)

    struct = read_stack_structure(path, ext, tiff_page_stack_cls=_TiffPageStack,
                                  tiff_pixel_size_um=_tiff_pixel_size_um, ome_pixel_size_um=_ome_pixel_size_um)
    if not struct.reader_has_structure:
        arr = struct.fallback_array
        if channel != 0 or struct.n_frames is None or struct.n_frames < 2:
            return None
        wrapper, refs, _ = build_tifffile_fallback_wrapper(arr, lazy_array_source_cls=_LazyArraySource)
        src = getattr(arr, '_src_dtype', None) or getattr(arr, 'dtype', np.float32)
        return MovieSource(wrapper, path, 0, int(struct.n_frames), 1, (int(struct.n_frames), struct.H, struct.W),
                           np.dtype(src), float(struct.microns_per_pixel or 1.0), retain=list(refs))

    image = struct.image
    if scene is not None and struct.scenes:
        image.set_scene(struct.scenes[int(scene)] if isinstance(scene, (int, np.integer)) else scene)
    d = image.dims
    n_t, n_c, n_z = int(getattr(d, 'T', 1) or 1), int(getattr(d, 'C', 1) or 1), int(getattr(d, 'Z', 1) or 1)
    H, W = int(d.Y), int(d.X)
    if n_t < 2 or n_z != 1 or not 0 <= channel < n_c:
        return None
    wrapper, refs, _ = build_timeseries_wrapper(path, ext, image, channel, n_t, n_c, H, W,
                                                tiff_page_stack_cls=_TiffPageStack,
                                                lazy_array_source_cls=_LazyArraySource)
    src = getattr(wrapper, '_src_dtype', None) or getattr(image, 'dtype', None) or np.float32
    return MovieSource(wrapper, path, channel, n_t, n_c, (n_t, H, W), np.dtype(src),
                       float(struct.microns_per_pixel or 1.0), image=image, retain=list(refs))


_EXACT_BACK = {np.dtype(np.uint8), np.dtype(np.uint16)}   # signed: skimage clips min and min + 1 to -1


def _to_raw(unit, src_dtype):
    """Invert ``to_unit_float32`` (x / max) for a uint8 / uint16 source -- exact for every value (tests)."""
    return np.rint(np.asarray(unit, dtype=np.float64) * np.iinfo(src_dtype).max).astype(src_dtype)


class RawCountFrames:
    """``source``'s frames in RAW counts and the source dtype -- (T, Y, X), indexable like an array, lazy.

    ``[t]`` and ``[t, rows, cols]`` read one frame; a frame slice / index list, optionally with step-1 row and
    column slices (a frame range, a rectangle), is another lazy view; any other selection reads just those
    frames. ``np.asarray`` reads every frame of the view -- an explicit full read, for the steps that need one."""

    def __init__(self, source: MovieSource, frames=None, window=None):
        self._src = source
        self._idx = list(range(source.n_t)) if frames is None else [int(t) for t in frames]
        H, W = source.shape[1:]
        self._win = window or (0, H, 0, W)                 # (y0, y1, x0, x1) in source pixels
        y0, y1, x0, x1 = self._win
        self.dtype = np.dtype(source.src_dtype)
        self.shape = (len(self._idx), y1 - y0, x1 - x0)
        self.ndim = 3
        self._exact = self.dtype in _EXACT_BACK

    def __len__(self):
        return self.shape[0]

    def _full_frame(self, t):
        if self._exact:
            return _to_raw(self._src.frames[t], self.dtype)
        if self.dtype.kind == 'f' and self.dtype.itemsize <= 4:
            return np.asarray(self._src.frames[t], dtype=self.dtype)
        if self._src.image is None:
            raise TypeError(f'{os.path.basename(self._src.path)}: {self.dtype} frames cannot be read as raw counts '
                            'from this reader')
        from pycat.file_io.image_reader import (
            read_plane,  # signed / 32-bit / float64: read the plane raw
        )
        return np.asarray(read_plane(self._src.image, path=self._src.path, t=t, c=self._src.channel))

    def _frame(self, i):
        y0, y1, x0, x1 = self._win
        f = self._full_frame(self._idx[i])
        return f if (y0, x0) == (0, 0) and f.shape == (y1, x1) else f[y0:y1, x0:x1]

    def _sub_window(self, yx):
        """The window for step-1 row/column slices of this view, or None for any other selection."""
        rows, cols = (tuple(yx) + (slice(None), slice(None)))[:2]
        if len(yx) > 2 or not all(isinstance(s, slice) and s.step in (None, 1) for s in (rows, cols)):
            return None
        y0, _, x0, _ = self._win
        r0, r1, _ = rows.indices(self.shape[1])
        c0, c1, _ = cols.indices(self.shape[2])
        return (y0 + r0, y0 + max(r0, r1), x0 + c0, x0 + max(c0, c1))

    def __getitem__(self, idx):
        t_sel, yx = (idx[0], idx[1:]) if isinstance(idx, tuple) else (idx, ())
        if isinstance(t_sel, (int, np.integer)):
            i = int(t_sel) + (len(self) if t_sel < 0 else 0)
            if not 0 <= i < len(self):
                raise IndexError(f'frame {t_sel} out of range for {len(self)} frames')
            return self._frame(i)[yx] if yx else self._frame(i)
        sel = list(range(*t_sel.indices(len(self)))) if isinstance(t_sel, slice) else [int(t) for t in t_sel]
        win = self._sub_window(yx)
        if win is not None:
            return RawCountFrames(self._src, [self._idx[i] for i in sel], win)     # still lazy
        frames = [self._frame(i)[yx] for i in sel]
        return np.stack(frames) if frames else np.empty((0,) + self.shape[1:], self.dtype)[(slice(None),) + yx]

    def as_full_array(self, dtype=None, progress_callback=None):
        """The whole movie in RAM, raw counts -- the EXPLICIT full read (``materialize_stack`` calls it)."""
        out = np.empty(self.shape, self.dtype if dtype is None else dtype)
        for i in range(len(self)):
            out[i] = self._frame(i)
            if progress_callback is not None:
                progress_callback(i + 1, len(self))
        return out

    def __array__(self, dtype=None, copy=None):
        """The whole movie -- deliberately NOT a refusal (see `_IN_MEMORY` in tests/test_no_eager_reads.py):
        this view is batch-only, never a napari layer, and a batch step that asks for an array is asking for
        the movie the pre-lazy batch loader always handed it. Steps that read by frame never get here."""
        out = self.as_full_array()
        return out if dtype is None else out.astype(dtype)
