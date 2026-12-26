import asyncio
from base64 import b64decode
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from docx import Document
import pytest
from starlette.exceptions import HTTPException

from engineering_tasks import digest
from wps_document_assets import prepare_assets
from wps_engineering_context import evidence_sources
from wps_structured_workflow import StructuredPlan, render
from wps_template_resolver import choose, resolve, wants_template


def sample(path):
    doc = Document()
    doc.add_heading("第一章 设计依据", 1)
    p = doc.add_paragraph()
    p.add_run("保留").bold = True
    p.add_run("待").italic = True
    p.add_run("填写").italic = True
    doc.add_heading("第二章 复验", 1)
    doc.add_paragraph("待填写")
    table = doc.add_table(rows=2, cols=3)
    table.style = "Table Grid"
    table.cell(0, 0).merge(table.cell(0, 2)).text = "任务验收"
    table.cell(1, 0).text = "样例"
    table.cell(1, 0).paragraphs[0].runs[0].bold = True
    doc.add_paragraph()
    doc.sections[0].header.paragraphs[0].text = "项目编号：旧编号"
    doc.save(path)
    return path


def data(path, mode="compose", request="按模板编制验收报告", evidence=(), images=None):
    return StructuredPlan(path, dict(mode=mode, request=request, reason="测试", images=images or {},
                                     warnings=[], references=[]), evidence, {"rows": []})


def compile_plan(path, edits, mode="compose", request="编制报告", evidence=(), images=None):
    planner = data(path, mode, request, evidence, images)
    for n in range(len(planner.pages)):
        planner.read(n+1)
    sources = {s["id"]: s for s in evidence}
    return {"documentDigest": digest(path), **planner.compile(edits, "测试", sources, set(sources))}


def library(root, title):
    uid = uuid4()
    folder = root / "templates" / str(uid)
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps(dict(id=str(uid), title=title)), encoding="utf8")
    sample(folder / "source.docx")
    return uid


def test_match_title_ambiguity_and_digest(tmp_path, monkeypatch):
    monkeypatch.delenv("WPS_TEMPLATE_ROOT", raising=False)
    first = library(tmp_path, "机架设计说明书")
    second = library(tmp_path, "出厂验收报告")
    assert choose(tmp_path, "机架设计说明书")[1] == "机架设计说明书"
    assert choose(tmp_path, "编制出厂验收报告")[2]["id"] == str(second)
    third = library(tmp_path, "出厂验收报告")
    path = tmp_path / "templates" / str(third) / "source.docx"
    doc = Document(path)
    doc.add_paragraph("新版本")
    doc.save(path)
    with pytest.raises(HTTPException, match="候选"):
        choose(tmp_path, "编制出厂验收报告")
    assert choose(tmp_path, "编制报告", third, first)[2]["id"] == str(third)
    with pytest.raises(HTTPException):
        choose(tmp_path, "编制验收报告", bound=first)


def test_revision_base_and_workspace_guard(tmp_path):
    source = sample(tmp_path / "原件.docx")
    task = dict(kind="wps", id="A", owner="u", thread="T", status="completed",
                result={"savedPath": str(source)}, plan={"outputFolder": str(tmp_path)})
    body = SimpleNamespace(user_id="u", thread_id="T", wps_context=None)
    assert resolve(tmp_path, body, [task], "修改上一份报告第二章", None)[0] == source
    task["plan"]["outputFolder"] = str(tmp_path / "outside")
    with pytest.raises(HTTPException):
        resolve(tmp_path, body, [task], "修改上一份报告", None)


def test_local_revision_and_duplicate_text(tmp_path):
    path = sample(tmp_path / "work.docx")
    with pytest.raises(ValueError):
        compile_plan(path, [{"old_text": "待填写", "new_text": "新值"}])
    with pytest.raises(ValueError):
        compile_plan(path, [{"target": "P2", "new_text": "越界"}], "revise", "只改第二章")
    plan = compile_plan(path, [{"target": "P4", "new_text": "新结论"}], "revise", "只改第二章")
    render(plan, path, tmp_path)
    doc = Document(path)
    assert doc.paragraphs[1].text == "保留待填写" and doc.paragraphs[1].runs[0].bold
    assert doc.paragraphs[3].text == "新结论"


def test_expand_acceptance_without_turning_failed_into_pass(tmp_path):
    path = sample(tmp_path / "demo.docx")
    t = dict(id="A", kind="solidworks_mcp", plan={}, revision=1, status="completed",
             result={"requirementAcceptance": [dict(parameter="长度", actual=0, passed=False),
                                                dict(parameter="直径", passed=None)]})
    evidence = evidence_sources([t])
    plan = compile_plan(path, [{"op": "acceptance", "target": "T1", "columns": ["项目", "读取值", "判定"],
                                "source_ids": ["E1.1"]}], evidence=evidence)
    _, warnings, _ = render(plan, path, tmp_path)
    table = Document(path).tables[0]
    assert len(table.rows) == 3 and table.cell(0, 2).text == "任务验收"
    assert table.cell(1, 0).paragraphs[0].runs[0].bold
    assert table.cell(1, 1).text == "0" and table.cell(1, 2).text == "未通过"
    assert table.cell(2, 2).text == "待确认" and warnings
    with pytest.raises(ValueError):
        compile_plan(path, [{"target": "P4", "new_text": "全部通过", "source_ids": ["E1.1"]}], evidence=evidence)


def test_field_across_runs_and_section(tmp_path):
    path = sample(tmp_path / "x.docx")
    plan = compile_plan(path, [{"target": "P2", "old_text": "待填写", "new_text": "新内容"},
                               {"op": "section", "target": "P5", "section": "第三章 附件", "new_text": "附件正文"},
                               {"target": "S1.header.P1", "new_text": "项目编号：本次"}])
    render(plan, path, tmp_path)
    doc = Document(path)
    assert doc.paragraphs[1].text == "保留新内容"
    assert doc.paragraphs[1].runs[0].bold and doc.paragraphs[1].runs[1].italic
    assert doc.paragraphs[-1].text == "附件正文"
    assert doc.sections[0].header.paragraphs[0].text.endswith("本次")


def test_image_copy_digest_tamper_and_caption(tmp_path):
    path = sample(tmp_path / "x.docx")
    pic = tmp_path / "图.png"
    pic.write_bytes(b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
    body = SimpleNamespace(visual_paths=[pic.name], workspace_path=str(tmp_path), project_path=None)
    images, _, warnings = prepare_assets(body, [], [], {"request": ""}, tmp_path)
    assert not warnings and "I1" in images
    plan = compile_plan(path, [{"op": "image", "image_id": "I1", "target": "P5", "section": "图 1 视图"}], images=images)
    (tmp_path / "I1.png").write_bytes(b"wrong")
    with pytest.raises(ValueError):
        render(plan, path, tmp_path)
    (tmp_path / "I1.png").write_bytes(pic.read_bytes())
    render(plan, path, tmp_path)
    doc = Document(path)
    assert len(doc.inline_shapes) == 1 and doc.paragraphs[-1].text == "图 1 视图"


def test_long_document_and_bad_claim(tmp_path):
    path = tmp_path / "long.docx"
    d = Document()
    for _ in range(180):
        d.add_paragraph("前文"*90)
    d.add_heading("附录", 1)
    d.add_paragraph("最后一段")
    d.save(path)
    plan = data(path)
    assert len(plan.pages) > 2 and "最后一段" in plan.read(len(plan.pages))["template_text"]
    with pytest.raises(ValueError, match="来源"):
        plan.compile([{"target":"P182","new_text":"实测 777 mm"}], "草稿", {}, set())
    with pytest.raises(ValueError, match="占位符"):
        plan.compile([{"target":"P182","new_text":"{{漏填}}"}], "草稿", {}, set())


@pytest.mark.parametrize("request_text,expected", [
    ("参考上次报告，编制一份验收报告", True), ("修改刚才的说明书第二章", True),
    ("按说明书建模", False), ("验收报告怎么写", False), ("不用模板编制设计文档", False)])
def test_intents(request_text, expected):
    assert wants_template(request_text, None, "chat") == expected



def test_bound_numbers_and_conflicting_versions(tmp_path):
    path = sample(tmp_path / "binding.docx")
    t = dict(id="A", kind="solidworks_mcp", plan={}, revision=1, status="completed",
             result={"requirementAcceptance": [dict(parameter="高度", actual=28, passed=True)]})
    evidence = evidence_sources([t])
    plan = compile_plan(path, [{"target": "P4", "new_text": "高度 [[E1.1#1.actual]] mm", "source_ids": ["E1.1"]}],
                        evidence=evidence)
    assert plan["replacements"][0]["new_text"] == "高度 28 mm"
    evidence[0]["evidence"]["artifacts"].append({"file":"part.sldprt","state":"版本冲突"})
    with pytest.raises(ValueError, match="冲突"):
        compile_plan(path, [{"target":"P4","new_text":"全部通过","source_ids":["E1.1"]}], evidence=evidence)


def test_conflicting_edit_and_signed_sample(tmp_path):
    path = sample(tmp_path / "signed.docx")
    with pytest.raises(ValueError, match="重叠"):
        compile_plan(path, [{"op":"rows", "target":"T1", "rows":[["1","2","3"]]},
                            {"target":"T1.R2C1","new_text":"覆盖"}])
    doc = Document(path)
    doc.add_paragraph("签字：测试人员")
    doc.save(path)
    with pytest.raises(ValueError, match="旧签署"):
        compile_plan(path, [{"target":"P2", "new_text":"新项目"}])


def test_old_reference_uses_actual_file(tmp_path):
    doc = sample(tmp_path / "report.docx")
    body = SimpleNamespace(visual_paths=[], workspace_path=str(tmp_path), project_path=None)
    _, reference, _ = prepare_assets(body, [], [], {"request": "参考报告第二章", "reference": doc}, tmp_path)
    text = "".join(row["text"] for row in reference)
    assert "第二章" in text and "第一章" not in text
    assert reference[0]["digest"] == digest(doc)


@pytest.mark.skipif(os.getenv("WPS_LIVE_TEST") != "1", reason="Windows WPS integration")
def test_live_delivery_of_rows_and_revision(tmp_path, monkeypatch):
    import agent_backend as app
    from chat_workflows import route_chat
    from engineering_tasks import TaskStore
    from workflow_routing import WorkflowStep
    from wps_document_workflow import execute_template_document
    from agent_workflows import wps_workflow
    monkeypatch.delenv("WPS_TEMPLATE_ROOT", raising=False)
    uid = library(tmp_path, "零件验收报告")
    original = tmp_path / "templates" / str(uid) / "source.docx"
    original_digest = digest(original)
    store = TaskStore(tmp_path / "store")
    owner = uuid4()
    task = store.create(owner, "A", "source", "solidworks", {"outputTitle":"样本"})
    store.state(task, "completed", result={"requirementAcceptance":[
        {"parameter":"轴径","actual":12,"passed":True},{"parameter":"长度","actual":0,"passed":False}]})
    monkeypatch.setattr(app, "STORE", store)
    monkeypatch.setattr(app, "WPS_ROOT", tmp_path)
    monkeypatch.setattr("wps_document_workflow.ability", lambda fn, *_:fn)
    async def model(query, instructions, *tools, **kwargs):
        actions = {tool.__name__:tool for tool in tools}
        await actions["read_template"]()
        if json.loads(query)["mode"] == "compose":
            changes = [{"target":"P2","new_text":"项目资料"}, {"target":"P4","new_text":"数字验收结果"},
                       {"target":"S1.header.P1","new_text":"项目编号：测试"},
                       {"target":"T1","op":"acceptance","columns":["项目","读取值","判定"],"source_ids":["E1.1"]}]
        else:
            changes = [{"target":"T1.R3C3","new_text":"未通过（复核）"}]
        assert await actions["update_template"](changes, "测试报告") == {"status":"planned"}
        return "已提交"
    monkeypatch.setattr(app, "run_react", model)

    async def generate(text, key, ctx):
        body = app.ChatRequest(user_id=owner, thread_id="A", workspace_path=str(tmp_path), wps_context=ctx,
                               messages=[{"role":"user","content":text}])
        output = await route_chat(body, body.messages[0], SimpleNamespace(key=key),
                                  submitted_steps=[WorkflowStep(action="wps_report", request=text)])
        current = output["engineeringTask"]
        path = Path(current["plan"]["documentPath"])
        result = await execute_template_document(current, path, app.service, app.tool, wps_workflow, None)
        assert result["verified"] and result["quality"]["pages"] >= 1 and result["preview"]
        store.state(current, "completed", result={**result, "savedPath":str(path)})
        return current, path
    first, path = asyncio.run(generate("编制零件验收报告", "one", {"taskIds":[task["id"]]}))
    assert first["plan"]["template"]["id"] == str(uid)
    assert Document(path).tables[0].cell(2,2).text == "未通过"
    previous = digest(path)
    second, path2 = asyncio.run(generate("只改第1表，修改上一份报告", "two", {"baseId":first["id"]}))
    assert Document(path2).tables[0].cell(2,2).text == "未通过（复核）"
    assert second["plan"]["mode"] == "revise" and path != path2
    assert digest(original) == original_digest and digest(path) == previous


def test_failed_delivery_preserves_input_and_service_unavailable_is_draft(tmp_path):
    from contextlib import asynccontextmanager
    from wps_document_workflow import execute_template_document
    path = sample(tmp_path / "draft.docx")
    plan = compile_plan(path, [{"target":"P4", "new_text":"新记录"}])
    task = {"parameters":[], "plan":plan}

    @asynccontextmanager
    async def unavailable(_):
        raise HTTPException(503, "offline")
        yield

    @asynccontextmanager
    async def failed(_):
        raise HTTPException(422, "invalid document")
        yield

    with pytest.raises(HTTPException):
        asyncio.run(execute_template_document(task, path, failed, None, None, None))
    assert digest(path) == plan["documentDigest"]
    state = asyncio.run(execute_template_document(task, path, unavailable, None, None, None))
    assert state["draft"] and not state["preview"] and Document(path).paragraphs[3].text == "新记录"


def test_stale_input_and_conflict_prevent_overwrite(tmp_path):
    path = sample(tmp_path / "v1.docx")
    plan = compile_plan(path, [{"target":"P4", "new_text":"复验"}])
    doc = Document(path)
    doc.add_paragraph("手工追加")
    doc.save(path)
    with pytest.raises(ValueError, match="版本"):
        render(plan, path, tmp_path)
    assert Document(path).paragraphs[-1].text == "手工追加"
