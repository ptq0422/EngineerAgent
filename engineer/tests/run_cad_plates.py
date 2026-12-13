"""Fixed concept proposals, real CAD publication and independent file audit."""
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from test_cad_plate_concepts import proposals
REQUEST = "用 AutoCAD 设计一块双路走线安装板，外形320×180毫米，厚12毫米，四角安装接口固定，比较两种开窗方案，给出剖视和安装孔详图。"


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-plates-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        comparison = await calls["compare_plates"](*proposals())
        assert comparison.get("ready"),comparison
        row = comparison["candidates"][index]
        assert not store.list(owner,str(index))
        result = await calls["create_drawing"](plate_choice=dict(token=row["token"],reason=reason),
                                                output_title=row["name"])
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", planner)):
        for index,reason in enumerate(["优先两路之间的横向调整空间。","优先分隔两路走线，保留中央连接材料。"]):
            request = app.ChatRequest(user_id=owner,thread_id=str(index),workspace_path=str(root),
                                      messages=[dict(role="user",content=REQUEST)])
            response = await app.invoke_request(request,app.chat)
            task = response["engineeringTask"]
            assert task["plan"]["plateComparison"]["reason"] == reason
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            check, = [r for r in done["result"]["requirements"] if r["kind"]=="annotation_check"]
            assert check["passed"], check
            assert (await verify_dwg(done))[0]=="passed"
            print("M verified",index,check,flush=True)


if __name__=="__main__":
    asyncio.run(main())
