"""One persistent openJiuwen collection per library, synchronized on demand."""

import asyncio
import hashlib
from collections import Counter
from functools import lru_cache

from openjiuwen.core.retrieval.common.config import (
    KnowledgeBaseConfig,
    RetrievalConfig,
    VectorStoreConfig,
)
from openjiuwen.core.retrieval.indexing.indexer.chroma_indexer import ChromaIndexer
from openjiuwen.core.retrieval.simple_knowledge_base import SimpleKnowledgeBase
from openjiuwen.core.retrieval.vector_store.chroma_store import ChromaVectorStore

from engineering_kg.store import schedule, stamp
from knowledge_parser import FileChunker, SectionParser


@lru_cache(maxsize=2)
def knowledge_base(directory, kind):
    size, overlap = (600, 80) if kind == "standards" else (900, 100)
    config = KnowledgeBaseConfig(
        kb_id=kind, index_type="vector", chunk_size=size, chunk_overlap=overlap
    )
    store = VectorStoreConfig(
        store_provider="chroma",
        collection_name=f"kb_{kind}_chunks",
        distance_metric="cosine",
    )
    return SimpleKnowledgeBase(
        config=config,
        parser=SectionParser(),
        chunker=FileChunker(size, overlap),
        vector_store=ChromaVectorStore(store, chroma_path=str(directory)),
        index_manager=ChromaIndexer(store, chroma_path=str(directory)),
    )


def inventory(kb):
    # The collection doubles as the manifest. Never read vectors or document bodies.
    rows = kb.vector_store.collection.get(include=["metadatas"])["metadatas"]
    counts = Counter(row["document_id"] for row in rows)
    complete = {
        row["document_id"]
        for row in rows
        if counts[row["document_id"]] == row["file_chunks"]
    }
    return set(counts), complete


def revision(path, signature):
    digest = hashlib.sha256(f"{signature}\0{path}\0".encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def remove(kb, ids):
    if ids and not await kb.delete_documents(sorted(ids)):
        raise RuntimeError("Incomplete knowledge index deletion")


async def sync_documents(kb, paths, signature, embedder):
    existing, complete = await asyncio.to_thread(inventory, kb)
    active, skipped = {}, []
    for path in paths:
        revision_id = await asyncio.to_thread(revision, path, signature)
        state, job = await asyncio.to_thread(schedule, path)
        if job and state["status"] != "failed":
            state = await asyncio.shield(asyncio.wrap_future(job))
        if state["status"] != "ready":
            skipped.append(path.name)
            continue
        for start in range(0, state["chapters"], 32):
            # Core rejects repeated document IDs across writes. Each batch has
            # its own manifest and can resume independently after interruption.
            doc_id = f"{revision_id}-{state['reviewDigest'][:16]}-{start}"
            if doc_id not in complete:
                documents = await kb.parser.parse(str(path), doc_id=doc_id, start=start)
                if not documents:
                    continue
                if doc_id in existing:
                    await remove(kb, {doc_id})
                    existing.remove(doc_id)
                kb.embed_model = embedder()
                await kb.add_documents(documents)
            active[doc_id] = (path, state["version"])
        if stamp(path) != state["version"]:
            raise RuntimeError("文档在索引期间更改，请重试")
    await remove(kb, existing - active.keys())
    return active, skipped


def restore_chapters(results, active, kind):
    from contextlib import closing
    import sqlite3
    from engineering_kg.store import LOCK, cache_file, current
    from engineering_kg.chapters import chapter_text

    hits = []
    seen = set()
    for result in results:
        if result.doc_id not in active:
            continue
        path, version = active[result.doc_id]
        meta = result.metadata
        block = meta["block"]
        key = (path, block)
        if key in seen:
            continue
        seen.add(key)
        with LOCK:
            info = current(cache_file(path))
            if info.get("version") != version or info.get("status") != "ready":
                continue
            with closing(sqlite3.connect(cache_file(path))) as db:
                text = chapter_text(db, block)
        hits.append(
            (
                result.score,
                {
                    "kind": kind,
                    "name": meta["name"],
                    "section": meta["section"],
                    "text": text,
                    **(
                        {"block": block}
                        if block > 1 or meta["section"] != "正文"
                        else {}
                    ),
                },
            )
        )
        if len(hits) == 5:
            break
    return hits


async def lookup(kb, query, active, embedder):
    if not active:
        return []
    kb.embed_model = embedder()
    results = await kb.retrieve(query, RetrievalConfig(top_k=30))
    return await asyncio.to_thread(restore_chapters, results, active, kb.config.kb_id)
