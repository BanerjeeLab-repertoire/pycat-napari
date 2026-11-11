"""The extracted 2-D image reader must produce byte-identical channel tuples to the original
``FileIOClass.open_2d_image`` inline loop it replaced (god-class decomposition piece #2).

Same safety property as the mask-reader test: an extraction that changes behaviour is a bug, not a
refactor. Reimplements the ORIGINAL loop as the oracle and asserts the new free function matches it
across page/channel shapes — headlessly, with fakes (no napari / Qt).
"""

import numpy as np
import pytest

pytestmark = pytest.mark.core


class _FakeDims:
    def __init__(self, S=1, C=1):
        self.S = S
        self.C = C


class _FakeImage:
    def __init__(self, S, C, scenes=('Image:0',)):
        self.dims = _FakeDims(S, C)
        self.scenes = scenes


def _install_fakes(monkeypatch, S, C):
    """Point the reader module's open_image/read_plane/extract_channel_info at deterministic fakes."""
    import pycat.file_io.readers.image_reader_2d as ir

    def open_image(path):
        return _FakeImage(S, C)

    def read_plane(image, path=None, scene=None, t=0, c=0, z=0, dtype=None):
        # encode the coordinate so identity is verifiable, not just shape
        return np.array([[scene if scene is not None else -1, c, t]])

    def extract_channel_info(image, ch_num, pixel_frame=None, file_stem=None):
        # Must track the real extract_channel_info signature as it grows, or the reader's call raises
        # TypeError which its `except: pass` swallows, leaving channel_info empty (which is exactly what
        # these assertions catch). It grew `pixel_frame` (classify modality from pixels when metadata is
        # silent) and then `file_stem` (prefer the user's filename over a generic pixel/position guess).
        return {'channel': ch_num, 'name': f'ch{ch_num}'}

    monkeypatch.setattr(ir, "open_image", open_image)
    monkeypatch.setattr(ir, "read_plane", read_plane)
    # extract_channel_info is imported inside the function from channel_naming
    import pycat.utils.channel_naming as cn
    monkeypatch.setattr(cn, "extract_channel_info", extract_channel_info)
    return open_image, read_plane, extract_channel_info


def _original_loop(file_path, open_image, read_plane):
    """Verbatim reimplementation of the pre-extraction inline channel loop (the oracle)."""
    image = open_image(file_path)
    num_pages = getattr(image.dims, 'S', 1)
    num_channels = getattr(image.dims, 'C', 1)
    if not hasattr(image.dims, 'S') and not hasattr(image.dims, 'C'):
        raise ValueError("Image does not have any channels or pages. Check file format.")
    out = []
    if num_pages > 1:
        k = 0
        for page_num in range(num_pages):
            for channel_num in range(num_channels):
                k += 1
                out.append((read_plane(image, path=file_path, scene=page_num, c=channel_num, t=0),
                            file_path, k))
    else:
        for channel_num in range(num_channels):
            out.append((read_plane(image, path=file_path, c=channel_num, t=0),
                        file_path, channel_num))
    return out


@pytest.mark.parametrize("S,C", [(1, 1), (1, 3)])
def test_extracted_image_reader_matches_original(monkeypatch, S, C):
    from pycat.file_io.readers.image_reader_2d import read_2d_image_channels
    oi, rp, _ = _install_fakes(monkeypatch, S, C)
    channels, channel_info, image = read_2d_image_channels("f.tif")
    old = _original_loop("f.tif", oi, rp)

    assert image is not None
    assert len(channels) == len(old)
    for n, o in zip(channels, old):
        assert n[1] == o[1] and n[2] == o[2]        # file_path + key identical
        assert np.array_equal(n[0], o[0])           # channel data identical

    # channel_info has one entry per channel, in channel order
    assert len(channel_info) == C
    assert [ci['channel'] for ci in channel_info] == list(range(C))


# ── 'S' is BioIO's SAMPLES axis (RGB), not scenes ─────────────────────────────────────────────────
# The oracle above read S > 1 as pages (aicsimageio 3's scene axis); against BioIO that asked for
# scene 1 of every one-scene RGB file and the 2-D open crashed. Samples become channels, in order.

@pytest.mark.parametrize("S,C", [(3, 1), (3, 2), (4, 1)])
def test_rgb_samples_become_channels(monkeypatch, S, C):
    import pycat.file_io.readers.image_reader_2d as ir
    _install_fakes(monkeypatch, S, C)

    def read_plane_samples(image, path=None, scene=None, t=0, c=0, z=0):
        return np.stack([np.full((2, 2), 10 * c + s) for s in range(S)], axis=-1)

    monkeypatch.setattr(ir, "read_plane_samples", read_plane_samples)
    channels, channel_info, _ = ir.read_2d_image_channels("f.png")
    assert [k for _, _, k in channels] == list(range(S * C))
    assert [int(d[0, 0]) for d, _, _ in channels] == [10 * c + s for c in range(C) for s in range(S)]
    assert [ci['label'] for ci in channel_info][:3] == ['Red', 'Green', 'Blue'][:min(S, 3)]
    assert len(channel_info) == S * C


def test_multi_scene_file_reads_every_scene(monkeypatch):
    import pycat.file_io.readers.image_reader_2d as ir
    _install_fakes(monkeypatch, 1, 2)
    monkeypatch.setattr(ir, "open_image", lambda path: _FakeImage(1, 2, scenes=('a', 'b', 'c')))
    channels, _, _ = ir.read_2d_image_channels("f.czi")
    assert [k for _, _, k in channels] == list(range(1, 7))                       # running key, as before
    assert [tuple(d[0][:2]) for d, _, _ in channels] == [(sc, c) for sc in range(3) for c in range(2)]
