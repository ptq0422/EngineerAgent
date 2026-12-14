"""Fixed planning inputs, real workbook ingestion, confirmation and DWG readback."""
import asyncio
from base64 import b64encode
from io import BytesIO
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from openpyxl import Workbook
from starlette.exceptions import HTTPException
from run_cad_request_audit import app, runtime, TaskStore
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-decisions-"))
    print("M root", root, flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def model(query, instructions, *tools, **kwargs):
        create = next(tool for tool in tools if tool.__name__ == "create_drawing")
        param = dict(id="d", label="孔径", unit="mm",
                     evidence=[dict(source_id=1, cell="A2", qualifier="minimum"),
                               dict(source_id=1, cell="A3", qualifier="maximum")])
        if mode in {"axis","bounded"}:
            param["label"] = "孔距"
            layout = dict(columns=4, centered=True)
            if mode == "axis":
                layout.update(start_margin=9,end_margin=9)
            result = await create(output_title=mode, plan={
                "unit":"mm","views":[{"id":"front","kind":"front"}],
                "features":[dict(id="plate",kind="rectangle",view="front",geometry=dict(width=60,height=32)),
                            dict(id="holes",kind="hole_pattern",view="front",
                                 geometry=dict(diameter=6,grid=dict(y=[10,22]),axis_layout=layout))],
                "hole_patterns":[dict(id="pattern",outline="plate",holes=["holes"],count=8)]},
                source_parameters=[param],parameter_bindings={"hole_patterns.pattern.pitch_x":"d"})
            assert result["status"] in {"planned","awaiting_user"},result
            return "已处理"
        if mode in {"design","delegated"}:
            param["design_choice"] = dict(value=16, reason="取上下限中点，保留相同调整余量")
        params = [param]
        if mode == "coupled":
            params.extend([dict(id="other", label="右孔径", unit="mm", evidence=param["evidence"]),
                           dict(id="total", label="总径", unit="cm", evidence=[dict(source_id=1, cell="A5")])])
        if mode == "relation":
            params.append(dict(id="r", label="半径", unit="cm", evidence=[dict(source_id=1, cell="A4")]))
        holes = {"bore":"d"}
        if mode == "coupled":
            holes["right"] = "other"
        await create(output_title=mode, plan={
            "unit":"mm", "features":[{"id":key,"kind":"circle","geometry":{"center":[50+60*i,30]}}
                                      for i,key in enumerate(holes)],
            "operations":[{"id":"diameter"+key,"kind":"hole_diameter_dimension","inputs":{"feature_refs":[key]}}
                          for key in holes]},
            source_parameters=params, parameter_bindings={f"features.{key}.geometry.diameter":p for key,p in holes.items()})
        return "已处理"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", model)):
        for mode, high, target in [("derived",12,12), ("confirmed",20,14), ("design",20,16), ("relation",20,18), ("coupled",20,14), ("axis",20,14), ("bounded",20,14), ("delegated",20,16)]:
            book = Workbook()
            for row in [("数值","单位"),(12,"mm"),(high,"mm"),(0.9,"cm"),(3,"cm")]:
                book.active.append(row)
            data = BytesIO()
            book.save(data)
            attachment = await app.extract_chat_attachment(app.ChatAttachment(
                user_id=owner, name="范围.xlsx", content_base64=b64encode(data.getvalue()).decode()))
            ids = [attachment["attachmentId"]]
            text = "用 AutoCAD 按附件上下限新建单孔二维图纸，标注孔径。"
            if mode == "relation":
                text += "参数关系：孔径=2×半径。"
            if mode == "coupled":
                text = "用 AutoCAD 按附件新建双孔图纸并标注。参数关系：总径=孔径+右孔径。"
            if mode in {"axis","bounded"}:
                text = "用 AutoCAD 新建60毫米宽的四列居中孔阵列，孔径6毫米，孔距按附件范围。"
                if mode == "axis":
                    text += "左右孔心边距各9毫米。"
            if mode == "delegated":
                text += "自行设计。"
            messages = [dict(role="user", content=text + ("孔径由你决定。" if mode=="design" else ""))]

            async def ask():
                request = app.ChatRequest(user_id=owner, thread_id=mode, workspace_path=str(root),
                                          attachment_ids=ids, messages=messages)
                return await app.invoke_request(request, app.chat)

            response = await ask()
            if mode in {"confirmed","coupled","bounded"}:
                assert not store.list(owner, mode)
                confirmation = response["workflowClarification"]
                ids = confirmation["cadAttachmentIds"]
                group, = confirmation["groups"]
                q, = group["questions"]
                if mode == "coupled":
                    assert "上限 18 mm" in q["prompt"], q
                if mode == "bounded":
                    assert "上限 18 mm（不含）" in q["prompt"],q
                print("M question",q["prompt"],flush=True)
                messages += [dict(role="assistant", content=response["text"]),
                             dict(role="user", content=f"工程确认单答复\n{group['title']}\n{q['label']}（{q['prompt']}）：1.4 cm")]
                saved_ids, ids = ids, []
                try:
                    await ask()
                except HTTPException as exc:
                    assert exc.status_code == 422 and "原参数附件缺失" in exc.detail
                else:
                    raise AssertionError("missing attachment did not stop planning")
                ids = saved_ids
                response = await ask()
            task = response["engineeringTask"]
            decision = task["plan"]["drawingParameters"][0]
            assert decision["origin"] == {"coupled":"confirmed","bounded":"confirmed","axis":"relation","delegated":"design"}.get(mode,mode) and decision["value"] == target
            if mode == "delegated":
                assert task["plan"]["designBasis"]["grant"]
            if mode == "axis":
                assert decision["originLabel"] == "按本方案推导"
                assert any(i["label"]=="左孔心边距" and i["origin"]=="用户指定" for i in task["plan"]["designBasis"]["inputs"])
            await runtime.execute_task(store.confirm(owner, task["id"], task["revision"]))
            done = store.get(owner, task["id"])
            assert done["status"] == "completed", done.get("error")
            result = done["result"]
            h = dict(result["geometryHandles"])
            facts = await read_saved_geometry(Path(result["savedPath"]), set(h.values()))
            if mode in {"axis","bounded"}:
                assert any(r["kind"]=="axis_layout_relation" and r["passed"] for r in result["requirements"])
                xs = [facts[h[f"holes_{i}"]]["center"][0] for i in range(1,9)]
                assert xs == [9,23,37,51]*2,xs
                assert (await verify_dwg(done))[0] == "passed"
                print("M verified",mode,xs,flush=True)
                continue
            assert abs(2*facts[h["bore"]]["radius"]-target)<1e-6
            assert abs(facts[h["diameterbore"]]["measurement"]-target)<1e-6
            if mode == "coupled":
                assert abs(2*facts[h["right"]]["radius"]-16)<1e-6
                assert abs(facts[h["diameterright"]]["measurement"]-16)<1e-6
            assert (await verify_dwg(done))[0] == "passed"
            print("M verified", mode, target, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
