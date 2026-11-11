"""Benchmark evaluation: data folder -> benchmark.xlsx (+ CSV mirror).

Spec: docs/audits/PyCAT_Benchmark_Spreadsheet_Spec.md

  --inventory-only   Phase 0: inventory.csv + summary, then exit
  --reproduce-only   Phase 0.5: reproduce Meet's CMs and FN/FP fractions, then exit
  (default)          full run -> benchmark.xlsx + csv/<sheet>.csv

The data folder is opened read-only and nothing is ever written under it;
run with PYTHONDONTWRITEBYTECODE=1 from the repo.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inventory  # noqa: E402
import loaders  # noqa: E402
import reproduction  # noqa: E402


def run_reproduction(data: Path, cells=None):
    cells = cells if cells is not None else loaders.load_biological(data)
    rows = reproduction.reproduction_rows(cells, data)
    checked = [r for r in rows if r["within_tolerance"] is not None]
    failed = [r for r in checked if not r["within_tolerance"]]
    return cells, rows, checked, failed


def print_reproduction(rows, checked, failed):
    print(f"reproduction: {len(rows)} rows, {len(checked)} with a Meet value, {len(failed)} outside tolerance")
    for r in failed[:40]:
        print(f"  FAIL {r['metric']:<18} {r['class']:<16} ref={r['reference']:<9} {r['source']:<12} "
              f"ours={r['value_ours']:.4f} meet={r['value_meet']:.4f} diff={r['abs_diff']:.4f}  {r['value_meet_source']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--inventory-only", action="store_true")
    ap.add_argument("--reproduce-only", action="store_true")
    ap.add_argument("--dataset", default="new_2026-10-24")
    ap.add_argument("--pixel-size-um", type=float, default=None,
                    help="override; never defaulted. Omitted -> taken from file metadata, else NaN")
    ap.add_argument("--classes", default="small,irregular,large")
    ap.add_argument("--append", action="store_true")
    ap.add_argument("--synthetic", type=Path, default=None,
                    help="synthetic set from tools/benchmark/synthetic.py; fills the synthetic sheets")
    ap.add_argument("--synthetic-dataset", default="synthetic_2026-11-03")
    ap.add_argument("--synthetic-pixel-size-um", type=float, default=None,
                    help="required with --synthetic: the generated TIFFs carry no pixel size")
    args = ap.parse_args(argv)

    data, out = args.data.resolve(), args.out.resolve()
    if out == data or data in out.parents:
        ap.error("--out must not be inside the data folder (it is read-only)")
    if args.synthetic is not None and args.synthetic_pixel_size_um is None:
        ap.error("--synthetic needs --synthetic-pixel-size-um (never defaulted)")

    if args.inventory_only:
        rows = inventory.build_inventory(data)
        inventory.write_csv(rows, out / "inventory.csv", inventory.INVENTORY_COLUMNS)
        summary = inventory.summarize(rows)
        (out / "inventory_summary.txt").write_text(summary + "\n", encoding="utf-8")
        print(summary)
        print(f"\nwrote {out / 'inventory.csv'}")
        return 0

    if args.reproduce_only:
        cells, rows, checked, failed = run_reproduction(data)
        inventory.write_csv(rows, out / "reproduction.csv", list(rows[0]))
        for c in cells:
            for src, ev, detail in c.log:
                print(f"  log {c.cls} {c.cell_id} {src}: {ev} {detail}")
        print_reproduction(rows, checked, failed)
        return 1 if failed else 0

    import pipeline
    return pipeline.full_run(args, data, out)


if __name__ == "__main__":
    sys.exit(main())
