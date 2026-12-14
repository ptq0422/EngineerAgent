"""Opt-in synthetic task. Real planner, restricted CAD-only tool set and real DWG."""
import asyncio
import json
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from agent_react import run_react


REQUEST = ("用 AutoCAD 新建一张样品制备区设备平面布置图。东西长16米，南北宽11米，南边正中入口宽3米，"
           "通道净宽1.5米。清洗台、制样台、封装台各一台，每台宽3米深2米，正面检修区深2米。"
           "自行设计。比较两种不同布置。制样台的检修路线越短越好。选出一案绘制并说明取舍。")


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-cadmodel-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root/"engineering")

    async def restricted(query,instructions,*tools,**kwargs):
        context = json.loads(query)
        data = dict(request=REQUEST,cad_request_contract=context["cad_request_contract"])
        allowed = [t for t in tools if t.name in ("compare_equipment","create_drawing")]
        return await run_react(json.dumps(data,ensure_ascii=False),instructions,*allowed,**kwargs)

    with (patch.object(app,"DATA",root),patch.object(app,"STORE",store),
          patch.object(runtime,"STORE",store),patch.object(runtime,"open_published_geometry",AsyncMock()),
          patch.object(app,"drawing_unit",AsyncMock(return_value=None)),patch.object(app,"run_react",restricted)):
        body = app.ChatRequest(user_id=owner,model_profile="gpt-6.2-sol",thread_id="sample",workspace_path=str(root),
                               messages=[dict(role="user",content=REQUEST)])
        response = await app.invoke_request(body, app.chat)
        task = response.get("engineeringTask")
        if not task:
            print("M no draft",response.get("text","")[:220])
            raise AssertionError("no draft")
        plan = task["plan"]
        report = plan["equipmentComparison"]
        print("M selected",report["reason"],report.get("requestReview"),flush=True)
        assert report["selected"] in report["requestReview"]["eligible"]
        assert {d["name"] for d in report["site"]["devices"]}=={"清洗台","制样台","封装台"}
        assert len(report["candidates"])==2 and Path(plan["outputFolder"]).resolve()==root.resolve()
        await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
        done = store.get(owner,task["id"])
        assert done["status"]=="completed",done.get("error")
        result = done["result"]
        print("M counts",result["requestEvidence"]["counts"])
        assert next(r for r in result["requirements"] if r["kind"]=="annotation_check")["passed"]
        for text in ("制样台的检修路线越短越好","比较两种不同布置"):
            assert any(r["text"]==text and r["status"]=="已核实" for r in result["requestEvidence"]["rows"])
        state,detail = await verify_dwg(done)
        print("M DWG",state,detail)
        assert state=="passed"


if __name__=="__main__":
    asyncio.run(main())
