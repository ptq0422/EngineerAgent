"""Opt-in open-ended CAD trials. Isolated new drafts, no access to external design sources."""
import argparse
import asyncio
import json
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_plan_audit import verify_dwg
from agent_react import run_react

CASES = {
    "A": "用 AutoCAD 画一只复古怀表的正面外观，自己设计。",
    "B": "用 AutoCAD 画一幅小剧场舞台正立面概念图。台口宽8000毫米、高4500毫米，做左右对称的侧幕、上方横幕和分层布景，标出台口净宽和净高。其余自行设计。",
    "C": "用 AutoCAD 设计一款桌面两分频音箱，画正视图和侧视图。箱体外形宽240、高400、深280毫米。正面高音和低音单元共用竖直中心线，外径分别为80和160毫米，圆心相距155毫米。请自己设计边框、装饰圈与脚垫。标出箱体三向尺寸及两单元中心距，保留清楚的比例与层次。",
}


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.parse_args()
    passed = set()
    root = Path(tempfile.mkdtemp(prefix="EA-open64-"))
    print("M root",root,flush=True)
    owner = uuid4()
    store = TaskStore(root/"engineering")

    async def restricted(query,instructions,*tools,**kwargs):
        context = json.loads(query)
        data = dict(request=text, cad_request_contract=context["cad_request_contract"])
        for k in ("last_cad_planning_error","draft_revision","draft_related_objects"):
            if k in context:
                data[k] = context[k]
        allowed = [t for t in tools if t.name in ("create_drawing","read_drawing_draft","patch_drawing_draft")]
        return await run_react(json.dumps(data,ensure_ascii=False),instructions,*allowed,**kwargs)

    with (patch.object(app,"DATA",root),patch.object(app,"STORE",store),
          patch.object(runtime,"STORE",store),patch.object(runtime,"open_published_geometry",AsyncMock()),
          patch.object(app,"drawing_unit",AsyncMock(return_value=None)),patch.object(app,"run_react",restricted)):
        for key,text in CASES.items():
            print("M start",key,flush=True)
            body = app.ChatRequest(user_id=owner,model_profile="gpt-6.2-sol",thread_id=key,workspace_path=str(root),
                                   messages=[dict(role="user",content=text)])
            try:
                response = await app.invoke_request(body, app.chat)
                task = response.get("engineeringTask")
                if not task:
                    print("M no draft",key,response.get("text","")[:220],flush=True)
                    continue
                plan = task["plan"]
                assert task["kind"]=="create" and Path(plan["outputFolder"]).resolve()==root.resolve()
                print("M planned",key,len(plan["calls"]),flush=True)
                await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
                done = store.get(owner,task["id"])
                if done["status"]!="completed":
                    print("M incomplete",key,done["status"],str(done.get("error"))[:180],flush=True)
                    continue
                state,detail = await verify_dwg(done)
                print("M DWG",key,state,detail,flush=True)
                checks = done["result"]["requirements"]
                if (state=="passed" and any(c["kind"]=="annotation_check" for c in checks)
                        and all(c.get("passed") is True for c in checks)):
                    passed.add(key)
                print("M warnings",key,[r["actual"] for r in done["result"]["requirements"]
                                        if not r.get("passed")][:3],flush=True)
            except Exception as exc:
                print("M exception",key,type(exc).__name__,str(exc)[:180],flush=True)
    if passed != set(CASES):
        raise SystemExit(1)


if __name__=="__main__":
    asyncio.run(main())
