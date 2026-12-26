import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docx import Document

from engineering_tasks import TaskStore, digest
from workflow_intent import template_delivery
from wps_engineering_context import select_tasks, evidence_sources, library_template, HTTPException


def record(kind="solidworks_mcp", **result):
    return dict(id=str(uuid4()), owner="U", thread="A", revision=2, status="completed", kind=kind,
                plan={"outputTitle": "轴"}, result=result)


def test_readback_and_scope(tmp_path):
    model = tmp_path / "part.sldprt"
    model.write_bytes(b"changed")
    t = record(modelVersions={str(model): "old"}, files=[str(model)],
               modelChecks=[{"result": {"checks": [{"name": "height", "actual": 0, "passed": False}]}}],
               requirementAcceptance=[{"actual": 15, "unit": "mm", "passed": None}])
    t["plan"]["outputFolder"] = str(tmp_path)
    t["plan"]["modelRequirements"] = {"parameters": [{"specification": 16}]}
    cad = record("create", requirements=[{"actual": 42, "passed": True}])
    ctx = SimpleNamespace(taskIds=[cad["id"], t["id"]])
    body = SimpleNamespace(user_id="U", thread_id="A", wps_context=ctx)
    sources = evidence_sources(select_tasks(body, [t, cad], "验收"))
    assert sources[0]["evidence"]["taskId"] == cad["id"]
    assert sources[1]["evidence"]["artifacts"][0]["state"] == "版本冲突"
    assert all(v in sources[1]["text"] for v in ('"passed": null', '"passed": false', '"actual": 0', '"specification": 16'))
    assert model.read_bytes() == b"changed"
    for fields in ({"owner": "X"}, {"thread": "B"}, {"status": "executing"}):
        with pytest.raises(HTTPException):
            select_tasks(body, [{**t, **fields}, cad], "验收")
    ctx.taskIds = []
    assert select_tasks(body, [t, cad], "刚才的模型验收") == [t]
    with pytest.raises(HTTPException):
        select_tasks(body, [t, cad], "验收")


def test_pages_and_versions():
    a = record(requirementAcceptance=[{"parameter": str(i), "actual": i, "passed": False} for i in range(101)])
    b = record(requirementAcceptance=[{"parameter": "复测", "actual": 100, "passed": True}])
    b["plan"]["revisionBase"] = {"taskId": a["id"]}
    pages = evidence_sources([a, b])
    assert len(pages) > 2 and '"actual": 100' in pages[-2]["text"]
    assert pages[-1]["evidence"]["parent"] == a["id"]
    assert pages[-1]["id"] == "E2.1"


def test_intent():
    for text in ("请生成一份模型验收报告", "按模板编制设计说明书", "根据复验结果出一份验收报告"):
        assert template_delivery(text)
    for text in ("给我生成一个CAD模板", "验收报告应该怎么写", "按说明书建模", "不要生成报告", "只讨论如何写设计说明书"):
        assert not template_delivery(text)


def test_chat_planning(tmp_path, monkeypatch):
    import asyncio
    import agent_backend as app
    from chat_workflows import route_chat
    from workflow_routing import WorkflowStep
    store = TaskStore(tmp_path / "store")
    owner, template = uuid4(), uuid4()
    monkeypatch.setenv("WPS_TEMPLATE_ROOT", str(tmp_path / "lib"))
    folder = tmp_path / "lib" / str(template)
    folder.mkdir(parents=True)
    doc = Document()
    doc.add_paragraph("待填")
    doc.add_heading("验收依据", level=1)
    table = doc.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(0, 2)).text = "数字模型记录"
    table.cell(1, 0).text = "待确认"
    doc.sections[0].header.paragraphs[0].text = "验收样例"
    doc.save(folder / "source.docx")
    (folder / "metadata.json").write_text(json.dumps({"id": str(template), "title": "尺寸验收"}))
    with pytest.raises(HTTPException):
        library_template(tmp_path, uuid4())
    original = digest(folder / "source.docx")
    source = store.create(owner, "A", "source", "solidworks", {"outputTitle": "支架"})
    store.state(source, "completed", result={"volumeMm3": 48})
    text = "根据刚才的模型生成验收报告"
    body = app.ChatRequest(user_id=owner, thread_id="A", workspace_path=str(tmp_path / "workspace"),
                           wps_context={"templateId": template, "threadTemplateId": uuid4(), "taskIds": [source["id"]]},
                           messages=[{"role": "user", "content": text}])
    async def model(query, instructions, *tools, **kwargs):
        actions = {tool.__name__: tool for tool in tools}
        assert "待填" in (await actions["read_template"]())["template_text"]
        assert "48" in (await actions["read_evidence"]("E1.1"))["text"]
        assert "error" in await actions["read_evidence"]("E9.1")
        assert json.loads(query)["engineering_evidence"][0]["id"] == "E1.1"
        result = await actions["update_template"]([{"old_text": "待填", "new_text": "体积 48 mm³", "source_ids": ["E1.1"]}], "验收")
        assert result == {"status": "planned"}
        return "ok"
    monkeypatch.setattr(app, "STORE", store)
    monkeypatch.setattr(app, "WPS_ROOT", tmp_path)
    monkeypatch.setattr(app, "run_react", model)
    monkeypatch.setattr("wps_document_workflow.ability", lambda fn, *_: fn)
    async def submit():
        return await route_chat(body, body.messages[0], SimpleNamespace(key="msg1"),
                                submitted_steps=[WorkflowStep(action="wps_report", request=text)])
    task = asyncio.run(submit())["engineeringTask"]
    assert task["kind"] == "wps"
    plan = task["plan"]
    assert plan["template"]["id"] == str(template) and plan["template"]["name"] == "尺寸验收"
    assert plan["engineeringEvidence"][0]["evidence"]["taskId"] == source["id"]
    assert digest(plan["documentPath"]) == original == digest(folder / "source.docx")
    assert asyncio.run(submit())["engineeringTask"]["id"] == task["id"]
    if os.environ.get("WPS_LIVE_TEST") == "1":
        from agent_workflows import wps_workflow
        from wps_document_workflow import execute_template_document
        result = asyncio.run(execute_template_document(task, Path(plan["documentPath"]), app.service, app.tool, wps_workflow, None))
        assert result["verified"] and digest(folder / "source.docx") == original
        output = Document(plan["documentPath"])
        assert "48" in output.paragraphs[0].text
        assert output.tables[0].cell(0, 2).text == "数字模型记录"
        assert output.sections[0].header.paragraphs[0].text == "验收样例"
        assert asyncio.run(submit())["engineeringTask"]["id"] == task["id"]
        assert "48" in Document(plan["documentPath"]).paragraphs[0].text


def test_retest_gets_its_parent_only():
    first, unrelated, last = record(), record(), record()
    last["plan"]["mechanicalProject"] = {"mode": "inspect", "parent": first["id"], "generation": 2}
    body = SimpleNamespace(user_id="U", thread_id="A", wps_context=SimpleNamespace(taskIds=[last["id"]]))
    assert select_tasks(body, [last, unrelated, first], "对比初验和复验") == [last, first]
    assert select_tasks(body, [last, unrelated], "复验") == [last]


def test_missing_and_available_images(tmp_path):
    image = tmp_path / "view.png"
    image.write_bytes(b"fixture")
    task = record(files=[str(image), str(tmp_path / "missing.jpg")])
    task["plan"]["outputFolder"] = str(tmp_path)
    artifacts = evidence_sources([task])[0]["evidence"]["artifacts"]
    assert artifacts[0]["digest"] == digest(image)
    assert artifacts[1]["state"] == "文件不可用"
