"""Contract tests for Core graph indexing, expansion and the part tool boundary."""

import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_knowledge
from engineering_kg import core_graph as graph
from engineering_kg import part_tools as tools


def source(file, code, subject="大垫圈", replaces=()):
    rule = dict(
        subject=subject,
        status="待审核",
        relation="采用材料",
        target="钢",
        parameter="材料",
        expression="采用钢",
        condition="",
        strength="要求",
    )
    return Path(file), dict(
        name=file,
        code=code,
        replaces=replaces,
        digest="v1",
        scope=dict(subject=subject, family="垫圈"),
        clauses=[dict(source="第1页", rules=[rule])],
        figures=[],
    )


def test_core_expands_related_parts_but_preserves_exact_lookup(monkeypatch):
    sources = [
        source("a.pdf", "GB/T 96-2002"),
        source("b.pdf", "GB/T 97-2002", "平垫圈"),
    ]
    kb, _ = graph.project(sources)
    assert isinstance(kb, graph.GraphKnowledgeBase)
    assert len(kb.index_manager.parts) == 2
    assert len(kb.index_manager.edges["0"]) == 2
    expanded = []
    original = graph.PartGraphRetriever._fetch_chunks

    async def trace(self, triples, mode):
        chunks = await original(self, triples, mode)
        expanded.extend(c.chunk_id for c in chunks)
        return chunks

    monkeypatch.setattr(graph.PartGraphRetriever, "_fetch_chunks", trace)
    assert [m[2] for m in graph.search(sources, "gbt96—2002", True, "垫圈")] == [
        "大垫圈"
    ]
    assert set(expanded) == {"0", "1"}
    assert not graph.search(sources, "GB/T 96", True, "")
    assert not graph.search(sources, "a.pdf", True, "平垫圈")


def test_catalog_revision_and_removal():
    older = source("a.pdf", "GB/T 96-1990")
    newer = source("b.pdf", "GB/T 96-2002", replaces=["GB/T 96-1990"])
    sources = [older, newer]
    assert [row["name"] for row in graph.catalog(sources)] == ["a.pdf", "b.pdf"]
    assert older[1]["superseded"] == older[1]["versions"] == ["b.pdf"]
    older[1]["clauses"][0]["rules"][0]["status"] = "已驳回"
    assert not graph.search(sources, "a.pdf", True, "")
    assert not graph.search([older], "垫圈", False, "")
    graph.catalog([older])
    assert older[1]["superseded"] == older[1]["versions"] == []


def test_duplicate_codes_pagination_and_pending(monkeypatch):
    docs = dict(source(f"{i}.pdf", "GB/T 96-2002") for i in range(33))
    docs[Path("pending.pdf")] = None
    monkeypatch.setattr(
        agent_knowledge, "library_files", lambda kind: [(None, p) for p in docs]
    )
    monkeypatch.setattr(tools.graph_api, "snapshot", lambda path, *a, **kw: docs[path])
    found = asyncio.run(tools.search_standard_part("垫圈 96"))
    assert found["total"] == 33 and found["pending"] == ["pending.pdf"]
    assert [row["file"] for row in found["parts"]] == [f"{i}.pdf" for i in range(30)]
    ambiguous = asyncio.run(tools.get_standard_part("GB/T 96-2002"))
    assert "多个匹配" in ambiguous["error"] and len(ambiguous["candidates"]) == 20
    result = asyncio.run(tools.get_standard_part("8.pdf"))
    assert result["requirements"][0]["source"] == "第1页"


def test_concurrent_modes_and_fresh_evidence():
    sources = [source("a.pdf", "GB/T 96-2002")]
    graph.project(sources)
    with ThreadPoolExecutor(max_workers=4) as pool:
        sizes = list(
            pool.map(
                lambda exact: len(graph.search(sources, "96", exact, "")),
                [True, False] * 6,
            )
        )
    assert sizes == [0, 1] * 6
    sources[0][1]["clauses"][0]["source"] = "第2页"
    assert graph.search(sources, "96", False, "")[0][3][0][1]["source"] == "第2页"
