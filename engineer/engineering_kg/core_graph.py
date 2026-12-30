"""openJiuwen graph index over reviewed SQLite snapshots, with offline exact lookup."""

import asyncio
import json
import re
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from zlib import crc32

from openjiuwen.core.retrieval.common.config import KnowledgeBaseConfig, RetrievalConfig
from openjiuwen.core.retrieval.common.document import Document, TextChunk
from openjiuwen.core.retrieval.common.retrieval_result import RetrievalResult
from openjiuwen.core.retrieval.common.triple import Triple
from openjiuwen.core.retrieval.graph_knowledge_base import GraphKnowledgeBase
from openjiuwen.core.retrieval.retriever.base import Retriever
from openjiuwen.core.retrieval.retriever.graph_retriever import GraphRetriever


def norm(value):
    return re.sub(r"[\s/—–-]", "", value).casefold()


@dataclass(frozen=True)
class Part:
    file: str
    code: str
    subject: str
    family: str | None
    words: str
    relations: tuple

    def matches(self, query, exact):
        if not exact:
            return all(norm(word) in self.words for word in query.split())
        return self.file == query or bool(self.code and norm(self.code) == norm(query))


@dataclass(frozen=True)
class Standard:
    file: str
    code: str
    digest: str
    replaces: tuple
    parts: tuple


class PartProcessor:
    """One source-qualified chunk per part. Preserve the extraction evidence in SQLite."""

    def chunk_documents(self, documents):
        chunks = []
        for doc in documents:
            standard = doc.metadata["standard"]
            chunks.append(TextChunk.from_document(doc, doc.text, id_=doc.id_))
            for i, part in standard.parts:
                # Core RRF uses text as a unique identifier, including across files.
                chunks.append(
                    TextChunk(
                        id_=str(i),
                        doc_id=doc.id_,
                        text=f"{i}: {part.file} {part.subject} {part.words}",
                        metadata={"part": part},
                    )
                )
        return chunks

    async def extract(self, chunks):
        triples = []
        for chunk in chunks:
            if "standard" in chunk.metadata:
                source = chunk.metadata["standard"]
                links = [
                    (source.code or source.file, "代替", code)
                    for code in source.replaces
                ]
            else:
                part = chunk.metadata["part"]
                links = [(part.code or part.file, "规定", part.subject)]
                links.extend((part.subject, pred, obj) for pred, obj in part.relations)
            for subject, predicate, obj in links:
                triples.append(
                    Triple(
                        subject=subject,
                        predicate=predicate,
                        object=obj,
                        metadata={"doc_id": chunk.doc_id, "chunk_id": chunk.id_},
                    )
                )
        return triples


class PartIndex:
    """Request-independent chunk and adjacency indexes populated by GraphKnowledgeBase."""

    def __init__(self):
        self.standards = {}
        self.parts = {}
        self.edges = defaultdict(list)
        self.adjacent = defaultdict(list)
        self.by_standard = defaultdict(list)
        self.by_file = defaultdict(list)

    async def build_index(self, chunks, config, **kwargs):
        for chunk in chunks:
            if config.index_name.endswith("_chunks"):
                if "standard" in chunk.metadata:
                    self.standards[chunk.id_] = chunk.metadata["standard"]
                else:
                    self.parts[chunk.id_] = chunk
            else:
                edge = hit(chunk)
                self.edges[chunk.metadata["chunk_id"]].append(edge)
                subject, predicate, target = json.loads(chunk.metadata["triple"])
                key = chunk.metadata["chunk_id"]
                if key in self.parts and predicate == "规定":
                    part = self.parts[key].metadata["part"]
                    self.by_file[part.file].append(key)
                    if part.code:
                        self.by_standard[norm(part.code)].append(key)
                for entity in {subject, target}:
                    self.adjacent[entity].append(edge)
        return True


def hit(chunk):
    return RetrievalResult(
        text=chunk.text,
        score=1.0,
        metadata=chunk.metadata,
        doc_id=chunk.doc_id,
        chunk_id=chunk.id_,
    )


class LocalFeatures:
    """Character hashing for Core beam scoring only. Never used to select dimensions."""

    max_batch_size = 256

    async def embed_documents(self, texts, **kwargs):
        vectors = []
        for text in texts:
            vector = [0] * 256
            for char in norm(text):
                vector[crc32(char.encode()) % len(vector)] += 1
            vectors.append(vector)
        return vectors


class LocalRetriever(Retriever):
    async def batch_retrieve(self, queries, top_k=5, **kwargs):
        return [await self.retrieve(q, top_k, **kwargs) for q in queries]


class PartRetriever(LocalRetriever):
    def __init__(self, index, exact):
        self.index = index
        self.exact = exact

    async def retrieve(self, query, top_k=5, **kwargs):
        if self.exact:
            keys = dict.fromkeys(self.index.by_file.get(query, ()))
            keys.update(dict.fromkeys(self.index.by_standard.get(norm(query), ())))
            return [hit(self.index.parts[key]) for key in keys][:top_k]
        return [
            hit(c)
            for c in self.index.parts.values()
            if c.metadata["part"].matches(query, self.exact)
        ][:top_k]


class EdgeRetriever(LocalRetriever):
    embed_model = LocalFeatures()

    def __init__(self, index):
        self.index = index

    async def retrieve(self, query, top_k=5, **kwargs):
        # Core joins the two endpoints with a space. Names may themselves contain spaces.
        seen = {}
        for i, char in enumerate(query):
            if char == " ":
                for entity in (query[:i], query[i + 1 :]):
                    for edge in self.index.adjacent.get(entity, ()):
                        seen[edge.chunk_id] = edge
                        if len(seen) == top_k:
                            return list(seen.values())
        return list(seen.values())


class PartGraphRetriever(GraphRetriever):
    """Adapt only the two database lookups. Core handles expansion, beams and fusion."""

    def __init__(self, index, exact):
        super().__init__(
            chunk_retriever=PartRetriever(index, exact),
            triple_retriever=EdgeRetriever(index),
        )
        self.index = index

    async def _fetch_triples(self, chunks, mode):
        return [edge for c in chunks for edge in self.index.edges[c.chunk_id]]

    async def _fetch_chunks(self, triples, mode):
        ids = dict.fromkeys(t.metadata["chunk_id"] for t in triples)
        return [hit(self.index.parts[key]) for key in ids if key in self.index.parts]


@lru_cache(maxsize=2)
def knowledge_base(standards):
    # Content-keyed, read-only after construction. No stale reviews or shared query flags.
    index = PartIndex()
    processor = PartProcessor()
    kb = GraphKnowledgeBase(
        config=KnowledgeBaseConfig(
            kb_id="engineering_parts", use_graph=True, index_type="bm25"
        ),
        chunker=processor,
        extractor=processor,
        index_manager=index,
    )
    documents = [
        Document(id_="file:" + s.file, text=s.code or s.file, metadata={"standard": s})
        for s in standards
    ]
    if documents:
        asyncio.run(kb.add_documents(documents))
    return kb


def active_tables(doc, rows):
    ids = {r["tableId"] for r, _ in rows if r.get("tableId")}
    return [t for t in doc.get("tables", []) if t["uid"] in ids]


def project(sources):
    # SQLite stays authoritative for evidence, reviews and drawings. Cache only
    # searchable data; always hydrate tool results from the current snapshot.
    standards = []
    entries = []
    for path, doc in sources:
        parts = []
        scope = doc.get("scope", {})
        by_part = {}
        for c in doc["clauses"]:
            for r in c["rules"]:
                if r.get("subject") and r["status"] != "已驳回":
                    by_part.setdefault(r["subject"], []).append((r, c))
        for subject, rows in by_part.items():
            profile = scope if scope.get("subject") == subject else {}
            words = " ".join(
                [
                    subject,
                    json.dumps(profile.get("attributes", {}), ensure_ascii=False),
                    " ".join(
                        a
                        for t in active_tables(doc, rows)
                        for r in t["records"]
                        for a in r["aliases"]
                    ),
                    doc["code"],
                    path.name,
                ]
            )
            links = tuple(
                dict.fromkeys(
                    (
                        r.get("relation") or r.get("parameter") or "要求",
                        r.get("target")
                        or r.get("expression")
                        or r.get("tableId")
                        or r.get("key")
                        or subject,
                    )
                    for r, _ in rows
                )
            )
            parts.append(
                (
                    len(entries),
                    Part(
                        path.name,
                        doc["code"],
                        subject,
                        profile.get("family"),
                        norm(words),
                        links,
                    ),
                )
            )
            entries.append((path, doc, subject, rows, profile))
        standards.append(
            Standard(
                path.name,
                doc["code"],
                doc.get("digest", ""),
                tuple(doc.get("replaces", ())),
                tuple(parts),
            )
        )
    return knowledge_base(tuple(standards)), entries


def catalog(sources):
    kb, _ = project(sources)
    index = kb.index_manager
    items = []
    replaced_by = defaultdict(list)
    versions = defaultdict(list)
    for key, item in index.standards.items():
        items.append(dict(name=item.file, code=item.code, digest=item.digest))
        versions[item.code.split("-")[0]].append(item.file)
        for edge in index.edges.get(key, ()):
            _, _, code = json.loads(edge.metadata["triple"])
            replaced_by[code].append(item.file)
    for path, doc in sources:
        code = doc["code"]
        doc["superseded"] = list(dict.fromkeys(replaced_by[code])) if code else []
        doc["versions"] = [
            name for name in versions[code.split("-")[0]] if code and name != path.name
        ]
    return items


def search(sources, query, exact, part):
    """Called in the part tools' worker thread, outside the application event loop."""
    kb, entries = project(sources)
    if not entries:
        return []
    view = copy(kb)
    view.graph_retriever = PartGraphRetriever(kb.index_manager, exact)
    config = RetrievalConfig(use_graph=True, graph_expansion=True, top_k=len(entries))
    results = asyncio.run(view.retrieve(query, config))
    # Related entities must not bypass the requested standard or change the first 30.
    matches = []
    for result in sorted(results, key=lambda r: int(r.chunk_id)):
        candidate = result.metadata["part"]
        if not candidate.matches(query, exact):
            continue
        if part and part not in (candidate.subject, candidate.family):
            continue
        matches.append(entries[int(result.chunk_id)])
    return matches
