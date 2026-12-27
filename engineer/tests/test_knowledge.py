"""Exercise real Core and persistent Chroma with a deterministic offline embedder."""

import asyncio
import sys
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_knowledge as library
from knowledge_store import inventory, knowledge_base


class OfflineModel:
    writes = 0
    fail = False

    @staticmethod
    def vector(text):
        return [1.0, 0.0] if "bearing" in text else [0.0, 1.0]

    async def embed_documents(self, texts, **kwargs):
        if self.fail:
            raise RuntimeError("offline")
        self.writes += len(texts)
        return [self.vector(text) for text in texts]

    async def embed_query(self, text, **kwargs):
        return self.vector(text)


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr("engineering_kg.store.CACHE", tmp_path / "ir")
    model = OfflineModel()
    monkeypatch.setattr(library, "ROOT", tmp_path)
    monkeypatch.setattr(library, "STORE", tmp_path / "db")
    monkeypatch.setattr(library, "embedder", lambda: model)
    for folder in ("standards", "cad", "design", "wps"):
        (tmp_path / folder).mkdir()
    return model


def search(kind):
    return asyncio.run(library.search("bearing", kind))


def test_libraries_and_legacy_paths(model, tmp_path):
    assert search("all") == {"hits": [], "skipped": []}
    (tmp_path / "cad" / "code.txt").write_text("legacy")
    (tmp_path / "standards" / "code.txt").write_text("limits")
    (tmp_path / "wps" / "guide.md").write_text("bearing")
    (tmp_path / "design" / "bad.pdf").write_bytes(b"not PDF")
    assert search("cad")["hits"] == [
        {"name": "code.txt", "section": "正文", "text": "limits", "kind": "standards"}
    ]
    assert search("wps") == {
        "hits": [
            {"name": "guide.md", "section": "正文", "text": "bearing", "kind": "design"}
        ],
        "skipped": ["bad.pdf"],
    }
    assert [item["kind"] for item in search("all")["hits"]] == ["design", "standards"]
    assert model.writes == 2


def test_update_failure_retry_restart_and_delete(model, tmp_path):
    path = tmp_path / "standards" / "spec.txt"
    path.write_text("original")
    assert search("standards")["hits"][0]["text"] == "original"
    knowledge_base.cache_clear()
    search("standards")
    assert model.writes == 1
    kb = knowledge_base(library.STORE, "standards")
    before = inventory(kb)
    path.write_text("replacement")
    model.fail = True
    with pytest.raises(HTTPException) as error:
        search("standards")
    assert error.value.status_code == 502
    assert inventory(kb) == before
    model.fail = False
    assert [hit["text"] for hit in search("standards")["hits"]] == ["replacement"]
    assert kb.vector_store.collection.count() == 1
    path.unlink()
    assert search("standards")["hits"] == []
    assert kb.vector_store.collection.count() == 0


def test_partial_index_rebuild_and_chapter_deduplication(model, tmp_path):
    (tmp_path / "design" / "manual.txt").write_text("bearing guide " * 500)
    assert [h["text"] for h in search("design")["hits"]] == ["bearing guide " * 500]
    count = model.writes
    collection = knowledge_base(library.STORE, "design").vector_store.collection
    collection.delete(ids=collection.get(limit=1)["ids"])
    assert [h["text"] for h in search("design")["hits"]] == ["bearing guide " * 500]
    assert collection.count() == count
    assert model.writes == count * 2


def test_long_document_batches_resume(model, tmp_path):
    path = tmp_path / "standards" / "long.md"
    path.write_text("row\n" * 190 + "bearing")
    hit = search("standards")["hits"][0]
    assert hit["text"].splitlines() == ["row"] * 190 + ["bearing"]
    assert model.writes >= 1
    written = model.writes
    knowledge_base.cache_clear()
    assert not search("standards")["skipped"]
    assert model.writes == written
    path.write_text("short")
    assert search("standards")["hits"][0]["text"] == "short"
    assert model.writes == written + 1


def test_interrupted_batch_reuses_completed_rows(model, tmp_path, monkeypatch):
    path = tmp_path / "standards" / "parts.md"
    path.write_text("".join(f"# part {i}\n" for i in range(64)) + "# bearing")
    original = model.embed_documents

    async def interrupted(texts, **kwargs):
        if model.writes:
            raise RuntimeError("offline")
        return await original(texts, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(model, "embed_documents", interrupted)
        with pytest.raises(HTTPException):
            search("standards")
    assert model.writes == 32
    assert search("standards")["hits"][0]["block"] == 65
    assert model.writes == 65


def test_hit_recovers_whole_chapter_without_siblings(model, tmp_path):
    part = "## Inner ring\n" + "long paragraph. " * 80 + "bearing\n|A|B|\nF = ma"
    (tmp_path / "standards" / "design.md").write_text(
        "# Assembly\n" + part + "\n## Other\nnot relevant"
    )
    hit = search("standards")["hits"][0]
    assert hit["block"] == 2 and hit["section"] == "# Assembly / ## Inner ring"
    assert hit["text"].startswith("## Inner ring\nlong paragraph.")
    assert hit["text"].endswith("bearing\nA | B\nF = ma")
    assert "Other" not in hit["text"]
