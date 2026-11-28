"""Read a roster file into rows of text (SPEC-19 R19-2).

Every cell comes back as the text that is in the file, never as a computed value:

- CSV cells are text by definition.
- XLSX is opened with `data_only=False`, so a formula cell holds its formula (`=HYPERLINK(...)`),
  never a cached or evaluated result; dates stored as numbers come back as ISO text.

The file already passed the scan (type allow-list, size and archive limits), so this is only a
reader; it still bounds rows and columns so one large sheet cannot hold a worker.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, time

MAX_ROWS = 5_000
MAX_COLUMNS = 40
MAX_CELL_CHARS = 1_000

CSV_TYPES = frozenset({"text/csv"})
XLSX_TYPES = frozenset({"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})


class RosterReadError(ValueError):
    """The file cannot be read as a roster (wrong type, no header, too large)."""


def roster_kind(true_type: str | None, filename: str) -> str | None:
    """`csv` or `xlsx` when the file is a roster spreadsheet, else None."""
    name = filename.lower()
    if true_type in CSV_TYPES or (true_type in (None, "text/plain") and name.endswith(".csv")):
        return "csv"
    if true_type in XLSX_TYPES:
        return "xlsx"
    return None


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _bounded(rows: list[list[str]]) -> list[list[str]]:
    if len(rows) > MAX_ROWS + 1:
        raise RosterReadError(f"the roster has more than {MAX_ROWS} rows")
    out: list[list[str]] = []
    for row in rows:
        cells = [c.strip()[:MAX_CELL_CHARS] for c in row[:MAX_COLUMNS]]
        while cells and not cells[-1]:
            cells.pop()  # a spreadsheet pads rows to its widest column
        out.append(cells)
    while out and not any(out[-1]):
        out.pop()
    if not out:
        raise RosterReadError("the roster is empty")
    return out


def read_csv(data: bytes) -> list[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(
            text[:65_536], delimiters=",;\t"
        )
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows: list[list[str]] = []
    for row in reader:
        rows.append(row)
        if len(rows) > MAX_ROWS + 1:
            raise RosterReadError(f"the roster has more than {MAX_ROWS} rows")
    return _bounded(rows)


def read_xlsx(data: bytes) -> list[list[str]]:
    from openpyxl import load_workbook

    try:
        # data_only=False: formulas stay as their text; nothing is ever evaluated (R19-2).
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception as error:  # openpyxl raises many kinds for a broken file
        raise RosterReadError(f"the spreadsheet cannot be opened: {type(error).__name__}") from None
    try:
        sheet = book.worksheets[0] if book.worksheets else None
        if sheet is None:
            raise RosterReadError("the spreadsheet has no sheets")
        rows: list[list[str]] = []
        for values in sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS):
            rows.append([_cell_text(v) for v in values])
            if len(rows) > MAX_ROWS + 1:
                raise RosterReadError(f"the roster has more than {MAX_ROWS} rows")
        return _bounded(rows)
    finally:
        book.close()


def read_roster(data: bytes, kind: str) -> list[list[str]]:
    """The header row followed by every data row, each a list of cell texts."""
    if kind == "csv":
        return read_csv(data)
    if kind == "xlsx":
        return read_xlsx(data)
    raise RosterReadError(f"not a roster file type: {kind}")
