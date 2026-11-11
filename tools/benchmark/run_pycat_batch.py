"""Replay a recorded PyCAT config over a folder, headless (no viewer, no dialog).

    python tools/benchmark/run_pycat_batch.py --config <config.json> --images <folder> --out <folder>

Same code path as the Batch dialog: its file selection (split-channel
primaries) and BatchWorker.run(), executed on this thread.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--images", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from qtpy.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841  (QThread signals need one)

    from pycat.batch_processor import (
        SUPPORTED_EXTENSIONS,
        BatchWorker,
        _filter_split_source_primaries,
    )
    from pycat.batch_step_registry import _STEP_MAP

    config = json.loads(args.config.read_text(encoding="utf-8"))
    files = sorted(p for p in args.images.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)
    files = _filter_split_source_primaries(files, config)
    print(f"{len(files)} primary file(s): {[f.name for f in files]}", flush=True)

    worker = BatchWorker(files, config, args.out, _STEP_MAP)
    summary = []
    worker.finished.connect(summary.append)
    worker.error.connect(lambda m: summary.append("ERROR: " + m))
    worker.progress.connect(lambda i, n, m: print(f"  [{i}/{n}] {m}", flush=True))
    worker.run()
    print("\n".join(summary))
    return 1 if any(s.startswith("ERROR") or "✗" in s for s in summary) else 0


if __name__ == "__main__":
    sys.exit(main())
