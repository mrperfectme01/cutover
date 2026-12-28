"""Read the source sheets: a folder of CSV files, or one Excel workbook with a sheet per table."""
import csv
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

REQUIRED = {
    "catalogue": ["sku", "name", "parent_sku", "components", "hsn", "gst_rate", "price"],
    "inventory": ["sku", "location", "qty"],
    "listings": ["channel", "sku", "title", "price"],
    "orders": ["order_id", "channel", "sku", "qty", "unit_price", "payment", "status"],
    "returns": ["return_id", "channel", "order_id", "sku", "qty", "condition", "restocked"],
}
OPTIONAL = {"catalogue": ["pack_size"], "inventory": ["unit"]}


class SourceError(Exception):
    pass


def cell_text(cell):
    """Excel stores 6109 as a number and 5% as 0.05. Give the text a person sees in the sheet."""
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "%" in (cell.number_format or ""):
            value = round(value * 100, 4)
        return str(int(value)) if value == int(value) else str(value)
    return str(value).strip()


def table(entity, lines):
    """lines: lists of text. The header is the first row that has every column, so titles and blank rows above it are
    skipped. Row numbers still count from the top of the sheet, so a reviewer can find the row."""
    headers = [[h.strip().lower() for h in line] for line in lines]
    gaps = [[c for c in REQUIRED[entity] if c not in h] for h in headers]
    if [] not in gaps:
        raise SourceError(f"{entity}: missing column {', '.join(min(gaps, key=len, default=REQUIRED[entity]))}")
    top = gaps.index([])
    header, rows = headers[top], []
    for number, line in enumerate(lines[top + 1:], start=top + 2):
        if any(line):
            row = dict.fromkeys(OPTIONAL.get(entity, []), "") | dict.fromkeys(header, "") | dict(zip(header, line))
            if "channel" in row:
                row["channel"] = row["channel"].lower()
            rows.append(row | {"row": number})
    return rows


def exported_at(path):
    """Best guess at when the sheets were taken: when the oldest file was saved."""
    path = Path(path)
    return min(f.stat().st_mtime for f in ([path] if path.is_file() else path.glob("*.csv")))


def read_sources(path):
    path, src = Path(path), {}
    if path.is_file():
        try:
            book = load_workbook(path, data_only=True)
        except Exception as e:  # openpyxl raises many types for a damaged file
            raise SourceError(f"Could not read this as an Excel workbook ({type(e).__name__})")
        sheets = {s.title.strip().lower(): s for s in book.worksheets}
    for entity in REQUIRED:
        if path.is_file():
            lines = [[cell_text(c) for c in row] for row in sheets[entity].iter_rows()] if entity in sheets else None
        elif (path / f"{entity}.csv").exists():
            with open(path / f"{entity}.csv", newline="", encoding="utf-8-sig") as f:
                lines = [[c.strip() for c in line] for line in csv.reader(f)]
        else:
            lines = None
        if lines is None and entity != "returns":
            raise SourceError(f"No {entity} sheet found")
        src[entity] = table(entity, lines) if lines else []
    return src
