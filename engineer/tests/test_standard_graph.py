import sys
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_knowledge
from engineering_kg import store
from engineering_kg.graph_api import GraphRequest, Review, query_graph
from engineering_kg.standards import bound, disjoint


def test_table_pages_use_openjiuwen_vqa(monkeypatch):
    import json
    import httpx
    from engineering_kg import parts

    def respond(self, request):
        body = json.loads(request.content)
        assert body["enable_thinking"] is False
        assert body["response_format"] == {"type": "json_object"}
        question, first, second = body["messages"][1]["content"]
        assert "第4页、第6页" in question["text"]
        assert [first["image_url"]["url"], second["image_url"]["url"]] == list(images.values())
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"tables":[]}'}}]})

    images = {4: "data:image/png;base64,YQ==", 6: "data:image/png;base64,Yg=="}
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    assert parts.invoke([(2, 4, "表1")], "qwen3.8-flash", images) == {"tables": []}


@pytest.fixture
def add(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINEER_PART_MODEL", "rules")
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
    fields = {
        k: record[k] for k in Review.model_fields if k != "digest" and k in record
    }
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


def test_part_graph_evidence_cache_and_review(add, monkeypatch):
    from engineering_kg import parts, graph_api

    calls = []

    def invoke(rows, model, images):
        calls.append((rows, model))
        i = next(i for i, _, t in rows if "Q355B" in t)
        fact = dict(
            ids=[i],
            subject="底板",
            parameter="材料",
            expression="应采用Q355B",
            relation="采用材料",
            target="Q355B",
        )
        return dict(
            facts=[
                fact,
                fact,
                dict(fact, ids=[999]),
                dict(fact, expression="Q999"),
                dict(fact, target="不锈钢"),
                dict(fact, expression="数据异常，需核实"),
            ]
        )

    monkeypatch.delenv("ENGINEER_PART_MODEL", raising=False)
    monkeypatch.setattr(parts, "invoke", invoke)
    path = add("p.md", "# 前言\n某协会起草\n# 1 范围\n底板应采用Q355B。")
    add("other.md", "螺母")
    body = GraphRequest(name=path.name, library=True)
    assert path.name in query_graph(body)["pending"]
    for job in list(graph_api.JOBS.values()):
        assert not job.result(timeout=5)
    doc = get(path.name)
    assert len(calls) == 1 and calls[0][1] == "qwen3.8-flash"
    assert "某协会" not in str(calls)
    assert len(rules(doc)) == 1 and doc["rejected"] == 4
    assert doc["clauses"][0]["evidence"][0]["text"] == "底板应采用Q355B。"
    assert rules(edit(doc, status="已发布"))[0]["target"] == "Q355B"
    assert len(calls) == 1


def test_part_graph_error_retry_and_empty(add, monkeypatch):
    from engineering_kg import parts, graph_api

    monkeypatch.setenv("ENGINEER_PART_MODEL", "qwen3.8-flash")

    def fail(*_):
        raise ValueError("模型输出未完成")

    monkeypatch.setattr(parts, "invoke", fail)
    path = add("empty.md", "会议纪要")
    request = GraphRequest(name=path.name)
    query_graph(request)
    for job in list(graph_api.JOBS.values()):
        job.result(timeout=5)
    with pytest.raises(HTTPException) as exc:
        query_graph(request)
    assert exc.value.status_code == 502
    monkeypatch.setattr(parts, "invoke", lambda *_: {})
    query_graph(GraphRequest(name=path.name, retry=True))
    for job in list(graph_api.JOBS.values()):
        job.result(timeout=5)
    assert get(path.name)["clauses"] == []


def test_dynamic_engineering_table():
    from engineering_kg import spec_tables, part_tools

    table = dict(
        id="表1",
        title="分档",
        anchor=1,
        category="尺寸与公差",
        columns=[
            ["公称/>", "key", "D_min", "gt", "mm"],
            ["公称/≤", "key", "D_max", "lte", "mm"],
            ["组A/min", "value", "A_min", "value", "μm"],
            ["组A/max", "value", "A_max", "value", "μm"],
            ["组B/公称(max)", "value", "B_nominal_max", "", "μm"],
            ["偏差", "value", "C", "upper_deviation", "mm"],
        ],
        rows=[
            [10, 18, 50, 95, 120, None],
            [18, 30, 65, 110, 130, 0],
            [30, 42, 50, 25, 115, None],
            [1],
        ],
    )
    t = spec_tables.normalize(table, {1: "第1页"})
    a, b = t["records"]
    assert len(t["issues"]) == 2
    assert part_tools.satisfies(a, {"D": 18}) and not part_tools.satisfies(b, {"D": 18})
    assert not part_tools.satisfies(a, {"D": 10}) and part_tools.satisfies(
        b, {"D": 18.1}
    )
    assert not part_tools.satisfies(a, {"d": 18})
    assert a["parameters"]["A"] == dict(min=50, max=95, unit="μm")
    assert a["parameters"]["B"]["nominal"] == a["parameters"]["B"]["max"] == 120
    assert "C" not in a["parameters"] and b["parameters"]["C"]["upper_deviation"] == 0
    table.update(kind="matrix")
    assert not spec_tables.normalize(table, {1: "第1页"})["records"]


def test_parallel_models():
    from engineering_kg import spec_tables, part_tools

    t = spec_tables.normalize(
        dict(
            id="表2",
            anchor=2,
            columns=[
                ["型号/甲", "key", "x", "eq", ""],
                ["型号/乙", "alias", "y", "eq", ""],
                ["参数/≈", "value", "p", "value", "mm"],
            ],
            rows=[["—", "001 A", 0.5], ["002", "002-Z", 1]],
        ),
        {2: "第2页"},
    )
    a, b = t["records"]
    assert part_tools.satisfies(a, {"model": "001A"}) and not part_tools.satisfies(
        a, {"model": "1A"}
    )
    assert a["parameters"]["p"]["approx"] == 0.5
    assert part_tools.satisfies(b, {"model": "002-Z"}) and not part_tools.satisfies(
        b, {"model": "002Z"}
    )


def test_figure_selection_and_model_input(add, monkeypatch):
    import asyncio
    import sqlite3
    import base64
    import io
    from PIL import Image
    from engineering_kg import figures, part_tools
    import document_sources

    path = add("washer.md", "大垫圈")
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, format="WEBP")
    crops = []
    for position in (2, 4):
        figures.capture(
            dict(
                page=1,
                position=position,
                captions=[f"图{position}"],
                image_source="data:image/webp;base64,"
                + base64.b64encode(buf.getvalue()).decode(),
            ),
            crops,
        )
    with sqlite3.connect(store.cache_file(path)) as db:
        for i, kind, text in [
            (1, "heading", "3 型式尺寸"),
            (3, "caption", "表1 优选尺寸"),
            (5, "caption", "表2 非优选尺寸"),
        ]:
            db.execute(
                "INSERT OR REPLACE INTO blocks(id,kind,source,text) VALUES(?,?,?,?)",
                (i, kind, f"第 1 页 · 块 {i}", text),
            )
        figures.save_figures(db, crops)
        doc = {
            "code": "GB/T 96.2-2002",
            "tables": [
                dict(
                    id="表1",
                    uid="1",
                    title="优选尺寸",
                    category="型式、尺寸与公差",
                    conditions={},
                    issues=[],
                    notes=[],
                    related=[],
                    source="第1页",
                    columns=[],
                    records=[
                        dict(
                            selectors=[dict(name="d", op="eq", value=12, unit="mm")],
                            aliases=[],
                            parameters={},
                        )
                    ],
                )
            ],
            "digest": store.current(store.cache_file(path))["reviewDigest"],
            "clauses": [
                dict(
                    source="第 1 页",
                    rules=[
                        dict(
                            subject="大垫圈",
                            status="待审核",
                            group="优选尺寸",
                            tableId="1",
                        )
                    ],
                )
            ],
        }
        figures.attach(db, doc, False)
    assert len(doc["figures"]) == 2 and not any("image" in f for f in doc["figures"])
    monkeypatch.setattr(part_tools.graph_api, "snapshot", lambda *a, **kw: doc)
    calls = []

    async def vision(images, instruction):
        assert len(images) == 1 and "图2" in images[0]["location"]
        assert images[0]["image"] and "12" in instruction
        calls.append(images)
        return [{"detail": "test"}]

    monkeypatch.setattr(document_sources, "read_visual_sources", vision)
    assert asyncio.run(part_tools.search_standard_part("垫圈"))["total"] == 1
    assert "error" in asyncio.run(
        part_tools.get_standard_part(doc["code"], 13, include_images=True)
    )
    assert (
        len(asyncio.run(part_tools.get_standard_part(doc["code"], 12))["figures"]) == 1
    )
    assert not calls
    result = asyncio.run(
        part_tools.get_standard_part(doc["code"], 12, include_images=True)
    )
    assert result["observations"] and len(calls) == 1


def test_rate_unit_is_not_minimum():
    from engineering_kg.spec_tables import column

    assert column(("转速/r/min", "value", "speed", "eq", "r/min"))[3] == "value"
    assert column(("转速/min/r/min", "value", "speed", "value", "r/min"))[3] == "min"
