"""Read CSV and Excel uploads into a header list and rows."""

from __future__ import annotations

import codecs
import csv
import io
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from openpyxl import load_workbook

from reachloop.domain.text import strip_nul

SUPPORTED_EXTENSIONS = (".csv", ".xlsx", ".xlsm")


class ImportFileError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Sheet:
    headers: list[str]
    rows: list[dict[str, Any]]
    row_numbers: list[int]  # 1-based line or row number of each data row in the source file


def extension_of(filename: str) -> str:
    return PurePath(filename).suffix.lower()


def read_sheet(data: bytes, filename: str, *, max_rows: int) -> Sheet:
    ext = extension_of(filename)
    if ext == ".csv":
        raw_rows = _csv_rows(data)
    elif ext in (".xlsx", ".xlsm"):
        raw_rows = _excel_rows(data, max_rows=max_rows)
    elif ext == ".xls":
        raise ImportFileError(
            "unsupported_format", "Old .xls files are not supported; save as .xlsx or .csv."
        )
    else:
        raise ImportFileError("unsupported_format", "Upload a .csv or .xlsx file.")
    return _to_sheet(raw_rows, max_rows=max_rows)


def _decode(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel on Windows saves CSV in the ANSI code page.
        return data.decode("cp1252", errors="replace")


def _csv_rows(data: bytes) -> list[tuple[int, list[Any]]]:
    text = _decode(data)
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text, newline=""), dialect)
    try:
        return [(reader.line_num, row) for row in reader]
    except csv.Error as exc:
        raise ImportFileError("unreadable", f"The CSV file could not be read: {exc}") from exc


def _excel_rows(data: bytes, *, max_rows: int) -> list[tuple[int, list[Any]]]:
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            sheet = next((ws for ws in workbook.worksheets if ws.sheet_state == "visible"), None)
            if sheet is None:
                raise ImportFileError("empty", "The workbook has no visible sheet.")
            rows: list[tuple[int, list[Any]]] = []
            for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if all(_blank(v) for v in row):
                    continue
                if len(rows) > max_rows:  # the header and max_rows rows are already held
                    # Stop here: a small file can expand into millions of rows.
                    raise ImportFileError(
                        "too_many_rows", f"The file has more than {max_rows} rows, the limit."
                    )
                rows.append((number, list(row)))
            return rows
        finally:
            workbook.close()
    except ImportFileError:
        raise
    except Exception as exc:  # openpyxl and its XML parsers raise many types for damaged files
        raise ImportFileError("unreadable", "The Excel file could not be opened.") from exc


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _header_names(cells: list[Any]) -> list[str]:
    names: list[str] = []
    seen: dict[str, int] = {}
    for index, cell in enumerate(cells, start=1):
        name = " ".join(str(cell).split()) if not _blank(cell) else f"Column {index}"
        count = seen.get(name.casefold(), 0) + 1
        seen[name.casefold()] = count
        names.append(name if count == 1 else f"{name} ({count})")
    return names


def _to_sheet(raw_rows: list[tuple[int, list[Any]]], *, max_rows: int) -> Sheet:
    raw_rows = [(n, [strip_nul(v) for v in row]) for n, row in raw_rows]
    non_empty = [(n, row) for n, row in raw_rows if any(not _blank(v) for v in row)]
    if not non_empty:
        raise ImportFileError("empty", "The file has no rows.")
    _, header_cells = non_empty[0]
    while header_cells and _blank(header_cells[-1]):
        header_cells = header_cells[:-1]
    headers = _header_names(header_cells)
    data_rows = non_empty[1:]
    if not data_rows:
        raise ImportFileError("empty", "The file has a header row but no contacts.")
    if len(data_rows) > max_rows:
        raise ImportFileError(
            "too_many_rows", f"The file has {len(data_rows)} rows; the limit is {max_rows}."
        )
    rows: list[dict[str, Any]] = []
    numbers: list[int] = []
    width = len(headers)
    for number, cells in data_rows:
        padded = (list(cells) + [None] * width)[:width]
        rows.append(
            {h: (v.strip() if isinstance(v, str) else v) for h, v in zip(headers, padded, strict=True)}
        )
        numbers.append(number)
    return Sheet(headers=headers, rows=rows, row_numbers=numbers)
