"""Fixed candidate integration and read-only clause challenges on real saved drawings."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from run_cad_request_audit import app, runtime, TaskStore
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg
from cad_relations import evaluate_relation
from cad_request_contract import attach_contract, capture_request
from cad_request_decisions import bind_decisions
from cad_request_dimensions import bind_dimensions, KIND
from cad_request_semantics import bind_proposals
from cad_request_evidence import assess_request
from cad_request_trace import attach_trace

MANIFEST = Path(__file__).with_name("p61_generalization.json")
CASES = json.loads(MANIFEST.read_text(encoding="utf8"))


async def compare(key, tools, route_quote="优先缩短入口到投影柜检修区中心的路线"):
    if key == "A":
        def layout(name, split, depth):
            zones = [("接待厅",0,0,12000,depth),("绘图区",0,depth,split,10000-depth),
                     ("资料室",split,depth,2500,10000-depth),
                     ("讨论室",split+2500,depth,9500-split,10000-depth)]
            return dict(name=name,width=12000,height=10000,zones=[
                dict(name=n,x=x,y=y,width=w,height=h) for n,x,y,w,h in zones])
        result = await tools["compare_layouts"](
            layouts=[layout("宽绘图区",6000,4000),layout("宽讨论室",4500,4500)],
            refinement=dict(entry="接待厅",transit=["接待厅"],windows=["绘图区","讨论室"],
                            thickness=150,door_width=1000,window_width=1800))
        return result,"layout_choice",0,"绘图区较宽，接待厅直达三个房间。"
    if key == "B":
        site = dict(width=420,height=240,thickness=14,inset_x=32,inset_y=32,diameter=18,min_gap=16,
                    passages=[dict(x=x,y=80,width=80,height=80) for x in (65,275)])
        options = [dict(name="贯通长窗",windows=[dict(x=55,y=70,width=310,height=100)]),
                   dict(name="分离双窗",windows=[dict(x=x,y=70,width=100,height=100) for x in (55,265)])]
        result = await tools["compare_plates"](site,options,optimization=dict(
            priorities=["windowPerimeter","volume","gap"],step_mm=5,steps=2))
        return result,"plate_choice",1,"双窗周长为640毫米，优于长窗的740毫米。"
    names = ["投影柜","音频柜","控制台"]
    site = dict(width=18000,height=12000,entry_x=9000,entry_width=3000,aisle=1600,
                devices=[dict(name=n,width=3000,depth=2000,service=2000) for n in names])
    def equipment(name, points):
        return dict(name=name,placements=[dict(name=n,x=x,y=y,face="south")
                                          for n,(x,y) in zip(names,points)])
    front,west,east = (7500,4000),(2000,9000),(13000,9000)
    result = await tools["compare_equipment"](site,[
        equipment("投影柜靠前",[front,west,east]),equipment("控制台靠前",[east,west,front])],
        preference=dict(objective="device",device="投影柜",quote=route_quote))
    return result,"equipment_choice",0,"投影柜检修中心距离入口3米。"


async def publish(root, cases=CASES, planner_compare=compare):
    store = TaskStore(root/"engineering")
    owner = uuid4()

    async def planner(query,instructions,*tools,**kwargs):
        calls = {t.__name__:t for t in tools}
        batch,field,index,reason = await planner_compare(key,calls, **case.get("compare_args", {}))
        assert batch.get("ready"),batch
        choice = dict(token=batch["candidates"][index]["token"],reason=reason)
        result = await calls["create_drawing"](**{field:choice},output_title=case["title"], **case.get("tool_args", {}))
        assert result.get("status")=="planned",result
        return "已提交"

    with (patch.object(app,"DATA",root),patch.object(app,"STORE",store),
          patch.object(runtime,"STORE",store),patch.object(runtime,"open_published_geometry",AsyncMock()),
          patch.object(app,"drawing_unit",AsyncMock(return_value=None)),
          patch.object(app,"ability",lambda fn,*_:fn),patch.object(app,"run_react",planner)):
        for key,case in cases.items():
            request = app.ChatRequest(user_id=owner,thread_id=key,workspace_path=str(root),
                                      messages=[dict(role="user",content=case["prompt"])])
            task = (await app.invoke_request(request,app.chat))["engineeringTask"]
            await runtime.execute_task(store.confirm(owner,task["id"],task["revision"]))
            done = store.get(owner,task["id"])
            assert done["status"]=="completed",done.get("error")
            print("M DWG",key,done["result"]["requestEvidence"]["counts"],flush=True)


def challenge(key, text, original, facts, suggestion=None):
    # Keep the area denominator required for replay of the architectural candidates.
    prefix = "外轮廓面积120平方米。" if key=="A" else ""
    plan = dict(original,requirements=[r for r in original["requirements"] if r["kind"]!=KIND])
    attach_contract(plan,capture_request([prefix+text]))
    try:
        rules = bind_dimensions(plan)+bind_decisions(plan)
        plan["requirements"].extend(rules)
        if suggestion:
            clause = plan["requestContract"]["requests"][0]["clauses"][-1]["id"]
            bind_proposals(plan, [dict(clause=clause, **suggestion)])
            rules = [r for r in plan["requirements"] if r["kind"] == KIND]
    except ValueError as exc:
        if not str(exc).startswith(("选案不满足原文", "原始需求「")):
            raise
        return "拦截",str(exc)
    attach_trace(plan,prefix+text)
    result = dict(verified=True,requirements=[])
    for rule in rules:
        ok,detail = evaluate_relation(rule,facts)
        if not ok:
            return "复核失败",detail
        result["requirements"].append(dict(kind=KIND,id=rule["id"],passed=ok,actual=detail))
    rows = assess_request(plan,result)["rows"][int(bool(prefix)):]
    bound = [r for r in rows if r["rules"]]
    status = ("保留" if not bound else "核实" if all(r["status"]=="已核实" for r in rows) else "部分")
    return status," / ".join(value for r in bound for value in r.get("readings",[]))


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true", help="Fail on any unmet expectation.")
    parser.add_argument("--replay",type=Path,help="Existing isolated run directory. No CAD execution.")
    args = parser.parse_args()
    root = args.replay or Path(tempfile.mkdtemp(prefix="EA-general-"))
    print("M root",root,flush=True)
    if not args.replay:
        await publish(root)
    database = root/"engineering/tasks.sqlite3"
    with sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True) as db:
        tasks = {key:json.loads(raw) for key,raw in db.execute("select thread,document from tasks")}
    report = dict(manifest=hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),drawings={},tests=[])
    for key,case in CASES.items():
        task = tasks[key]
        plan,result = task["plan"],task["result"]
        assert plan["requestContract"]["requests"][0]["turns"] == [case["prompt"]]
        outcome,detail = await verify_dwg(task)
        assert outcome=="passed",detail
        layout = next(r for r in result["requirements"] if r["kind"]=="annotation_check")
        assert layout["passed"], layout
        mapping = dict(result["geometryHandles"])
        read = await read_saved_geometry(Path(result["savedPath"]),set(mapping.values()))
        facts = {k:read.get(h,{}) for k,h in mapping.items()}
        report["drawings"][key] = dict(detail=detail,layout=layout,counts=result["requestEvidence"]["counts"])
        print("M audit",key,detail,layout["passed"],flush=True)
        for index,(category,text,expected) in enumerate(case["tests"],1):
            actual,why = challenge(key,text,plan,facts)
            row = dict(id=f"{key}{index:02}",category=category,text=text,expected=expected,actual=actual,
                       passed=expected==actual,detail=why)
            report["tests"].append(row)
            if not row["passed"]:
                print("M deviation",row["id"],text,expected,actual,why[:100])
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=root,suffix=".json",delete=False) as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        print("M report",f.name)
    print("M totals",Counter((r["category"],r["passed"]) for r in report["tests"]))
    if args.strict and not all(r["passed"] for r in report["tests"]):
        raise SystemExit(1)


if __name__=="__main__":
    asyncio.run(main())
