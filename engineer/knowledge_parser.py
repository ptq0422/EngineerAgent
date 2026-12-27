"""Preserve file and section provenance when indexing with openJiuwen."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pdfplumber
from openjiuwen.core.retrieval.common.document import Document
from openjiuwen.core.retrieval.indexing.processor.chunker.chunking import TextChunker
from openjiuwen.core.retrieval.indexing.processor.chunker.hybrid_chunker import (
    HybridChunker,
)
from openjiuwen.core.retrieval.indexing.processor.parser.base import Parser

from office_documents import OFFICE_SUFFIXES, office_lines, validate_office_archive


def sections(path: Path, *, cell_addresses=False):
    if path.suffix.lower() == ".pdf":
        with pdfplumber.open(path) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                yield f"第 {number} 页", page.extract_text() or ""
    elif path.suffix.lower() in OFFICE_SUFFIXES:
        paragraphs = []
        heading = None
        for label, line in office_lines(path, cell_addresses=cell_addresses):
            if line is None:
                if heading is not None:
                    yield heading, "\n".join(paragraphs)
                paragraphs = []
            else:
                paragraphs.append(line)
            heading = label
        if heading is not None:
            yield heading, "\n".join(paragraphs)
    else:
        yield "正文", path.read_text(encoding="utf-8-sig")


def file_chunks(path: Path, *, cell_addresses=False):
    if path.suffix.lower() in OFFICE_SUFFIXES:
        validate_office_archive(path)
    chunks = []
    for label, text in sections(path, cell_addresses=cell_addresses):
        text = text.strip()
        for start in range(0, len(text), 550):
            chunk = text[max(0, start - 65) : start + 550].strip()
            if chunk:
                chunks.append({"section": label, "text": chunk})
            if len(chunks) > 180:
                raise ValueError("文件超过索引片段上限")
    return chunks


class SectionParser(Parser):
    """Read bounded batches of IR blocks with stable source labels."""

    @staticmethod
    def batch(path, doc_id, start, size=64):
        from engineering_kg.store import LOCK, cache_file, current

        documents = []
        previous = None
        with LOCK, closing(sqlite3.connect(cache_file(path))) as db:
            if current(cache_file(path)).get("status") != "ready":
                raise RuntimeError("文档正在重新解析")
            rows = db.execute(
                """
                SELECT b.id,b.kind,b.source,b.text,h.text FROM blocks b
                LEFT JOIN blocks h ON h.id=b.parent WHERE b.id BETWEEN ? AND ?
                ORDER BY b.id""",
                (start, start + size - 1),
            )
            for index, kind, source, text, heading in rows:
                if kind == "warning" or not text.strip():
                    continue
                group = (
                    heading,
                    source.split(" · ")[0] if path.suffix.lower() == ".pdf" else "",
                )
                if (
                    kind == "text"
                    and documents
                    and previous == group
                    and len(documents[-1].text) + len(text) < 550
                ):
                    documents[-1].text += "\n" + text.strip()
                    documents[-1].metadata["last_block"] = index
                    continue
                previous = group if kind == "text" else None
                label = (
                    source
                    if path.suffix.lower() not in {".md", ".txt"} or index > 1
                    else "正文"
                )
                if heading:
                    label = heading[:120] + " · " + label
                documents.append(
                    Document(
                        id_=doc_id,
                        text=text.strip(),
                        metadata={"name": path.name, "section": label, "block": index},
                    )
                )
        return documents

    async def parse(self, doc, doc_id="", llm_client=None, **kwargs):
        return await asyncio.to_thread(
            self.batch, Path(doc), doc_id, kwargs.get("start", 1)
        )


class FileChunker(HybridChunker):
    def __init__(self, size, overlap):
        super().__init__(
            TextChunker(chunk_size=size, chunk_overlap=overlap),
            no_split_when=lambda doc: len(doc.text) <= size,
        )

    def chunk_documents(self, documents):
        chunks = []
        for doc in documents:
            chunks.extend(super().chunk_documents([doc]))
        for chunk in chunks:
            meta = chunk.metadata
            meta["file_chunks"] = len(chunks)
            # Index the title and section as before, but only quote the body.
            prefix = f"{Path(meta['name']).stem}\n{meta['section']}\n"
            meta["prefix_length"] = len(prefix)
            chunk.text = prefix + chunk.text
        return chunks
