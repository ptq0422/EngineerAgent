"""One persistent openJiuwen collection per library, synchronized on demand."""

import asyncio
import hashlib
import json
import logging
from collections import Counter
from functools import lru_cache
from pathlib import Path

from openjiuwen.core.retrieval.common.config import KnowledgeBaseConfig, RetrievalConfig, VectorStoreConfig
from openjiuwen.core.retrieval.indexing.indexer.chroma_indexer import ChromaIndexer
from openjiuwen.core.retrieval.simple_knowledge_base import SimpleKnowledgeBase
from openjiuwen.core.retrieval.vector_store.chroma_store import ChromaVectorStore

from knowledge_parser import ChunkLimitExceeded, FileChunker, SectionParser

logger = logging.getLogger(__name__)


@lru_cache(maxsize=2)
def knowledge_base(directory, kind):
    size, overlap = (600, 80) if kind == "standards" else (900, 100)
    config = KnowledgeBaseConfig(kb_id=kind, index_type="vector", chunk_size=size, chunk_overlap=overlap)
    store = VectorStoreConfig(store_provider="chroma", collection_name=f"kb_{kind}_chunks",
                              distance_metric="cosine")
    return SimpleKnowledgeBase(
        config=config, parser=SectionParser(), chunker=FileChunker(size, overlap),
        vector_store=ChromaVectorStore(store, chroma_path=str(directory)),
        index_manager=ChromaIndexer(store, chroma_path=str(directory)),
    )


def inventory(kb):
    # The collection doubles as the manifest. Never read vectors or document bodies.
    rows = kb.vector_store.collection.get(include=["metadatas"])["metadatas"]
    counts = Counter(row["document_id"] for row in rows)
    complete = {row["document_id"] for row in rows
                if counts[row["document_id"]] == row["file_chunks"]}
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
    # Skipped files have no Chroma rows. Remember only their content IDs so a
    # large over-limit PDF does not block every search after a restart.
    cache = Path(kb.vector_store.chroma_path) / f"{kb.config.kb_id}-skipped.json"
    try:
        previous = set(json.loads(cache.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        previous = set()
    excluded = set()
    active, skipped = set(), []
    for path in paths:
        doc_id = await asyncio.to_thread(revision, path, signature)
        if doc_id not in complete:
            if doc_id in previous:
                skipped.append(path.name)
                excluded.add(doc_id)
                continue
            try:
                documents = await kb.parser.parse(str(path), doc_id=doc_id)
            except OSError:
                raise
            except Exception as exc:
                logger.warning("Could not extract %s (%s)", path.name, type(exc).__name__)
                documents = []
            if not documents:
                skipped.append(path.name)
                excluded.add(doc_id)
                continue
            # Recover an interrupted multi-batch insert before retrying this revision.
            if doc_id in existing:
                await remove(kb, {doc_id})
                existing.remove(doc_id)
            kb.embed_model = embedder()
            try:
                await kb.add_documents(documents)
            except ChunkLimitExceeded:
                skipped.append(path.name)
                excluded.add(doc_id)
                continue
        active.add(doc_id)
    # Retire outdated revisions only after their replacements have been indexed.
    await remove(kb, existing - active)
    if excluded != previous:
        cache.write_text(json.dumps(sorted(excluded)), encoding="utf-8")
    return active, skipped


async def lookup(kb, query, active, embedder):
    if not active:
        return []
    kb.embed_model = embedder()
    results = await kb.retrieve(query, RetrievalConfig(top_k=5))
    hits = []
    for result in results:
        if result.doc_id not in active:
            continue
        meta = result.metadata
        hits.append((result.score, {
            "kind": kb.config.kb_id, "name": meta["name"], "section": meta["section"],
            "text": result.text[meta["prefix_length"]:],
        }))
    return hits
