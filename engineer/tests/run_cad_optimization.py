"""Fixed concept proposals, real CAD publication and independent file audit."""
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from test_cad_plate_concepts import proposals
REQUEST = "用 AutoCAD 设计一块 32 × 18 × 1.2 cm 的双路走线安装板，四角安装接口固定，孔阵列两列两排，孔心距相邻两边均为 25 mm，孔、窗、板边间净距至少 12 mm，比较两种开窗方案，给出剖视和安装孔详图。"


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-opt-plates-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root / "engineering")

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        priorities = ["volume","windowPerimeter","gap"] if index==0 else ["windowPerimeter","volume","gap"]
        comparison = await calls["compare_plates"](*proposals(),optimization=dict(priorities=priorities,step_mm=5,steps=2))
        assert comparison.get("ready"),comparison
        row = next(r for r in comparison["candidates"] if r["token"]==comparison["recommended"])
        assert row["name"]==comparison["candidates"][index]["name"]
        assert not store.list(owner,str(index))
        result = await calls["create_drawing"](plate_choice=dict(token=row["token"],reason=reason),
                                                output_title=row["name"])
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", planner)):
        for index,reason in enumerate(["同材料下优先减重，接受较长的窗口周长。","优先缩短窗口总周长，允许增加剩余体积。"]):
            request = app.ChatRequest(user_id=owner,thread_id=str(index),workspace_path=str(root),
                                      messages=[dict(role="user",content=REQUEST+"保持通道和窗口中心，窗口每边可调10毫米，步长5毫米。"+reason)])
            response = await app.invoke_request(request,app.chat)
            task = response["engineeringTask"]
            assert task["plan"]["plateComparison"]["reason"] == reason
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            check, = [r for r in done["result"]["requirements"] if r["kind"]=="annotation_check"]
            print("M layout",check,flush=True)
            metrics, = [r for r in done["result"]["requirements"] if r["kind"]=="plate_metrics_relation"]
            print("M metrics",metrics,flush=True)
            assert metrics["passed"]
            clause = done["result"]["requestEvidence"]["rows"][0]
            assert clause["status"] == "部分关联" and "双路走线安装板" in clause["uncovered"], clause
            assert any(p["status"]=="已核实" and p["text"]=="32 × 18 × 1.2 cm" for p in clause["parts"])
            checks = [r for r in done["result"]["requestEvidence"]["rows"][1:] if r.get("readings")]
            assert len(checks) == 4 and all(r["status"] == "已核实" for r in checks), checks
            assert sum(bool(r.get("decision")) for r in checks) == 1
            print("M pattern", [r["readings"] for r in checks], flush=True)
            print("M evidence",clause["readings"],clause["uncovered"],flush=True)
            assert check["passed"],check
            assert (await verify_dwg(done))[0]=="passed"
            print("M verified",index,check,flush=True)


if __name__=="__main__":
    asyncio.run(main())
