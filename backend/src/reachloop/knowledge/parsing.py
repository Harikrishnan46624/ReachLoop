"""Turn an uploaded document into titled sections of plain text.

PDF pages, Word headings, spreadsheet sheets and Markdown headings each start a section, so a
chunk never mixes two topics and every passage can say where it came from.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from reachloop.domain.text import strip_nul

MAX_SECTION_TITLE = 300


@dataclass(frozen=True)
class Section:
    title: str
    text: str


class DocumentError(ValueError):
    """The file cannot be read as the kind of document its name says."""


SUPPORTED = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md"}


def parse_document(filename: str, data: bytes) -> list[Section]:
    suffix = PurePosixPath(filename.lower()).suffix
    if suffix not in SUPPORTED:
        raise DocumentError(f"unsupported file type {suffix or '(none)'}; use one of {sorted(SUPPORTED)}")
    try:
        match suffix:
            case ".pdf":
                sections = _pdf(data)
            case ".docx":
                sections = _docx(data)
            case ".xlsx":
                sections = _xlsx(data)
            case ".csv":
                sections = [_table_section(filename, list(csv.reader(io.StringIO(_text(data)))))]
            case _:
                sections = _markdown(_text(data), default_title=PurePosixPath(filename).stem)
    except DocumentError:
        raise
    except Exception as exc:  # parsers raise many types for damaged files
        raise DocumentError(f"the {suffix} file could not be read: {type(exc).__name__}") from exc
    sections = [
        Section(_clean(s.title)[:MAX_SECTION_TITLE] or "Document", _clean_block(s.text))
        for s in sections
        if s.text.strip()
    ]
    if not sections:
        raise DocumentError("the document has no text; scanned PDFs need OCR before upload")
    return sections


def _text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise DocumentError("text files must be UTF-8")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", strip_nul(text)).strip()


def _clean_block(text: str) -> str:
    text = strip_nul(text)
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _pdf(data: bytes) -> list[Section]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return [
        Section(f"Page {number}", page.extract_text() or "") for number, page in enumerate(reader.pages, 1)
    ]


def _docx(data: bytes) -> list[Section]:
    from docx import Document

    document = Document(io.BytesIO(data))
    sections: list[Section] = []
    title, lines = "Introduction", []
    for paragraph in document.paragraphs:
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        if style.lower().startswith(("heading", "title")) and paragraph.text.strip():
            if lines:
                sections.append(Section(title, "\n".join(lines)))
            title, lines = paragraph.text.strip(), []
        elif paragraph.text.strip():
            lines.append(paragraph.text)
    if lines:
        sections.append(Section(title, "\n".join(lines)))
    for number, table in enumerate(document.tables, 1):
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        sections.append(_table_section(f"Table {number}", rows))
    return sections


def _xlsx(data: bytes) -> list[Section]:
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [
            _table_section(sheet.title, [list(row) for row in sheet.iter_rows(values_only=True)])
            for sheet in workbook.worksheets
        ]
    finally:
        workbook.close()


def _table_section(title: str, rows: list[list[object]]) -> Section:
    """One line per row, each cell labelled with its column header: "Grade: 6; Fee: 85,000"."""
    rows = [[("" if cell is None else str(cell)).strip() for cell in row] for row in rows]
    rows = [row for row in rows if any(row)]
    if not rows:
        return Section(title, "")
    headers, body = rows[0], rows[1:]
    if not body:
        return Section(title, " | ".join(headers))
    lines = []
    for row in body:
        cells = [
            f"{headers[i] or f'Column {i + 1}'}: {value}" if i < len(headers) else value
            for i, value in enumerate(row)
            if value
        ]
        lines.append("; ".join(cells))
    return Section(title, "\n".join(lines))


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _markdown(text: str, *, default_title: str) -> list[Section]:
    sections: list[Section] = []
    title, lines = default_title, []
    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            if any(part.strip() for part in lines):
                sections.append(Section(title, "\n".join(lines)))
            title, lines = match.group(2), []
        else:
            lines.append(line)
    if any(part.strip() for part in lines):
        sections.append(Section(title, "\n".join(lines)))
    return sections
