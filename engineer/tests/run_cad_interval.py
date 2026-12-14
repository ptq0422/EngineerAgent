"""Opt-in integration with fixed model input and real CAD and WPS execution."""
import asyncio
from base64 import b64encode
from functools import partial
from io import BytesIO
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from docx import Document
from openpyxl import load_workbook

from run_cad_request_audit import ROOT, app, runtime, TaskStore, fixed_planner
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-interval-"))
    print("M root", root, flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def submit(text, drawing=None, content=None, question=False, history=()):
        ids = []
        if content:
            uploaded = await app.extract_chat_attachment(app.ChatAttachment(
                user_id=owner, name="M-01.xlsx", content_base64=b64encode(content).decode()))
            ids.append(uploaded["attachmentId"])
        request = app.ChatRequest(user_id=owner, thread_id="interval", workspace_path=str(root),
            active_dwg=drawing, attachment_ids=ids, messages=[*history, dict(role="user", content=text)])
        response = await app.invoke_request(request, app.chat)
        if question:
            assert not response.get("engineeringTasks") and not response.get("engineeringTask")
            return response["workflowClarification"]["groups"][0]["questions"][0]["prompt"]
        task = response["engineeringTask"]
        assert task["status"] == "awaiting_confirmation"
        await runtime.execute_task(store.confirm(owner, task["id"], task["revision"]))
        done = store.get(owner, task["id"])
        assert done["status"] == "completed", done.get("error")
        if done["kind"] == "create":
            current = await verify_dwg(done)
            print("M verified", text, current, flush=True)
            assert current[0] == "passed"
        return done

    conflict = False
    centered = False

    async def architectural(query, instructions, *tools, **kwargs):
        assert "cad_request_contract" in query
        calls = {tool.__name__: tool for tool in tools}
        if "resize_hosted_opening" in calls:
            if conflict:
                result = await calls["resize_hosted_opening"](opening_id="window", start_margin_mm=900,
                                                             end_margin_mm=1300, width_mm=2000)
                assert result["status"] == "awaiting_user"
                return "请确认"
            result = await calls["resize_hosted_opening"](opening_id="window", start_margin_mm=900, end_margin_mm=1300)
        else:
            result = await calls["create_drawing"](output_title="沿墙定位", plan={
                "unit":"mm", "views":[{"id":"plan", "kind":"top"}],
                "operations":[{"id":"wall_length","kind":"anchored_dimension","inputs":{
                    "anchors":["wall.start_cap:start","wall.end_cap:start"]},"parameters":{"axis":"y"}}],
                "features":[{"id":"wall","kind":"wall","view":"plan",
                             "geometry":{"points":[[100,200],[100,4200]],"thickness":200}},
                            {"id":"window","kind":"window_opening","view":"plan",
                             "geometry":{"wall":"wall","axis_layout":{"centered":centered},"width":1000,"dimension":True}}]})
            if not centered:
                assert result["status"] == "awaiting_user", result
                return "请确认"
        assert result.get("status") == "planned", result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", partial(fixed_planner, axis_layout=True))):
        original = (ROOT.parent / "outputs/P3-M01/01原版/M-01.xlsx").read_bytes()
        first = await submit("用 AutoCAD 新建八孔底板二维图纸", content=original)
        assert any(r["kind"] == "axis_layout_relation" and r["passed"] for r in first["result"]["requirements"])
        book = load_workbook(BytesIO(original))
        book["CAD 验收"]["G4"] = 400
        buffer = BytesIO()
        book.save(buffer)
        revised = await submit("按新版 Excel 更新当前图纸，增加一列，保持左右孔心边距",
                               first["result"]["cadId"], buffer.getvalue())
        contracts = revised["plan"]["requestContract"]["requests"]
        assert revised["plan"]["requestEvidence"]["counts"]["待实测"] == 4
        counts = revised["result"]["requestEvidence"]["counts"]
        assert counts["已核实"] == counts["历史版本"] == 4, counts
        assert len(contracts) == 2 and all(len(c["documents"]) == 4 for c in contracts)
        assert contracts[0]["documents"][0]["source_sha256"] != contracts[1]["documents"][0]["source_sha256"]
        impact = revised["plan"]["revisionImpact"]
        assert {"holes_9", "holes_10"} <= set(impact["objects"]["added"]) & set(impact["outputs"]["added"])
        assert "plate" in impact["objects"]["changed"]
        print("M plate impact", impact["views"], flush=True)
        result = revised["result"]
        diff = result["revisionComparison"]
        assert diff["status"] == "passed" and {"holes_9", "holes_10"} <= set(diff["added"])
        assert all(f"holes_{i}" in diff["kept"] for i in range(1, 9))
        assert [m["actual"] for m in diff["measures"]] == [400, [40, 40, 80]]
        handles = dict(result["geometryHandles"])
        saved = await read_saved_geometry(Path(result["savedPath"]), set(handles.values()))
        centers = {tuple(saved[handles[f"holes_{i}"]]["center"]) for i in range(1, 11)}
        assert centers == {(x,y) for x in (40,120,200,280,360) for y in (35,145)}
        assert len(revised["plan"]["parameterTargets"]["features.holes.geometry.diameter"]) == 10
        assert saved[handles["width"]]["measurement"] == 400
        assert saved[handles["section.cut_line"]]["end"][0] == 400
        report = await submit("根据当前图纸生成 WPS 验收报告", result["cadId"])
        paragraphs = " ".join(p.text for p in Document(report["result"]["savedPath"]).paragraphs)
        assert "孔数由 8 增至 10" in paragraphs and "两版 DWG 实测变化" in paragraphs
        with patch.object(app, "run_react", architectural):
            count = len(store.list(owner, "interval"))
            prompt = await submit("用 AutoCAD 新建带窗墙体二维工程图，窗宽1000毫米，位置待定", question=True)
            assert "起侧边距" in prompt and "3000" in prompt, prompt
            assert len(store.list(owner, "interval")) == count
            print("M missing datum", prompt, flush=True)
            centered = True
            wall = await submit("用 AutoCAD 新建带窗墙体二维工程图，窗洞沿墙居中")
            assert any(r["kind"] == "axis_layout_relation" and r["passed"] for r in wall["result"]["requirements"])
            conflict = True
            before = Path(wall["result"]["savedPath"]).read_bytes()
            count = len(store.list(owner, "interval"))
            disputed = "修改当前图纸，距墙起点900、终点1300毫米，同时要求洞宽 2000 mm。"
            prompt = await submit(disputed, wall["result"]["cadId"], question=True)
            assert "1800 mm" in prompt and "2000 mm" in prompt
            assert len(store.list(owner, "interval")) == count
            assert before == Path(wall["result"]["savedPath"]).read_bytes()
            print("M clarification", prompt, flush=True)
            conflict = False
            history = [dict(role="user", content=disputed), dict(role="assistant", content=app.WORKFLOW_CONFIRMATION + prompt)]
            shifted = await submit("撤销 2000 mm 的洞宽要求。修改当前图纸，窗洞距墙起点900毫米、距墙终点1300毫米，墙长和墙厚保持不变",
                                   wall["result"]["cadId"], history=history)
            captured = shifted["plan"]["requestContract"]["requests"][-1]
            assert captured["turns"][0] == disputed and len(captured["turns"]) == 2
            assert sum("withdrawnBy" in row for row in captured["clauses"]) == 1
            impact = shifted["plan"]["revisionImpact"]
            assert impact["objects"]["changed"] == ["window"]
            assert impact["parents"]["wall"] == "window" and impact["parents"]["wall_length"] == "wall"
            assert "window.width" in impact["outputs"]["changed"]
            # Compiled outputs include annotation scale and label placement.
            # Check the actual witnesses and allow only these layout differences.
            def wall_dimension(task):
                p = task["plan"]
                name, params = p["calls"][p["callOutputs"].index("wall_length")]
                assert name == "dimension_create"
                return {**params, "points":params["points"][:2], "annotation_scale":None}
            assert wall_dimension(wall) == wall_dimension(shifted)
            assert "wall_length" not in impact["objects"]["changed"]
            print("M window impact", impact, flush=True)
            out = shifted["result"]
            diff = out["revisionComparison"]
            assert diff["status"] == "passed" and "wall_length" in diff["kept"]
            assert diff["measures"][0]["actual"] == [900, 1800, 1300]
            assert len(diff["changed"]) == 9 and "window.width" in diff["changed"]
            from cad_trace_report import task_section
            html = task_section(shifted, None)
            assert "window.width" in html and "逐条需求核对" in html
            assert shifted["result"]["requestEvidence"]["counts"]["已撤销"] == 1
            measured = [row for row in out["requestEvidence"]["rows"] if row.get("measured")]
            assert len(measured) == 2 and all(row["status"] == "已核实" for row in measured), measured
            assert "墙长 · 实测" in html and "墙厚 · 实测" in html
            handles = dict(out["geometryHandles"])
            saved = await read_saved_geometry(Path(out["savedPath"]), set(handles.values()))
            assert abs(saved[handles["wall_length"]]["measurement"] - 4000) < 1e-6
            assert abs(saved[handles["window.width"]]["measurement"] - 1800) < 1e-6
            assert saved[handles["window.glazing_a"]]["start"][1] == 1100
            assert saved[handles["window.glazing_a"]]["end"][1] == 2900
    print("M interval verified", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
