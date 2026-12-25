"""Read-only Office text shared by the workspace, attachments and document index."""

from contextlib import ExitStack, closing
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.table import Table
from openpyxl import load_workbook


OFFICE_SUFFIXES = {".docx", ".xlsx"}
OFFICE_FILE_LIMIT = 20_000_000
PAGE_SIZE = 12_000


def validate_office_archive(path: Path):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 4000 or sum(entry.file_size for entry in entries) > 100_000_000:
            raise ValueError("Office 文件超过解压上限")


def _word_lines(path):
    heading = "正文"
    for block in Document(path).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                yield heading, " | ".join(cell.text for cell in row.cells)
        elif block.style and block.style.name.startswith("Heading") and block.text.strip():
            heading = block.text.strip()
            yield heading, None
        else:
            yield heading, block.text


def _excel_lines(path, cell_addresses, show_formulas):
    with ExitStack() as stack:
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        stack.callback(book.close)
        # Cached results remain authoritative. Use the expression only when Excel
        # has not saved a result, and never expose it as a numeric parameter.
        if show_formulas:
            formulas = load_workbook(path, read_only=True, data_only=False, keep_links=False)
            stack.callback(formulas.close)
        for sheet in book.worksheets:
            yield sheet.title, None
            # Ignore stale dimensions and avoid padding every row to the widest column.
            sheet.reset_dimensions()
            if show_formulas:
                original = formulas[sheet.title]
                original.reset_dimensions()
                formula_rows = original.iter_rows()
            for row in sheet.iter_rows():
                raw = next(formula_rows) if show_formulas else None
                values = []
                for index, cell in enumerate(row):
                    value = cell.value
                    if value is None and raw and raw[index].data_type == "f":
                        expression = raw[index].value
                        value = f"公式（无缓存值）{getattr(expression, 'text', expression)}"
                    if value is not None:
                        values.append(f"{cell.coordinate}={value}" if cell_addresses else str(value))
                if values:
                    yield sheet.title, " | ".join(values)


def office_lines(path, *, cell_addresses=False, show_formulas=False):
    """A None line marks a new heading or worksheet, including repeated titles."""
    if path.suffix.lower() == ".docx":
        yield from _word_lines(path)
    else:
        yield from _excel_lines(path, cell_addresses, show_formulas)


def read_office_blocks(path, offset=0, limit=PAGE_SIZE):
    """Read a bounded character range, preferring complete rows and paragraphs."""
    if not path.is_file():
        raise ValueError("请选择工作区内已有的 DOCX 或 XLSX 文件。")
    if path.stat().st_size > OFFICE_FILE_LIMIT:
        raise ValueError("工作区 DOCX 和 XLSX 文件上限为 20 MB。")
    try:
        validate_office_archive(path)
        with closing(office_lines(path, cell_addresses=True, show_formulas=True)) as lines:
            return _page(lines, offset, limit)
    except Exception as exc:
        raise ValueError("无法读取 Office 文件，请检查是否加密、损坏、格式不符或超过解压上限。") from exc


def _page(lines, offset, limit):
    parts = []
    position = 0
    next_offset = None
    for label, line in lines:
        if line is None:
            line = f"[{label}]"
        elif not line.strip():
            continue
        elif not position:
            line = f"[{label}]\n{line}"
        line += "\n"
        start = position
        position += len(line)
        if position <= offset:
            continue
        if position > offset + limit:
            if parts:
                next_offset = start
            else:
                parts.append((label, line[offset - start:offset - start + limit]))
                next_offset = offset + limit
            break
        parts.append((label, line[max(0, offset - start):]))
    return parts, next_offset


def read_office_page(path, offset):
    parts, next_offset = read_office_blocks(path, offset)
    if not parts and not offset:
        raise ValueError("文件中没有可读取的正文或单元格。DOCX 插图可用 inspect_workspace_images 识读。")
    return {"content": "".join(text for _, text in parts),
            "section": parts[0][0] if parts else None, "next_offset": next_offset}
