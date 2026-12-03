"""The batch pixel-size gate: every file's scale is settled BEFORE a batch run starts.

Per file, in order:
  1. the file's own pixel size, when it is clearly correct (a real tag, physically plausible, not a script's
     unitless 1/1 placeholder -- ``utils.pixel_size.file_pixel_size_if_clear``);
  2. else the pixel size set in the GUI while the workflow was recorded (the ``set_pixel_size`` step);
  3. else the value the user gives when the batch starts (the GUI asks once, for every such file).

There is no fallback after that. A run that reaches a file with no pixel size stops that file with
``MetadataUnavailableError`` -- never 1.0 µm/px, never a remembered setting applied without asking.
"""
from __future__ import annotations

from pathlib import Path

from pycat.utils.errors import MetadataUnavailableError

RUN_PIXEL_SIZE_KEY = 'batch_pixel_size_um'      # config key: the value given at the batch-start gate


def probe_file_pixel_size(path):
    """``(um_per_px or None, reason)`` for one file, from its metadata. ``None`` unless clearly correct."""
    from pycat.utils.pixel_size import (file_pixel_size_if_clear, implausible_reason,
                                        is_unitless_tiff_placeholder)
    path = Path(path)
    try:
        if path.suffix.lower() == '.ims':
            from pycat.batch.steps._common import _ims_raw_plane
            _, um, _ = _ims_raw_plane(path)
            image = None
        else:
            from pycat.file_io.image_reader import open_image
            image = open_image(str(path))
            px = image.physical_pixel_sizes
            um = (float(px.X) + float(px.Y)) / 2.0 if px.X and px.Y else None
            if um is not None and file_pixel_size_if_clear(um, image=image) is not None:
                um = float(px.Y)                          # the value batch uses (see _common._load_image)
    except Exception as exc:  # broad-ok: optional_probe -- an unreadable scale is "not clearly correct"
        return None, f'its pixel size could not be read ({type(exc).__name__})'
    if um is None or (image is not None and is_unitless_tiff_placeholder(image, um, um))             or file_pixel_size_if_clear(um) is None:
        rec, src = recovered_pixel_size(path)
        if rec is not None:
            return rec, f'from the file ({src})'
    if um is None:
        return None, 'the file has no pixel size'
    if image is not None and is_unitless_tiff_placeholder(image, um, um):
        return None, 'the file only has a unitless 1/1 placeholder'
    if file_pixel_size_if_clear(um) is None:
        return None, implausible_reason(um) or f'the file states {um:g} µm/px, which is not usable'
    return float(um), 'from the file'


def recovered_pixel_size(path):
    """``(µm/px, source)`` the reader missed but the GUI loaders recover (OME-XML, TIFF tags, Bluelake
    calibration), when clearly correct; else ``(None, None)``. Not for .ims (the reader there is complete)."""
    if Path(path).suffix.lower() == '.ims':
        return None, None
    from pycat.file_io.naming import recover_pixel_size_um
    from pycat.utils.pixel_size import file_pixel_size_if_clear
    um, src = recover_pixel_size_um(str(path))
    um = file_pixel_size_if_clear(um)
    return (um, src) if um is not None else (None, None)


def recorded_pixel_size(config):
    """The pixel size set in the GUI while this workflow was recorded (the last one set), or ``None``."""
    um = None
    for step in (config or {}).get('steps', []):
        if step.get('step') == 'set_pixel_size':
            v = (step.get('params') or {}).get('um_per_px')
            if v and float(v) > 0:
                um = float(v)
    return um


def run_pixel_size(config):
    """``(um, source)`` for files without a clearly correct pixel size of their own, or ``(None, None)``."""
    um = recorded_pixel_size(config)
    if um is not None:
        return um, 'set when this workflow was recorded'
    um = (config or {}).get(RUN_PIXEL_SIZE_KEY)
    if um and float(um) > 0:
        return float(um), 'given when this batch was started'
    return None, None


def files_without_pixel_size(files, config):
    """The files that need a pixel size from the user: ``[(path, reason)]``. Empty when the run can start."""
    if run_pixel_size(config)[0] is not None:
        return []
    out = []
    for f in files:
        um, why = probe_file_pixel_size(f)
        if um is None:
            out.append((Path(f), why))
    return out


def require_pixel_sizes(files, config):
    """For runs without the GUI: raise ``MetadataUnavailableError`` naming every file that has no pixel size.
    Set one with ``config['batch_pixel_size_um']`` (or record ``set_pixel_size`` in the workflow)."""
    missing = files_without_pixel_size(files, config)
    if missing:
        lines = '\n'.join(f'  {p.name}: {why}' for p, why in missing)
        raise MetadataUnavailableError(
            f"{len(missing)} file(s) have no usable pixel size and none was set for this batch:\n{lines}\n"
            f"Set it in the config as '{RUN_PIXEL_SIZE_KEY}' (µm per pixel), or record the workflow with the "
            f"pixel size set.")


def ask_pixel_size(missing, parent=None):
    """The GUI gate: ask once for the pixel size of every file in ``missing``. µm/px, or ``None`` if cancelled.
    Pre-filled with the last pixel size the user entered, which is only ever a suggestion."""
    from qtpy.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QLabel,
                                QVBoxLayout)
    from pycat.utils.pixel_size import remember_user_pixel_size, remembered_user_pixel_size

    dlg = QDialog(parent)
    dlg.setWindowTitle('Set pixel size for this batch')
    dlg.setModal(True)
    v = QVBoxLayout(dlg)
    shown = missing[:12]
    names = '<br>'.join(f'{p.name} — {why}' for p, why in shown)
    if len(missing) > len(shown):
        names += f'<br>… and {len(missing) - len(shown)} more'
    msg = QLabel(f"<b>{len(missing)} file(s) have no usable pixel size.</b><br>"
                 f"The value you enter is used for these files only; files with a valid pixel size keep "
                 f"their own.<br><br><span style='font-size:9pt;'>{names}</span>")
    msg.setWordWrap(True)
    v.addWidget(msg)
    row = QHBoxLayout()
    row.addWidget(QLabel('Pixel size:'))
    field = QDoubleSpinBox()
    field.setRange(0.0, 1000.0)
    field.setDecimals(4)
    field.setSuffix(' µm/px')
    field.setValue(remembered_user_pixel_size() or 0.0)
    row.addWidget(field)
    v.addLayout(row)
    buttons = QDialogButtonBox()
    ok = buttons.addButton('Use this pixel size', QDialogButtonBox.AcceptRole)
    buttons.addButton('Cancel batch', QDialogButtonBox.RejectRole)
    ok.clicked.connect(lambda: dlg.accept() if field.value() > 0 else None)
    buttons.rejected.connect(dlg.reject)
    v.addWidget(buttons)
    if not dlg.exec():
        return None
    um = float(field.value())
    remember_user_pixel_size(um)
    return um
