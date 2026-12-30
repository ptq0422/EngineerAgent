"""Stream source-addressed blocks without evaluating imported expressions."""

import csv
import json
import re
from contextlib import closing

import pdfplumber
from docx import Document
from docx.table import Table
from openpyxl import load_workbook

from office_documents import OFFICE_SUFFIXES, validate_office_archive
from .ontology import Assembly


def line(source, text, depth=0):
    stripped = text.strip()
    if not stripped:
        return
    if match := re.match(r"^(#{1,6})\s+", stripped):
        depth = len(match[1])
    elif not depth and len(stripped) <= 120:
        if match := re.match(r"^第[一二三四五六七八九十百零〇\d]+([章节篇])", stripped):
            depth = 2 if match[1] == "节" else 1
        elif match := re.match(r"^(\d+(?:\.\d+){1,6})\s+[^\d]", stripped):
            depth = 1 + match[1].count(".")
    kind = "text"
    if depth:
        kind = "heading"
    elif stripped.startswith("|") and stripped.endswith("|"):
        yield row(source, stripped[1:-1].split("|"))
        return
    elif re.match(r"^(?:\$\$|\\\[|[A-Za-zΑ-ω][\w()]*\s*[=≤≥])", stripped):
        kind = "formula"
    elif re.match(r"^(?:图|表)\s*\d|^!\[", stripped):
        kind = "caption"
    yield source, kind, text, depth, None


def row(source, cells):
    values = [str(v).strip() if v is not None else "" for v in cells]
    return source, "table", " | ".join(values), 0, values


def raw_blocks(path):
    ext = path.suffix.lower()
    if ext in OFFICE_SUFFIXES:
        validate_office_archive(path)
    if ext == ".pdf":
        with pdfplumber.open(path) as pdf:
            from .ocr import pages

            for n, page, text, ocr in pages(pdf, path):
                source = f"第 {n} 页"
                try:
                    if ocr:
                        source += " · OCR"
                    if not text.strip():
                        yield (
                            source,
                            "warning",
                            "文字层异常且本机 OCR 未读出文字，请核对原件"
                            if ocr
                            else "未提取到文字，可能是扫描页或空白页",
                            0,
                            None,
                        )
                    for i, value in enumerate(text.splitlines(), 1):
                        yield from line(f"{source} · 行 {i}", value)
                    if not ocr and (page.lines or page.rects):
                        for t, table in enumerate(page.extract_tables(), 1):
                            for i, cells in enumerate(table, 1):
                                yield row(f"{source} · 表 {t} 行 {i}", cells)
                finally:
                    page.close()
    elif ext == ".docx":
        for i, obj in enumerate(Document(path).iter_inner_content(), 1):
            if isinstance(obj, Table):
                for n, item in enumerate(obj.rows, 1):
                    yield row(
                        f"块 {i} · 表格行 {n}", [cell.text for cell in item.cells]
                    )
            else:
                style = obj.style.name if obj.style else ""
                match = re.match(r"(?:Heading|标题)\s*(\d+)", style)
                yield from line(f"块 {i}", obj.text, int(match[1]) if match else 0)
    elif ext == ".xlsx":
        with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
            for sheet in book.worksheets:
                yield sheet.title, "heading", sheet.title, 1, None
                sheet.reset_dimensions()
                for i, cells in enumerate(sheet.iter_rows(), 1):
                    if any(c.value is not None for c in cells):
                        yield row(f"{sheet.title} · 行 {i}", [c.value for c in cells])
                    for c in cells:
                        if c.data_type == "f":
                            yield (
                                f"{sheet.title}!{c.coordinate}",
                                "formula",
                                str(c.value),
                                0,
                                None,
                            )
    elif ext in {".csv", ".tsv"}:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, delimiter="," if ext == ".csv" else "\t")
            for cells in reader:
                if cells:
                    yield row(f"行 {reader.line_num}", cells)
    else:
        if ext == ".json":
            data = json.loads(path.read_text("utf-8-sig"))
            if (
                isinstance(data, dict)
                and data.get("schema_version") == "engineering-assembly/1"
            ):
                yield from Assembly.model_validate(data).records()
                return
        with path.open(encoding="utf-8-sig") as stream:
            for i, value in enumerate(stream, 1):
                value = value.rstrip("\r\n")
                if len(value) <= 16000:
                    yield from line(f"行 {i}", value)
                else:
                    for offset in range(0, len(value), 16000):
                        yield (
                            f"行 {i} · 字符 {offset + 1}",
                            "text",
                            value[offset : offset + 16000],
                            0,
                            None,
                        )


def records(path, state, figures=None):
    if state is not None and path.suffix.lower() in {".pdf", ".docx", ".xlsx"}:
        from .mineru_adapter import parse

        if path.suffix.lower() in OFFICE_SUFFIXES:
            validate_office_archive(path)
        try:
            rows = list(parse(path, figures))
            if not rows:
                raise ValueError("未检测到内容")
        except Exception as exc:
            if figures is not None:
                figures.clear()
            state["engine"] = "原生解析"
            state["fallback"] = (
                f"MinerU 未完成（{type(exc).__name__}），已回退到原生解析。"
            )
        else:
            state["engine"] = "MinerU 4.5.6"
            if path.suffix.lower() != ".xlsx":
                yield from rows
                return
            formulas = {}
            for item in raw_blocks(path):
                if item[1] == "formula":
                    formulas.setdefault(item[0].rsplit("!", 1)[0], []).append(item)
            sheet = None
            for item in rows:
                if item[1] == "heading":
                    yield from formulas.pop(sheet, [])
                    sheet = item[2]
                yield ((f"{sheet} · " + item[0]) if sheet else item[0], *item[1:])
            yield from formulas.pop(sheet, [])
            for missing, items in formulas.items():
                yield missing, "heading", missing, 1, None
                yield from items
            return
    yield from raw_blocks(path)


def blocks(path, state=None, figures=None):
    parents = []
    for index, (source, kind, text, depth, cells) in enumerate(records(path, state, figures), 1):
        if depth:
            while parents and parents[-1][0] >= depth:
                parents.pop()
        parent = parents[-1][1] if parents else None
        yield (
            index,
            parent,
            depth,
            kind,
            source,
            text,
            json.dumps(cells, ensure_ascii=False) if cells else None,
        )
        if depth:
            parents.append((depth, index))
