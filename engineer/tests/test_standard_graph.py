import sys
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_knowledge
from engineering_kg import store
from engineering_kg.graph_api import GraphRequest, Review, query_graph
from engineering_kg.standards import bound, disjoint


@pytest.fixture
def add(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_knowledge, "ROOT", tmp_path)
    monkeypatch.setattr(store, "CACHE", tmp_path / "cache")
    root = tmp_path / "standards"
    root.mkdir()

    def upload(name, text):
        path = root / name
        path.write_text(text, encoding="utf8")
        state, job = store.schedule(path)
        assert (job.result() if job else state)["status"] == "ready"
        return path

    return upload


def rules(doc):
    return [r for c in doc["clauses"] for r in c["rules"]]


def get(name, **kwargs):
    return query_graph(GraphRequest(name=name, **kwargs))["documents"][0]


def edit(doc, **changes):
    record = rules(doc)[0]
    fields = {k: record[k] for k in Review.model_fields if k != "digest"}
    fields.update(changes)
    return get(doc["name"], review=dict(digest=doc["digest"], **fields))


def test_scope_review_and_stale_writes(add):
    path = add(
        "example.md", "# 安装板\n5.2.1 当板厚≥10mm时，安装板孔边距不得小于20mm。"
    )
    doc = get(path.name)
    (r,) = rules(doc)
    assert doc["clauses"][-1]["block"] == 2
    assert r["subject"] == "安装板" and r["parameter"] == "孔边距"
    assert r["bound"] == ["≥", "20", "20", "mm"] and r["when"][1] == "10"
    changed = edit(doc, expression="安装板孔边距不得小于22mm")
    assert rules(changed)[0]["bound"][1] == "22"
    with pytest.raises(HTTPException) as error:
        edit(doc, status="已发布")
    assert error.value.status_code == 409
    edit(changed, status="已发布")
    store.schedule(path, True)[1].result()
    saved = get(path.name)
    assert rules(saved)[0]["status"] == "已发布" and len(saved["history"]) == 2
    add(path.name, "安装板孔径不得超过30mm。")
    newer = get(path.name)
    assert newer["previous"] and rules(newer)[0]["status"] == "待审核"
    with pytest.raises(HTTPException):
        edit(saved, status="已驳回")


def test_references_versions_and_conflict(add):
    a = add("GBT+700-2023.md", "安装板孔径不得小于20mm。\n见 GB/T 700—2021。")
    b = add("GBT+700-2021.md", "安装板孔径不得超过1cm。")
    doc = get(a.name)
    assert doc["versions"] == [b.name]
    assert doc["clauses"][-1]["refs"] == ["GB/T 700-2021"]
    assert rules(doc)[0]["issues"][0].startswith("潜在冲突")
    edit(get(b.name), status="已驳回")
    assert not rules(get(a.name))[0]["issues"]
    assert len(query_graph(GraphRequest(name=a.name, library=True))["documents"]) == 2
    with pytest.raises(HTTPException):
        get("../" + a.name)


def test_range_and_conditions(add):
    assert disjoint(bound("大于2cm"), bound("不得超过20mm"))
    assert not disjoint(bound("不小于2cm"), bound("不得超过20mm"))
    assert not disjoint(bound("大于2cm"), bound("大于3cm"))
    doc = get(
        add(
            "test.md",
            "当板厚小于10mm时，安装板孔径应为10～15mm。\n当板厚≥10mm时，安装板孔径应为16～18mm。",
        ).name
    )
    assert all(not r["issues"] for r in rules(doc))
    invalid = get(add("invalid.txt", "安装板孔径应为15～10mm。").name)
    with pytest.raises(HTTPException):
        edit(invalid, status="已发布")


def test_conditional_range_and_multiplier(add):
    path = add(
        "rule.txt",
        "当轴径大于20mm且不超过30mm时，轴肩圆角半径不得大于1.5mm。\n安装板孔边距应不小于2倍孔径。\n适应性",
    )
    a, b = rules(get(path.name))
    assert a["when"] == [">≤", "20", "30", "mm"]
    assert a["bound"] == ["≤", "1.5", "1.5", "mm"]
    assert b["factor"] == ["≥", "2", "孔径"]


def test_supersession_and_publication_guard(add):
    old = add("GB+1234-2015.md", "安装板厚度应不小于20mm。")
    add("GB+1234-2025.md", "代替 GB 1234—2015\n安装板厚度应不小于25mm。")
    previous = get(old.name)
    assert previous["superseded"] == ["GB+1234-2025.md"]
    with pytest.raises(HTTPException):
        edit(previous, status="已发布", expression="安装板厚度应不小于30mm。")
    assert not rules(previous)[0]["issues"]
