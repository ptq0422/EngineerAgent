"""Shared semantic index for the workbench's standards and design references."""

import asyncio
import hashlib
import json
import logging
import math
import os
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from zipfile import ZipFile

import pdfplumber
from docx import Document
from docx.table import Table
from openpyxl import load_workbook
from starlette.exceptions import HTTPException

from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.retrieval.embedding.openai_embedding import OpenAIEmbedding

BASE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("ENGINEER_STANDARDS_ROOT", BASE / ".data" / "standards")).resolve()
INDEX = BASE / ".data" / "standards-index.json"
MODEL = "text-embedding-v2"
URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
DIMENSIONS = 1536
FORMATS = {".md", ".txt", ".docx", ".pdf", ".xlsx", ".csv", ".tsv", ".json", ".xml", ".log", ".rst"}
LibraryKind = Literal["standards", "design", "all", "cad", "wps"]
# Keep existing files and their indexed vectors accessible in the new libraries.
LIBRARY_FOLDERS = {"standards": ("standards", "cad"), "design": ("design", "wps")}
LEGACY_LIBRARY = {"cad": "standards", "wps": "design"}
_lock = asyncio.Lock()
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def embedder():
    key = os.environ.get("DASHSCOPE_API_KEY")
    if not key:
        raise HTTPException(503, "百炼 Embedding 缺少服务端密钥。")
    return OpenAIEmbedding(
        EmbeddingConfig(model_name=MODEL, base_url=URL, api_key=key),
        timeout=15, max_retries=1, max_batch_size=12, max_concurrent=2,
    )


def sections(path: Path, *, cell_addresses=False):
    if path.suffix.lower() == ".pdf":
        with pdfplumber.open(path) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                yield f"第 {number} 页", page.extract_text() or ""
    elif path.suffix.lower() == ".docx":
        document = Document(path)
        paragraphs = []
        heading = "正文"
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                paragraphs.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            elif block.style and block.style.name.startswith("Heading") and block.text.strip():
                if paragraphs:
                    yield heading, "\n".join(paragraphs)
                heading, paragraphs = block.text.strip(), []
            else:
                paragraphs.append(block.text)
        yield heading, "\n".join(paragraphs)
    elif path.suffix.lower() == ".xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in workbook.worksheets:
                if cell_addresses:
                    rows = (" | ".join(f"{cell.coordinate}={cell.value}" for cell in row if cell.value is not None)
                            for row in sheet.iter_rows())
                else:
                    rows = (" | ".join(str(value) for value in row if value is not None)
                            for row in sheet.iter_rows(values_only=True))
                yield sheet.title, "\n".join(row for row in rows if row.strip())
        finally:
            workbook.close()
    else:
        yield "正文", path.read_text(encoding="utf-8-sig")


def validate_office_archive(path: Path):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 4000 or sum(entry.file_size for entry in entries) > 100_000_000:
            raise ValueError("Office 文件超过解压上限")


def file_chunks(path: Path, *, cell_addresses=False):
    if path.suffix.lower() in {".docx", ".xlsx"}:
        validate_office_archive(path)
    chunks = []
    for label, text in sections(path, cell_addresses=cell_addresses):
        text = text.strip()
        for start in range(0, len(text), 550):
            chunk = text[max(0, start - 65):start + 550].strip()
            if chunk:
                chunks.append({"section": label, "text": chunk})
            if len(chunks) > 180:
                raise ValueError("文件超过索引片段上限")
    return chunks


def read_cache():
    if not INDEX.exists():
        return {}
    try:
        data = json.loads(INDEX.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    if data.get("version") != [MODEL, URL, DIMENSIONS, 1] or data.get("root") != str(ROOT):
        return {}
    return data["files"]


def write_cache(files):
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=INDEX.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump({"version": [MODEL, URL, DIMENSIONS, 1], "root": str(ROOT), "files": files}, stream,
                      ensure_ascii=False, separators=(",", ":"))
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(INDEX)
    finally:
        temporary.unlink(missing_ok=True)


def normalize(vector):
    length = math.sqrt(sum(value * value for value in vector))
    if len(vector) != DIMENSIONS or not math.isfinite(length) or length == 0:
        raise ValueError("Embedding 向量维度或数值异常")
    return [value / length for value in vector]


async def embed(texts):
    try:
        vectors = await embedder().embed_documents(texts)
        if len(vectors) != len(texts):
            raise ValueError("Embedding 返回数量不匹配")
        return [normalize(vector) for vector in vectors]
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Library embedding failed (%s)", type(exc).__name__)
        raise HTTPException(502, "百炼 text-embedding-v2 调用失败，资料库正文检索暂不可用。") from exc


def library_files(kind):
    names = set()
    for category in LIBRARY_FOLDERS[kind]:
        directory = ROOT / category
        for path in sorted(directory.iterdir()) if directory.is_dir() else ():
            name = path.name.casefold()
            if (name in names or path.suffix.lower() not in FORMATS or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 20_000_000):
                continue
            names.add(name)
            yield category, path


async def search(query: str, kind: LibraryKind):
    kind = LEGACY_LIBRARY.get(kind, kind)
    async with _lock:
        previous = await asyncio.to_thread(read_cache)
        updated = dict(previous)
        selected = []
        skipped = []
        for library in (LIBRARY_FOLDERS if kind == "all" else (kind,)):
            prefixes = tuple(folder + "/" for folder in LIBRARY_FOLDERS[library])
            updated = {key: value for key, value in updated.items() if not key.startswith(prefixes)}
            for category, path in await asyncio.to_thread(lambda: list(library_files(library))):
                key = f"{category}/{path.name}"
                digest = hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest()
                entry = previous.get(key)
                if not entry or entry["hash"] != digest:
                    try:
                        chunks = await asyncio.to_thread(file_chunks, path)
                    except Exception as exc:
                        logger.warning("Could not extract %s (%s)", path.name, type(exc).__name__)
                        chunks = []
                    vectors = await embed([f"{path.stem}\n{chunk['section']}\n{chunk['text']}" for chunk in chunks]) if chunks else []
                    entry = {"hash": digest, "chunks": [
                        {**chunk, "vector": vector} for chunk, vector in zip(chunks, vectors, strict=True)
                    ]}
                updated[key] = entry
                if not entry["chunks"]:
                    skipped.append(path.name)
                selected.extend((library, path.name, chunk) for chunk in entry["chunks"])
        if updated != previous:
            await asyncio.to_thread(write_cache, updated)
    if not selected:
        return {"hits": [], "skipped": skipped}
    query_vector, = await embed([query.strip()])
    scored = sorted(
        ((sum(a * b for a, b in zip(query_vector, chunk["vector"], strict=True)), category, name, chunk)
         for category, name, chunk in selected),
        key=lambda row: row[0], reverse=True,
    )
    return {"hits": [
        {"kind": category, "name": name, "section": chunk["section"], "text": chunk["text"]}
        for _, category, name, chunk in scored[:5]
    ], "skipped": skipped}
