"""Opening an HDF5 file (.h5 / .hdf5) in PyCAT: look inside, then send each kind of content where PyCAT uses it.

BioIO has no HDF5 reader, so a dropped or opened .h5 used to stop at "no reader installed". An .h5 is a container,
not an image format, and a Lumicks C-Trap (Bluelake) file in particular holds many streams at once -- force (high-
and low-frequency), distance, bead tracking, trap position, photon counts, and sometimes confocal scans and
kymographs. ``inspect_h5`` lists what is there; ``open_h5`` acts on it:

  force + distance (Bluelake)    -> the Force-Distance Curve panel, with this file loaded (its Step 1)
  confocal scans / kymographs    -> image layers, reconstructed by lumicks.pylake from the photon counts;
                                    without pylake they are listed and the install named, never silently skipped
  plain image datasets (any HDF5, >= 2-D numeric) -> image layers (read lazily when large)

and always reports what the file contained and what was opened, so nothing in it goes unmentioned.
"""
from __future__ import annotations

import os

import numpy as np

H5_EXTENSIONS = ('.h5', '.hdf5', '.he5')
#: Above this an image dataset stays on disk (napari reads the planes it shows); below it is read once.
_IN_MEMORY_BYTES = 512 * 2 ** 20


def _h5py():
    try:
        import h5py
    except ImportError as exc:                       # an optional dependency: say what to install
        raise ImportError("Opening an .h5 file needs h5py (pip install h5py).") from exc
    return h5py


def inspect_h5(path):
    """What the file holds: ``{bluelake, fd, force_channels, distance_channels, scans, kymographs, images,
    streams}``. ``images`` are plain >= 2-D numeric datasets (``(name, shape, dtype)``) -- Bluelake's 1-D
    timelines are ``streams`` (group -> dataset names)."""
    h5py = _h5py()
    out = dict(bluelake=False, fd=False, force_channels=[], distance_channels=[], scans=[], kymographs=[],
               images=[], streams={})
    with h5py.File(path, 'r') as h:
        out['bluelake'] = 'Bluelake version' in h.attrs
        for g in ('Force LF', 'Force HF'):
            if g in h and isinstance(h[g], h5py.Group):
                out['force_channels'] += [f'{g}/{k}' for k in h[g].keys()]
        if 'Distance' in h and isinstance(h['Distance'], h5py.Group):
            out['distance_channels'] = [f'Distance/{k}' for k in h['Distance'].keys()]
        out['fd'] = bool(out['force_channels'] and out['distance_channels'])
        for key, field in (('Scan', 'scans'), ('Kymograph', 'kymographs')):
            if key in h and isinstance(h[key], h5py.Group):
                out[field] = list(h[key].keys())

        def visit(name, obj):
            if not isinstance(obj, h5py.Dataset):
                return
            top = name.split('/')[0]
            if out['bluelake'] and top in ('Scan', 'Kymograph', 'Point Scan'):
                return                                   # reconstructed by pylake, not raw arrays
            if obj.ndim >= 2 and obj.dtype.kind in 'uif' and min(obj.shape[-2:]) >= 8:
                out['images'].append((name, tuple(obj.shape), str(obj.dtype)))
            else:
                out['streams'].setdefault(top, []).append(name.split('/', 1)[-1])
        h.visititems(visit)
    return out


def _pylake():
    try:
        import lumicks.pylake as lk
        return lk
    except Exception:  # broad-ok: optional_probe -- pylake is an optional dependency
        return None


def _add_dataset_layer(viewer, path, name):
    f = _h5py().File(path, 'r')
    ds = f[name]
    if ds.nbytes <= _IN_MEMORY_BYTES:
        data = ds[()]
        f.close()
        return viewer.add_image(data, name=f'{os.path.basename(path)}: {name}')
    plane = np.asarray(ds[(0,) * (ds.ndim - 2)])
    lo, hi = (float(np.nanmin(plane)), float(np.nanmax(plane)))
    layer = viewer.add_image(ds, name=f'{os.path.basename(path)}: {name}',
                             contrast_limits=(lo, hi if hi > lo else lo + 1))
    layer.metadata['pycat_h5_handle'] = f            # keeps the file open while the layer reads from it
    return layer


def _add_bluelake_images(viewer, path, info):
    """Scans and kymographs through pylake; returns (opened names, message for the ones that could not be)."""
    lk = _pylake()
    names = [('scan', n) for n in info['scans']] + [('kymograph', n) for n in info['kymographs']]
    if not names:
        return [], ''
    if lk is None:
        return [], (f"{len(names)} confocal image(s) ({', '.join(n for _, n in names)}) are stored as photon-count "
                    "streams; PyCAT needs lumicks.pylake to rebuild them (pip install lumicks.pylake).")
    f = lk.File(path)
    opened, failed = [], []
    for kind, n in names:
        try:
            obj = f.scans[n] if kind == 'scan' else f.kymos[n]
            img = np.asarray(obj.get_image('rgb'))
            viewer.add_image(img, name=f'{os.path.basename(path)}: {kind} {n}', rgb=img.ndim == 3 and img.shape[-1] == 3)
            opened.append(f'{kind} {n}')
        except Exception as e:  # broad-ok: optional_probe — one unreadable scan is named in the open report; the rest still open
            failed.append(f'{kind} {n} ({e})')
    return opened, ('could not rebuild: ' + '; '.join(failed)) if failed else ''


def open_h5(file_io, path, clear_first=True):
    """Open an HDF5 file in PyCAT: every kind of content it holds goes where PyCAT uses it (module docstring)."""
    from pycat.utils.notify import show_info, show_warning
    info = inspect_h5(path)
    viewer = file_io.viewer
    base = os.path.basename(path)
    done, notes = [], []

    image_count = len(info['images']) + len(info['scans']) + len(info['kymographs'])
    if image_count and clear_first:
        viewer.layers.clear()
    for name, shape, dtype in info['images']:
        _add_dataset_layer(viewer, path, name)
        done.append(f"image '{name}' {shape}")
    if info['bluelake']:
        opened, msg = _add_bluelake_images(viewer, path, info)
        done += opened
        if msg:
            notes.append(msg)

    if info['fd']:
        cm = file_io.central_manager
        try:
            ami = cm.analysis_methods_ui
            ami._switch_to_fd_curve_analysis()
            ui = getattr(ami, 'current_analysis_ui', None)
            if ui is not None and hasattr(ui, 'load_path'):
                ui.load_path(path)
                done.append('force-distance traces -> Force-Distance Curve panel')
            else:
                notes.append('force-distance traces found; open Analysis > Force-Distance Curve and load the file')
        except Exception as e:  # broad-ok: optional_probe — the panel failure is named in the open report; the file's other content still opens
            notes.append(f'force-distance traces found, but the Force-Distance panel could not be opened: {e}')

    other = {g: v for g, v in info['streams'].items()
             if g not in ('Force LF', 'Force HF', 'Distance') or not info['fd']}
    if other:
        notes.append('also in the file (not opened): ' + '; '.join(f"{g} ({len(v)})" for g, v in sorted(other.items())))
    summary = f"{base}: " + ('opened ' + ', '.join(done) if done else 'nothing PyCAT can display was found')
    if notes:
        summary += '.\n' + '\n'.join(notes)
    print(f'[PyCAT h5] {summary}')
    (show_info if done else show_warning)(summary)
    return info
