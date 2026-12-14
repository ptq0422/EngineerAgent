"""Fixed concept proposals, real CAD publication and independent file audit."""
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from test_cad_layout_concepts import layouts
REQUEST = "用 AutoCAD 画一套住宅，外轮廓面积 130 平方米，东西长 13 米，南北宽 10 米，墙厚 16 cm，门宽 850 mm，窗宽 1.5 米，自行设计门窗位置。入户先到玄关，只允许经过走廊和客餐厅去其他房间，卧室不得作为必经通道，主卧和书房都要有外窗，比较两种不同布局。"
spec=dict(entry="玄关",transit=["走廊","客餐厅"],windows=["主卧","次卧","书房","客餐厅","厨房"],thickness=160,door_width=850,window_width=1500)


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-refined-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        comparison = await calls["compare_layouts"](layouts=layouts(),refinement=spec)
        assert comparison.get("ready"),comparison
        row = comparison["candidates"][index]
        assert not store.list(owner,str(index))
        result = await calls["create_drawing"](layout_choice=dict(token=row["token"],reason=reason),
                                                output_title=row["name"])
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", planner)):
        for index,reason in enumerate(["三间安静空间从同一走廊进入，减少对客餐厅的穿行。","按最远过门数相同后比较总过门数，优先选择公共路径更短的方案。"]):
            request = app.ChatRequest(user_id=owner,thread_id=str(index),workspace_path=str(root),
                                      messages=[dict(role="user",content=REQUEST)])
            response = await app.invoke_request(request,app.chat)
            task = response["engineeringTask"]
            assert task["plan"]["layoutComparison"]["reason"] == reason
            assert task["plan"]["requestEvidence"]["counts"].get("待实测") == 11, task["plan"]["requestEvidence"]
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            check, = [r for r in done["result"]["requirements"] if r["id"]=="layout:access"]
            print("M layout",[r for r in done["result"]["requirements"] if r["kind"]=="annotation_check"],flush=True)
            assert any(r["kind"]=="annotation_check" and r["passed"] for r in done["result"]["requirements"])
            assert check["passed"] and (await verify_dwg(done))[0]=="passed"
            measured = [row for row in done["result"]["requestEvidence"]["rows"] if row.get("readings")]
            print("M readings", [r["readings"] for r in measured], flush=True)
            assert len(measured) == 11 and all(r["status"] == "已核实" for r in measured)
            assert sum(bool(r.get("decision")) for r in measured) == 5
            print("M verified",index,check,flush=True)


if __name__=="__main__":
    asyncio.run(main())
