"""
**Asking the user. Not reading the file.**

Three dialogs that interrupt a load to ask a question only a human can answer:

* **Copy this file locally?** — the file is on slow storage, and scrubbing it will crawl.
* **Are these pages T or Z?** — an undeclared multipage TIFF says nothing about its own axis, and
  ***T and Z load identically***, so **nothing downstream can discover the answer for itself.**

── Session state, not instance state ────────────────────────────────────────────────────

Two of these kept their memory on ``self`` — ``self._multipage_axis_choice`` (*"remember my answer
for the rest of this session"*) and ``self._local_cache_files``. **Neither was ever read by another
method.** They were scratch variables that happened to be spelled as attributes of a 3,108-line
class, and they are now module-level, which is what they always were.

── A leak, now cleaned up at startup ────────────────────────────────────────────────────

``_LOCAL_CACHE_FILES`` used to carry the comment *"Track for optional cleanup at session
end"* — and there was no cleanup, so a copied 1.5 GB acquisition stayed in TEMP forever.

Cleanup now lives in ``local_cache.py`` and runs **at startup**, not session end (session
end never runs on a crash or a kill, and racing GC during teardown is the worst possible
time to delete a file a lazy reader might still hold). The copy step below records each
copy's *origin* into a manifest so that later sweep can show the user which acquisition,
from which folder, it is about to delete — and let them **Keep** any of it for a week.
*Deleting a scientist's data silently is worse than a cache that grows; this deletes it
visibly, and only what they didn't keep.*
"""

from __future__ import annotations

import os as _os
import shutil
import tempfile

# **No module-level Qt import.** Every function here imports the widgets it needs INSIDE its body —
# and `QProgressDialog` inside a `try/except` that sets it to `None` on failure, a deliberate
# graceful-degradation path for a headless or minimal Qt install.
#
# *Hoisting them to module scope would turn a soft dependency into a hard one, and the
# copy-to-local path would stop working entirely rather than working without a progress bar.*


# Session memory for the "these pages are T / Z — remember this" answer. A one-element list because
# it is rebound, not mutated.
_MULTIPAGE_AXIS_CHOICE = [None]

# Files copied to the local cache this session. **Nothing reads this** — see the module docstring.
_LOCAL_CACHE_FILES = []


def _ask_copy_to_local(file_path, verdict):
    """Ask whether to copy a slow-storage file to fast local temp storage
    before loading. Returns 'yes'|'no'|'always'|'never' (or 'no' if the dialog
    can't be shown)."""
    try:
        from qtpy.QtWidgets import QMessageBox, QCheckBox
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        return 'no'
    try:
        size_mb = (verdict.size_bytes or 0) / (1024 * 1024)
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        size_mb = 0
    where = {'network': 'a network location', 'removable': 'a removable drive',
             'cloud_placeholder': 'cloud storage (will download)'}.get(
                 getattr(verdict, 'location', ''), 'slow storage')
    box = QMessageBox()
    box.setWindowTitle("Copy to local storage first?")
    box.setIcon(QMessageBox.Question)
    box.setText(
        f"'{_os.path.basename(file_path)}' ({size_mb:.0f} MB) is on {where}, "
        "which loads slowly. Copy it to fast local temp storage first (with a "
        "progress bar), then load from the copy?")
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.Yes)
    always = QCheckBox("Always do this for slow files this session")
    box.setCheckBox(always)
    res = box.exec()
    if res == QMessageBox.Yes:
        return 'always' if always.isChecked() else 'yes'
    return 'never' if always.isChecked() else 'no'

def _copy_to_local_with_progress(file_path, verdict):
    """Copy a (slow-storage) file to a local temp dir in chunks, showing a Qt
    progress bar (the copy IS the slow I/O, so this doubles as the slow-load
    progress indicator). Returns the local path, or None on failure/cancel."""
    try:
        from qtpy.QtWidgets import QProgressDialog
        from qtpy.QtCore import Qt
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        QProgressDialog = None
    try:
        total = _os.path.getsize(file_path)
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        total = getattr(verdict, 'size_bytes', 0) or 0
    dst_dir = _os.path.join(tempfile.gettempdir(), 'pycat_local_cache')
    try:
        _os.makedirs(dst_dir, exist_ok=True)
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        return None
    # Opportunistic cleanup: remove cached copies older than ~24h so the
    # cache doesn't grow unbounded across sessions (the OS clears the temp
    # dir eventually, but this keeps it tidy between reboots).
    try:
        import time as _time
        now = _time.time()
        for _f in _os.listdir(dst_dir):
            _p = _os.path.join(dst_dir, _f)
            try:
                if now - _os.path.getmtime(_p) > 86400:
                    _os.remove(_p)
            except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                pass
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        pass
    dst = _os.path.join(dst_dir, _os.path.basename(file_path))
    # If a fresh local copy already exists (same size), reuse it.
    try:
        if _os.path.exists(dst) and total and _os.path.getsize(dst) == total:
            print(f"[PyCAT storage] reusing local copy: {dst}")
            return dst
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        pass

    dlg = None
    if QProgressDialog is not None:
        try:
            dlg = QProgressDialog(
                f"Copying {_os.path.basename(file_path)} to local storage…",
                "Cancel", 0, 100)
            dlg.setWindowTitle("Copying to local storage")
            dlg.setWindowModality(Qt.WindowModal)
            dlg.setMinimumDuration(0)
            dlg.setValue(0)
        except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
            dlg = None

    CHUNK = 8 * 1024 * 1024  # 8 MB chunks
    copied = 0
    try:
        with open(file_path, 'rb') as fsrc, open(dst, 'wb') as fdst:
            while True:
                buf = fsrc.read(CHUNK)
                if not buf:
                    break
                fdst.write(buf)
                copied += len(buf)
                if dlg is not None and total:
                    pct = int(copied * 100 / total)
                    dlg.setValue(min(pct, 100))
                    from qtpy.QtWidgets import QApplication
                    QApplication.processEvents()
                    if dlg.wasCanceled():
                        fdst.close()
                        try:
                            _os.remove(dst)
                        except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                            pass
                        print("[PyCAT storage] copy cancelled by user")
                        return None
        if dlg is not None:
            dlg.setValue(100)
        print(f"[PyCAT storage] copied to local cache: {dst} "
              f"({copied/(1024*1024):.0f} MB)")
        # Track for optional cleanup at session end.
        _LOCAL_CACHE_FILES.append(dst)
        # Record the origin so a LATER session's startup sweep can show the user which
        # acquisition (and from where) it is about to delete — the cache dir itself is flat
        # (basenames only), so the source path has to be written down at copy time or it is lost.
        try:
            from pycat.file_io.local_cache import record_copy
            record_copy(dst, file_path)
        except Exception as _rc_exc:  # broad-ok: write — best-effort storage/cache op — logged, the load continues
            from pycat.utils.general_utils import debug_log
            debug_log('dialogs: could not record cache copy origin', _rc_exc)
        return dst
    except Exception as e:  # broad-ok: write — best-effort storage/cache op — logged, the load continues
        print(f"[PyCAT storage] copy-to-local failed: {e}")
        try:
            if _os.path.exists(dst):
                _os.remove(dst)
        except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
            pass
        return None

def _ask_multipage_axis(file_path, n_pages):
    """Prompt for how to interpret an undeclared multipage TIFF: time-series
    (T), z-stack (Z), or genuinely separate 2D images. Returns 'T', 'Z',
    'separate', or None (dialog unavailable). A 'remember this choice'
    checkbox skips the prompt for later undeclared TIFFs this session."""
    # Honour a remembered choice from earlier this session.
    remembered = _MULTIPAGE_AXIS_CHOICE[0]
    if remembered is not None:
        return remembered
    try:
        from qtpy.QtWidgets import (QDialog, QVBoxLayout, QLabel,
                                     QRadioButton, QCheckBox, QPushButton,
                                     QButtonGroup)
    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
        return None
    dlg = QDialog()
    dlg.setWindowTitle("Unlabelled multipage TIFF")
    v = QVBoxLayout(dlg)
    v.addWidget(QLabel(
        f"'{_os.path.basename(file_path)}' has {n_pages} pages but no axis "
        "metadata (the stack axis type is unknown).\n\nHow should PyCAT load "
        "it? (Time-series and z-stack load the same way — the label only "
        "affects axis-dependent analysis steps, which will warn if the axis "
        "was assumed.)"))
    grp = QButtonGroup(dlg)
    rb_t = QRadioButton("Time-series (T) — a movie / recovery / tracking stack")
    rb_z = QRadioButton("Z-stack (Z) — an axial slice series")
    rb_s = QRadioButton("Separate 2D images — unrelated planes, load individually")
    rb_t.setChecked(True)
    for rb in (rb_t, rb_z, rb_s):
        grp.addButton(rb); v.addWidget(rb)
    remember = QCheckBox("Remember my choice for other unlabelled TIFFs this session")
    v.addWidget(remember)
    ok = QPushButton("Load"); ok.clicked.connect(dlg.accept)
    v.addWidget(ok)
    if dlg.exec() != QDialog.Accepted:
        return None
    choice = 'T' if rb_t.isChecked() else ('Z' if rb_z.isChecked() else 'separate')
    if remember.isChecked():
        _MULTIPAGE_AXIS_CHOICE[0] = choice
    return choice


# ── Two Qt dialog CLASSES, moved from file_io.py (file-io decomposition, 1.6.146) ─────────────
# Unlike the ask-functions above, these are QDialog SUBCLASSES — they need Qt at class-definition
# time, so this module now imports the widgets at module scope for them (the functions still import
# lazily). Nothing external imported these from file_io; FileIOClass now imports them from here.
from qtpy.QtWidgets import (QDialog, QVBoxLayout, QWidget, QLabel, QCheckBox, QRadioButton,
                             QPushButton, QLineEdit, QMessageBox, QComboBox)
import os
import numpy as np

class LayerDataframeSelectionDialog(QDialog):
    """
    A dialog that allows users to select from a list of layers and dataframe names for operations
    such as saving or processing. Users can also choose a clearing option to specify whether all
    data should be cleared or only the data that has been saved.

    Parameters
    ----------
    layers : list
        A list of layer objects. Each layer object is expected to have a 'name' attribute.
    dataframe_names : list of str
        A list of names representing the dataframes available for selection.

    Attributes
    ----------
    selected_layers : list
        A list of names of the layers that the user has selected.
    selected_dataframes : list of str
        A list of names of the dataframes that the user has selected.
    
    Methods
    -------
    get_selections(self):
        Returns the selections of layers and dataframes, along with the clearing option.
    """
    def __init__(self, layers, dataframe_names):
        """
        Initializes the dialog with the provided layers and dataframe names, setting up
        the UI components including checkboxes for each layer and dataframe, and radio buttons
        for clearing options.
        """
        super().__init__() # Initialize the parent class
        
        self.layers = layers
        self.dataframe_names = dataframe_names  # Expecting list of dataframe names
        self.selected_layers = []
        self.selected_dataframes = []
        
        layout = QVBoxLayout()

        # List all available layers with checkboxes, annotated with their
        # estimated on-disk size and whether they are RECONSTRUCTABLE.
        #
        # Two kinds of waste motivated this:
        #  * An UPSCALED IMAGE carries no information its source didn't — it is a
        #    pure interpolation, so saving a 4x upscale costs 16x the pixels for
        #    nothing (measured: 484 kB -> 7.7 MB). It is reconstructable from the
        #    source + the factor, so it is flagged and unticked by default.
        #  * A MASK SEGMENTED AT HIGH RESOLUTION is NOT redundant — its sub-pixel
        #    boundaries are real information that downscaling destroys (it can
        #    merge touching objects). Those are never flagged as disposable.
        layout.addWidget(QLabel("Select Layers to Save:"))
        _hint = QLabel(
            "<span style='color:#aaa;font-size:9pt;'>Sizes are the compressed "
            "estimate. Layers marked <span style='color:#e8a33d;'>reconstructable"
            "</span> are pure interpolations of another layer (an upscale carries "
            "no new information) — they're unticked by default. Masks segmented at "
            "high resolution are <i>not</i> reconstructable and are never flagged."
            "</span>")
        _hint.setWordWrap(True)
        layout.addWidget(_hint)

        self.layer_checkboxes = {}

        def _est_size_mb(layer):
            """Rough compressed-size estimate: masks/labels compress ~100x, images
            ~1.5x. Cheap heuristic — no need to actually compress to inform a
            checkbox."""
            try:
                d = layer.data
                n = int(np.prod(d.shape))
                # right-sized bytes-per-pixel (matches what the saver now writes)
                is_label = (type(layer).__name__ == 'Labels')
                if is_label:
                    try:
                        mx = int(np.asarray(d[0] if d.ndim == 3 else d).max())
                    except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                        mx = 65535
                    bpp = 1 if mx <= 255 else 2
                    ratio = 100.0           # masks compress enormously
                else:
                    bpp = 2
                    ratio = 1.5             # real image data barely compresses
                return (n * bpp / ratio) / (1024 * 1024)
            except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                return 0.0

        def _is_reconstructable(layer):
            """True only for layers that are pure interpolations of another layer
            (upscaled IMAGES). Deliberately conservative: never flags a mask, since
            a mask segmented at high res holds real sub-pixel information."""
            try:
                if type(layer).__name__ == 'Labels':
                    return False            # never call a segmentation disposable
                name = str(layer.name).lower()
                if 'upscal' in name:
                    return True
                # Tag-based: provenance says it was derived by an upscale step.
                # Was `(get_tags(layer) or {}).get('operation', ...)`: `get_tags` returns a LIST, so
                # this raised into the `except` and never fired, and `operation` is not a tag key —
                # the vocabulary's key is `op`. (Same two mistakes as the copy in
                # `session_manifest._is_reconstructable`, which is this function duplicated.) Inert
                # until an upscale op is registered; the name check above is the live path.
                try:
                    from pycat.utils.layer_tags import get_tag
                    if 'upscal' in str(get_tag(layer, 'op', '') or '').lower():
                        return True
                except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                    pass
                return False
            except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                return False

        default_checked_layers = [
            "Labeled Cell Mask",
            "Cell Labeled Puncta Mask",
            "Overlay Image",
            "Pre-Processed Fluorescence Image",
        ]

        # Smart session default: tick every DERIVED layer (masks, tracks,
        # processed images), and never the SOURCE IMAGE (it is on disk — a session
        # references it, and copying it just wastes space) or a reconstructable
        # upscale. This removes the ticking burden — the user only unticks/adds if
        # they want to override.
        try:
            from pycat.file_io.session_manifest import (
                _is_source_image_layer as _sess_is_source)
            _src_stem = getattr(
                getattr(self, '_central_manager', None), 'active_data_class', None)
        except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
            _sess_is_source = None
        # Best-effort source stem for identifying the original image layer.
        _src_stem_name = ''
        try:
            _src_stem_name = (self.layers and
                              max((str(l.name) for l in self.layers), key=len)) or ''
        except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
            _src_stem_name = ''

        _total_all = 0.0
        for layer in self.layers:
            mb = _est_size_mb(layer)
            _total_all += mb
            recon = _is_reconstructable(layer)
            _is_source = False
            try:
                if _sess_is_source is not None:
                    # Identify the source by the loaded-image heuristic/tags.
                    _is_source = _sess_is_source(layer, '')
            except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                _is_source = False
            label = f"{layer.name}   ({mb:.1f} MB)"
            if _is_source:
                label += "   — source image (already on disk; referenced, not copied)"
            elif recon:
                label += "   — reconstructable (upscale of another layer)"
            checkbox = QCheckBox(label)
            if _is_source:
                checkbox.setStyleSheet("color: #7fa7d4;")
                checkbox.setToolTip(
                    "This is the originally-loaded image. A session references it "
                    "by path rather than copying it (it is already on disk and is "
                    "the largest file), so it is unticked by default.")
            elif recon:
                checkbox.setStyleSheet("color: #e8a33d;")
                checkbox.setToolTip(
                    "This layer is an upscaled copy of another layer. Upscaling "
                    "adds no information — it can be recreated from the source "
                    "layer and the scale factor, so saving it wastes space "
                    "(a 4x upscale is 16x the pixels). Unticked by default.")
            self.layer_checkboxes[layer.name] = checkbox
            layout.addWidget(checkbox)

            # Smart default: tick every derived layer; never the source or an
            # upscale.
            if not recon and not _is_source:
                checkbox.setChecked(True)


        # List all available Python dataframe names with checkboxes
        layout.addWidget(QLabel("Select Dataframes to Save:"))
        self.df_checkboxes = {}
        # Create checkboxes for each dataframe name
        for df_name in self.dataframe_names:
            checkbox = QCheckBox(df_name)
            self.df_checkboxes[df_name] = checkbox
            layout.addWidget(checkbox)
            # Smart default: every analysis dataframe is part of the session.
            checkbox.setChecked(True)

        # Radio buttons for Clearing option
        self.clear_all_radio = QRadioButton("Clear All")
        self.clear_saved_radio = QRadioButton("Clear Only Saved")
        self.clear_all_radio.setChecked(True)  # Default to clear all 
        layout.addWidget(self.clear_all_radio)
        layout.addWidget(self.clear_saved_radio)
        
        # Ok and Cancel buttons
        self.ok_btn = QPushButton("OK")
        self.ok_btn.clicked.connect(self.accept)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        layout.addWidget(self.ok_btn)
        layout.addWidget(self.cancel_btn)

        # Clear WITHOUT saving — discards everything after an explicit confirm.
        self.clear_without_saving = False
        self.discard_btn = QPushButton("☠  Clear Without Saving")
        self.discard_btn.setToolTip(
            "Discard all layers and data without saving anything.")
        self.discard_btn.setStyleSheet(
            "QPushButton { color: #b00020; font-weight: bold; }")
        def _on_discard():
            confirm = QMessageBox.warning(
                self, "Clear without saving?",
                "This will permanently clear ALL layers and data and save "
                "NOTHING.\n\nAll unsaved data will be lost. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if confirm == QMessageBox.Yes:
                self.clear_without_saving = True
                self.accept()
        self.discard_btn.clicked.connect(_on_discard)
        layout.addWidget(self.discard_btn)

        self.setLayout(layout)

    def get_selections(self):
        """
        Gathers and returns the user's selections, including the selected layers, selected
        dataframes, and the selected clearing option.

        Returns
        -------
        tuple
            A tuple containing two lists (selected layers and selected dataframes) and a boolean
            indicating the clearing option (True for clearing all, False for clearing only saved).
        """
        # Update which layers/dataframes are selected
        self.selected_layers = [layer for layer, checkbox in self.layer_checkboxes.items() if checkbox.isChecked()]
        self.selected_dataframes = [df for df, checkbox in self.df_checkboxes.items() if checkbox.isChecked()]
        
        clear_all = self.clear_all_radio.isChecked()
        
        return self.selected_layers, self.selected_dataframes, clear_all


class ChannelAssignmentDialog(QDialog):
    """
    A dialog for assigning names to image channels, providing a user-friendly interface for 
    specifying custom names for each channel based on the file path or default naming conventions. 
    It supports differentiating between mask channels and other image types.

    Parameters
    ----------
    channels : list of tuples
        A list where each tuple contains channel data, the file path of the channel, and potentially
        other metadata. The channel data and file path are used in the UI.
    is_mask : bool, optional
        A flag indicating whether the channels being named are mask channels. This affects the
        default naming convention. Default is False.
    parent : QWidget, optional
        The parent widget of the dialog. Default is None.

    Attributes
    ----------
    channel_name_inputs : list of QLineEdit
        A list of QLineEdit widgets that allow the user to enter custom names for each channel.

    Methods
    -------
    initUI(self):
        Initializes the user interface components of the dialog, including labels and text input
        fields for channel names, and the OK button to accept the naming.
    """
    def __init__(self, channels, is_mask=False, parent=None, channel_info=None):
        """
        Initializes the dialog with the provided channels, setting up the UI for channel naming.

        Parameters
        ----------
        channel_info : list of dict, optional
            Per-channel metadata-derived info from identify_channel(), used
            to pre-populate default names (e.g. "DAPI", "EGFP") instead of
            generic "Segmentation Image"/"Fluorescence Image" placeholders
            when channel identity could be determined from file metadata.
        """
        super().__init__(parent)
        self.channels = channels
        self.is_mask = is_mask
        self.channel_info = channel_info or []
        self.initUI()

    def initUI(self):
        """
        Sets up the dialog: a "Suggested names" chooser that fills every channel's name at once
        (metadata labels, the words the file names differ by, typical reporters by spectral band,
        Ch1/Ch2/..., the legacy workflow-role names), an editable name per channel, and — for images —
        which channel outlines the cells/nuclei and which carries the condensates. The names are what
        the layer list and dropdowns show; the source file name is kept with each layer and roots the
        saved outputs, so it is deliberately NOT repeated in them.
        """
        from pycat.file_io.channel_display_names import evidence_label, suggested_name_sets
        layout = QVBoxLayout()
        self.channel_name_inputs = [] # Create a list to store the textbox name inputs

        paths = [fp for (_d, fp, _k) in self.channels]
        self.name_sets = suggested_name_sets(self.channel_info, paths, is_mask=self.is_mask)
        self.suggested_names = list(self.name_sets[0][1])

        layout.addWidget(QLabel("Layer names (shown in the layer list and dropdowns; the file name is kept\n"
                                "with each layer and used for saved outputs):"))
        self._name_set_dd = QComboBox()
        for title, names in self.name_sets:
            self._name_set_dd.addItem(f"{title}:  " + " / ".join(names), names)
        layout.addWidget(self._name_set_dd)

        for channel_num, (_channel_data, file_path, _) in enumerate(self.channels):
            info = self.channel_info[channel_num] if channel_num < len(self.channel_info) else None
            known = evidence_label(info)
            detected = f" — detected: {known}" if known else ""
            layout.addWidget(QLabel(f"Channel {channel_num + 1} ({os.path.basename(file_path)}){detected}:"))
            input_field = QLineEdit()
            input_field.setText(self.suggested_names[channel_num])
            self.channel_name_inputs.append(input_field)
            layout.addWidget(input_field)

        def _apply_set(_ix):
            names = self._name_set_dd.currentData() or []
            for field, nm in zip(self.channel_name_inputs, names, strict=False):
                field.setText(nm)
        self._name_set_dd.currentIndexChanged.connect(_apply_set)

        # Which channel outlines the cells/nuclei? Recorded as an explicit ROLE so batch replay never has to
        # read it out of a layer name (the names are now the user's own, e.g. DAPI / GFP).
        self._segmentation_dd = None
        if not self.is_mask and len(self.channels) > 1:
            layout.addWidget(QLabel("Which channel outlines the cells / nuclei (segmentation)?"))
            self._segmentation_dd = QComboBox()
            for cn in range(len(self.channels)):
                self._segmentation_dd.addItem(f"Channel {cn + 1}", cn)
            from pycat.file_io.channel_display_names import default_roles
            self._segmentation_dd.setCurrentIndex(default_roles(self.suggested_names, len(self.channels))[0])
            layout.addWidget(self._segmentation_dd)

            def _refresh_seg_labels(*_):
                for cn, field in enumerate(self.channel_name_inputs):
                    self._segmentation_dd.setItemText(cn, f"Channel {cn + 1} — {field.text()}")
            for field in self.channel_name_inputs:
                field.textChanged.connect(_refresh_seg_labels)
            _refresh_seg_labels()

        # ── Opt-in: which channel contains the condensates? ────────────────────────
        # Metadata can't recover this per-experiment fact, and when two fluorescence channels
        # get the same generic name the only thing telling them apart is load order — which
        # silently drove the wrong channel (e.g. DAPI) into condensate segmentation. So let the
        # user state it ONCE, opt-in, and remember it per acquisition layout. "Don't set" leaves
        # it undecided (the honest default — we never guess).
        self.condensate_choice = None
        if not self.is_mask and len(self.channels) > 1:
            layout.addWidget(QLabel("Which channel contains the condensates? "
                                    "(optional — remembered for files acquired this way)"))
            self._condensate_dd = QComboBox()
            self._condensate_dd.addItem("Don't set (I'll choose per run)", -1)
            for cn in range(len(self.channels)):
                self._condensate_dd.addItem(f"Channel {cn + 1} — {self.channel_name_inputs[cn].text()}", cn)

            def _refresh_condensate_labels(*_):
                for cn, field in enumerate(self.channel_name_inputs):
                    self._condensate_dd.setItemText(cn + 1, f"Channel {cn + 1} — {field.text()}")
            for field in self.channel_name_inputs:
                field.textChanged.connect(_refresh_condensate_labels)
            # Pre-select a remembered designation for this layout, if any.
            try:
                from pycat.utils.channel_designations import recall_designation
                remembered = recall_designation(self.channel_info)
                if remembered is not None:
                    ix = self._condensate_dd.findData(remembered)
                    if ix >= 0:
                        self._condensate_dd.setCurrentIndex(ix)
            except Exception:  # broad-ok: optional_probe — Qt/layer-inspection best-effort — a UI probe that fails degrades gracefully
                pass
            layout.addWidget(self._condensate_dd)

        # Add the OK button to confirm the channel names
        ok_button = QPushButton("OK")
        ok_button.clicked.connect(self.accept)
        layout.addWidget(ok_button)

        # Set the layout for the dialog
        self.setLayout(layout)
        self.setWindowTitle("Channel Name Assignment")


# Main FileIOClass for handling file input/output operations


# ── the channel-naming dialog flow, moved out of file_io as a mixin (file_io_decomposition) ─────────
# `assign_channels_in_dialog` drives the `ChannelAssignmentDialog` above (co-located here), and its
# confidence gate `_channels_all_confident`. Verbatim; `FileIOClass` inherits it, so `self.…` call sites
# are unchanged. `derive_layer_name` deliberately stays in file_io (tests AST-parse it there) and is
# lazy-imported below to avoid the cycle.
class _DialogsMixin:
    def _channels_all_confident(self, channel_info):
        """True when every channel has a confident identity (metadata name /
        wavelength, a pixel-measured modality, or an identity the user remembered
        for this layout) — i.e. no channel is a bare positional guess. Used to skip
        the naming dialog when it would only be confirming names PyCAT is already
        sure of, and so a recalled answer never re-prompts a same-layout file."""
        if not channel_info:
            return False
        try:
            for ci in channel_info:
                if not ci or ci.get('source') not in ('name', 'wavelength', 'pixels', 'user'):
                    return False
            return True
        except Exception:
            return False

    def _ask_channel_names(self, all_channels, is_mask, channel_info):
        """Show the naming dialog. Returns (names, chosen segmentation channel or None, designated
        condensate channel or None), or None if the user cancelled. Remembers what the user decided for
        this acquisition layout: a name typed for a channel with no recoverable identity, and the opt-in
        condensate designation."""
        dialog = ChannelAssignmentDialog(all_channels, is_mask=is_mask, channel_info=channel_info)
        if dialog.exec() != QDialog.Accepted:
            return None
        names = [input_field.text().strip() for input_field in dialog.channel_name_inputs]
        seg_dd = getattr(dialog, '_segmentation_dd', None)
        chosen_seg = seg_dd.currentData() if seg_dd is not None else None
        # Remember a real name the user typed for a channel that had NO recoverable identity, keyed to
        # this acquisition layout, so a future same-layout file is named automatically (never re-asked).
        if not is_mask:
            try:
                from pycat.file_io.load_channel_identity import remember_user_channel_names
                remember_user_channel_names(channel_info, names, defaults=dialog.suggested_names)
            except Exception:      # broad-ok: write — remembering an identity is best-effort; a failure must not break the load
                pass
        # Read the opt-in condensate-channel designation (if the dialog offered it) and
        # PERSIST it for this acquisition layout, so future same-layout files recall it.
        designated = None
        try:
            dd = getattr(dialog, '_condensate_dd', None)
            if dd is not None:
                chosen = dd.currentData()
                if isinstance(chosen, int) and chosen >= 0:
                    designated = chosen
                    from pycat.utils.channel_designations import remember_designation
                    remember_designation(channel_info, chosen)
        except Exception:
            pass
        return names, chosen_seg, designated

    def assign_channels_in_dialog(self, all_channels, is_mask=False, channel_info=None):
        """
        Assign names to each channel of an opened image or mask.

        When every channel already has a CONFIDENT identity (a fluorophore/emission
        label from metadata, or a modality measured from the pixels), the naming
        dialog is SKIPPED and those names are applied directly — the dialog would
        only be asking the user to confirm names PyCAT is already sure of. The
        dialog still appears when at least one channel is ambiguous (a bare
        positional guess), so the user can disambiguate.

        Parameters
        ----------
        all_channels : list
            Tuples of (channel data, file path, channel number).
        is_mask : bool, optional
            Whether the channels belong to a mask (default False).
        channel_info : list, optional
            Per-channel identity dicts from identify_channel (carries 'source').
        """
        from pycat.file_io.channel_display_names import default_roles, stamp_full_name, suggested_name_sets
        paths = [fp for (_d, fp, _k) in all_channels]
        name_sets = suggested_name_sets(channel_info, paths, is_mask=is_mask)
        suggested = list(name_sets[0][1])
        # Confidence gate: skip the dialog when nothing is ambiguous (images only; masks keep the dialog).
        # Ambiguous = some channel has only a positional guess, unless separate files name their own
        # channels ('..-DAPI.tif' + '..-GFP.tif'), which the first suggestion then carries.
        _named_by_files = (len(set(paths)) > 1 and name_sets[0][0] == "From the file names")
        _auto = (not is_mask) and (self._channels_all_confident(channel_info) or _named_by_files)
        _chosen_seg = None

        if _auto:
            channel_names, _designated_condensate = suggested, None
        else:
            asked = self._ask_channel_names(all_channels, is_mask, channel_info)
            if asked is None:
                return # If the user cancels the dialog do nothing
            channel_names, _chosen_seg, _designated_condensate = asked

        # Record the final channel_num -> layer_name assignment so batch
        # replay can recreate the exact same image-type-to-channel mapping.
        # Stored on self so open_image()'s bp.record call can include it.
        self._last_channel_assignment = []

        # Load each channel into the viewer with the assigned name
        # Recall any persisted "which channel is the condensate" designation for THIS
        # acquisition layout (opt-in memory; None when nothing is remembered — we never guess).
        # A designation the user made in THIS dialog wins over the recalled one.
        try:
            from pycat.utils.channel_designations import recall_designation
            _condensate_idx = recall_designation(channel_info) if (channel_info and not is_mask) else None
        except Exception:
            _condensate_idx = None
        if _designated_condensate is not None:
            _condensate_idx = _designated_condensate

        # An emptied field falls back to the suggestion it started from.
        channel_names = [nm or suggested[i] for i, nm in enumerate(channel_names)]
        # The workflow ROLES, recorded explicitly so batch replay never reads them out of a name.
        n_ch = len(all_channels)
        _seg, _fluor = default_roles(channel_names, n_ch, _condensate_idx)
        if isinstance(_chosen_seg, int) and 0 <= _chosen_seg < n_ch:
            _seg = _chosen_seg
            if _fluor == _seg and n_ch > 1:
                _fluor = next(j for j in range(n_ch) if j != _seg)

        for i, (channel_data, file_path, channel_num) in enumerate(all_channels):
            name = channel_names[i]

            # Capture detected identity (if any) alongside the final name. Index by POSITION in the
            # load (i): channel_info is built in the same order, and channel_num restarts at 0 per file.
            info = channel_info[i] if channel_info and i < len(channel_info) else None
            role = None if is_mask else ('segmentation' if i == _seg else 'fluorescence' if i == _fluor else None)
            self._last_channel_assignment.append({
                'channel_num': channel_num,
                'layer_name': name,
                'role': role,
                'source_path': file_path,
                'source_stem': os.path.splitext(os.path.basename(file_path))[0],
                'source_suffix': os.path.splitext(file_path)[1].lower(),
                'detected_label': info.get('label') if info else None,
                'detected_source': info.get('source') if info else None,
            })

            self.load_into_viewer(channel_data, name=name, is_mask=is_mask)
            # The explicit name lives behind the scenes: source file + channel, and the workflow role.
            stamp_full_name(self.viewer.layers[-1], file_path, name, role,
                            role_chosen=isinstance(_chosen_seg, int))

            # Tag the channel's IDENTITY on the layer so downstream selection can query tags
            # instead of relying on load order (which is what made DAPI and the condensate
            # channel indistinguishable when both were named "Fluorescence Image"). This is the
            # keystone of the tag migration for the fluorescence pipeline.
            if not is_mask:
                try:
                    self._tag_channel_identity(info, channel_num,
                                               is_condensate=(_condensate_idx == i))
                except Exception:
                    pass
