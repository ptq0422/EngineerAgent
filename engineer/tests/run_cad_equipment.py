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
    root = Path(tempfile.mkdtemp(prefix="EA-equipment-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        comparison = await calls["compare_equipment"](*proposals())
        assert comparison.get("ready"),comparison
        row = comparison["candidates"][index]
        assert not store.list(owner,str(index))
        result = await calls["create_drawing"](equipment_choice=dict(token=row["token"],reason=reason),
                                                output_title=row["name"])
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", planner)):
        for index,reason in enumerate(["采用两列对向布置，保留中央区域。","三台设备沿北侧布置，包装台靠近入口。"]):
            request = app.ChatRequest(user_id=owner,thread_id=str(index),workspace_path=str(root),
                                      messages=[dict(role="user",content=REQUEST)])
            response = await app.invoke_request(request,app.chat)
            task = response["engineeringTask"]
            assert task["plan"]["equipmentComparison"]["reason"] == reason
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            check, = [r for r in done["result"]["requirements"] if r["kind"]=="annotation_check"]
            print("M layout",check,flush=True)
            assert check["passed"], check
            assert any(r["kind"]=="equipment_access_relation" and r["passed"] for r in done["result"]["requirements"])
            assert (await verify_dwg(done))[0]=="passed"
            print("M verified",index,check,flush=True)


if __name__=="__main__":
    asyncio.run(main())
