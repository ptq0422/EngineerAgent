"""Translate MinerU structured content to the existing evidence block format."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from lxml import html

PYTHON = Path(
    os.getenv(
        "ENGINEER_MINERU_PYTHON",
        Path(__file__).resolve().parents[1] / ".data/mineru-env/Scripts/python.exe",
    )
)
WORKER = Path(__file__).with_name("mineru_worker.py")


def table_rows(content):
    """Expand merged header cells, maintaining a consistent column index."""
    if "<table" not in content.lower():
        for value in content.splitlines():
            if "|" in value and not re.fullmatch(r"[:|\s-]+", value):
                yield [
                    cell.replace(r"\|", "|").strip()
                    for cell in re.split(r"(?<!\\)\|", value.strip().strip("|"))
                ]
        return
    root = html.fromstring(content)
    spans = {}
    for tr in root.xpath("//tr"):
        values = []

        def fill():
            while len(values) in spans:
                col = len(values)
                count, text = spans.pop(col)
                values.append(text)
                if count > 1:
                    spans[col] = (count - 1, text)

        for cell in tr.xpath("./td|./th"):
            fill()
            text = " ".join(cell.text_content().split())
            for _ in range(min(256, int(cell.get("colspan") or 1))):
                fill()
                height = int(cell.get("rowspan") or 1)
                if height > 1:
                    spans[len(values)] = (height - 1, text)
                values.append(text)
        fill()
        if values:
            yield values


def translate(entry, pdf):
    from .document import row

    content = (entry.get("content") or "").strip()
    kind = entry["type"]
    source = (f"第 {entry['page']} 页 · " if pdf else "") + f"块 {entry['position']}"
    if kind in {"page_number", "header", "footer"}:
        return
    for title in entry.get("captions", []):
        yield source, "caption", title, 0, None
    if kind == "table":
        found = False
        for i, cells in enumerate(table_rows(content), 1):
            found = True
            yield row(f"{source} · 表格行 {i}", cells)
        if not found and content:
            yield source, "text", content, 0, None
    elif content:
        if kind in ("paragraph_title", "doc_title", "title"):
            title = content.replace("**", "").strip()
            level = entry.get("level") or 1
            if re.match(
                r"^(?:[一二三四五六七八九十百]+、|第[一二三四五六七八九十百0-9]+章)",
                title,
            ):
                level = 1
            elif match := re.match(r"^(\d+(?:\.\d+)*)\s", title):
                level = 1 + match[1].count(".")
            yield source, "heading", title, level, None
        elif kind in ("equation", "interline_equation", "formula") or re.match(
            r"^\$\$|^\\\[|^[A-Za-zΑ-ω]\w*\s*[=≤≥]", content
        ):
            yield source, "formula", content, 0, None
        else:
            yield (
                source,
                "caption" if kind.endswith("caption") else "text",
                content,
                0,
                None,
            )
    for note in entry.get("footnotes", []):
        yield source, "text", note, 0, None


def parse(path, figures=None):
    if not PYTHON.is_file():
        raise RuntimeError("MinerU 未安装，请运行 engineer/setup-mineru.ps1")
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "MINERU_MODEL_SOURCE": "modelscope",
        "MINERU_MODEL_SMALL_BACKEND": "onnx",
        "MINERU_TELEMETRY_DISABLED": "1",
    }
    with TemporaryDirectory(prefix="engineer-mineru-") as tmp:
        result = Path(tmp) / "document.jsonl"
        with (Path(tmp) / "parse.log").open("wb") as log:
            subprocess.run(
                [str(PYTHON), "-I", str(WORKER), str(path.resolve()), str(result)],
                cwd=tmp,
                env=env,
                stdout=log,
                stderr=log,
                check=True,
                timeout=1800,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        with result.open(encoding="utf8") as stream:
            for raw in stream:
                entry = json.loads(raw)
                if figures is not None and entry.get("image_source"):
                    from .figures import capture

                    capture(entry, figures)
                yield from translate(entry, path.suffix.lower() == ".pdf")
