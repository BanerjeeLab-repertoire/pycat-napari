"""benchmark.xlsx + csv/<sheet>.csv writer.

Tidy long sheets, no formatting. Deterministic: rows are sorted by the caller,
the workbook's document properties and every zip entry carry a fixed date, so
two runs on unchanged input differ only in run_metadata's timestamp.
"""
from __future__ import annotations

import datetime as _dt
import math
import zipfile
from pathlib import Path

import pandas as pd

XLSX_MAX_ROWS = 1_048_575          # data rows (one header row)
_FIXED = _dt.datetime(2000, 1, 1)


def _cell(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if hasattr(v, "item"):          # numpy scalar
        v = v.item()
        if isinstance(v, float) and math.isnan(v):
            return None
    return v


def write_csvs(sheets: dict, out: Path):
    d = out / "csv"
    d.mkdir(parents=True, exist_ok=True)
    for name, df in sheets.items():
        df.to_csv(d / f"{name}.csv", index=False, lineterminator="\n")


def write_xlsx(sheets: dict, path: Path):
    """Returns {sheet: n_rows_dropped_from_xlsx} (CSV mirror is complete regardless)."""
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    wb.properties.created = _FIXED
    wb.properties.modified = _FIXED
    wb.properties.creator = "tools/benchmark/evaluate.py"
    truncated = {}
    for name, df in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(list(df.columns))
        n = len(df)
        if n > XLSX_MAX_ROWS:
            truncated[name] = n - XLSX_MAX_ROWS
            df = df.iloc[:XLSX_MAX_ROWS]
        for row in df.itertuples(index=False, name=None):
            ws.append([_cell(v) for v in row])
    tmp = path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    _normalise_zip(tmp, path)
    tmp.unlink()
    return truncated


def _normalise_zip(src: Path, dst: Path):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in sorted(zin.infolist(), key=lambda i: i.filename):
            data = zin.read(info.filename)
            if info.filename == "docProps/core.xml":
                data = _strip_core_dates(data)
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, data)


def _strip_core_dates(xml: bytes) -> bytes:
    import re
    return re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:)",
                  rb"\g<1>2000-01-01T00:00:00Z\g<2>", xml)


def read_sheets(xlsx: Path) -> dict:
    """Read the spreadsheet back: CSV mirror when present (authoritative), else the xlsx."""
    d = Path(xlsx).parent / "csv"
    if d.is_dir():
        return {p.stem: pd.read_csv(p, low_memory=False) for p in sorted(d.glob("*.csv"))}
    return pd.read_excel(xlsx, sheet_name=None)
