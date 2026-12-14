"""Fixed concept proposals, real CAD publication and independent file audit."""
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from test_cad_equipment_concepts import proposals
REQUEST = "用 AutoCAD 为14米乘10米的车间做设备布置概念图，南侧入口居中宽2米，清洗、检测、装配、包装各一台，检修区深1600毫米，通道净宽1200毫米。自行设计。"


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-preferences-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        neutral = await calls["compare_equipment"](*proposals())
        assert neutral["ready"]
        # A named preference can already be grounded before tool metadata is supplied.
        expected = neutral["candidates"][index]["token"] if goal else None
        assert neutral["recommended"] == expected
        pref = dict(objective="total",quote=goal) if index==0 else dict(objective="device",device="检测台",quote=goal)
        comparison = await calls["compare_equipment"](*proposals(),preference=pref) if goal else neutral
        assert comparison.get("ready"),comparison
        row = comparison["candidates"][index if goal else 0]
        if goal:
            assert row["token"]==comparison["recommended"]
        assert not store.list(owner,str(index))
        result = await calls["create_drawing"](equipment_choice=dict(token=row["token"],reason=reason),
                                                output_title=row["name"] if goal else "无指定偏好")
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", planner)):
        for index,(goal,reason) in enumerate([
            ("优先缩短各条检修路线的总距离","合计少走 1.6 米，接受检测台路线增加 3.9 米。"),
            ("优先缩短到检测台的距离","检测台近 3.9 米，接受合计多走 1.6 米。"),
            ("","未指定偏好，本次自行选择双列对向，三台设备的路线较短，但检测台多走 3.9 米。")]):
            request = app.ChatRequest(user_id=owner,thread_id=str(index),workspace_path=str(root),
                                      messages=[dict(role="user",content=REQUEST+"比较两种不同布置。"+goal+"。")])
            response = await app.invoke_request(request,app.chat)
            task = response["engineeringTask"]
            assert task["plan"]["equipmentComparison"]["reason"] == reason
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            check, = [r for r in done["result"]["requirements"] if r["kind"]=="annotation_check"]
            print("M layout",check,flush=True)
            assert check["passed"], check
            decisions = [r for r in done["result"]["requestEvidence"]["rows"] if r.get("decision")]
            assert len(decisions)==1+bool(goal) and all(r["status"]=="已核实" for r in decisions), decisions
            print("M decisions",[r["readings"] for r in decisions],flush=True)
            assert any(r["kind"]=="equipment_access_relation" and r["passed"] for r in done["result"]["requirements"])
            print("M distances",next(r["actual"] for r in done["result"]["requirements"] if r["kind"]=="equipment_access_relation"))
            assert (await verify_dwg(done))[0]=="passed"
            print("M verified",index,check,flush=True)


if __name__=="__main__":
    asyncio.run(main())
