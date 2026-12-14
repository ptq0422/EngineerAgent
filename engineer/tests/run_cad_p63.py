"""Fixed concepts, backend ranking and real AutoCAD verification. No online calls."""
import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile

from run_cad_p61_generalization import publish, verify_dwg
from run_cad_refinement import REQUEST as HOME, spec, layouts
from run_cad_optimization import REQUEST as PLATE, proposals

GOAL = "分拣台的检修距离越短越好"
CASES = {
    "A":dict(title="住宅通行方案评选",prompt=HOME+"优先减少入口到最远房间经过的门数。"),
    "B":dict(title="走线板开窗方案评选",prompt=PLATE+"窗口每边可调10毫米，步长5毫米。优先缩短窗口总周长。保持各案窗口中心和数量不变。"),
    "C":dict(title="包装车间换位优化",prompt="用 AutoCAD 新建包装车间平面图，东西长18米，南北宽12米，入口在南侧正中，宽3米。"
             "设分拣台、包装台和复核台，均宽3米深2米，正面检修区深2米，通道净宽1.6米。自行设计。比较三种不同布置。"+GOAL+"。"),
}


def workshop():
    names = ["包装台","分拣台","复核台"]
    site = dict(width=18000,height=12000,entry_x=9000,entry_width=3000,aisle=1600,
                devices=[dict(name=n,width=3000,depth=2000,service=2000) for n in names])
    def option(name, points):
        return dict(name=name,placements=[dict(name=n,x=x,y=y,face="south") for n,(x,y) in zip(names,points)])
    front,west,east = (7500,4000),(2000,9000),(13000,9000)
    return site,[option("包装靠前",[front,west,east]),option("复核靠前",[east,west,front])],dict(
        objective="device",device="分拣台",quote=GOAL)


async def choose(key, tools):
    if key=="A":
        result = await tools["compare_layouts"](layouts=layouts(),refinement=spec)
        field = "layout_choice"
        reason = "最远过门数相同时比较总过门数。"
    elif key=="B":
        result = await tools["compare_plates"](*proposals(), optimization=dict(
            priorities=["windowPerimeter","volume","gap"],step_mm=5,steps=2))
        field = "plate_choice"
        reason = "保留通道和中心，选窗口总周长较短的方案。"
    else:
        result = await tools["compare_equipment"](*workshop(),explore_swaps=True)
        field = "equipment_choice"
        reason = "缩短分拣检修路线，接受另一台设备离入口更远。"
        assert result.get("swapSearch",{}).get("generated")==result.get("recommended") and result.get("ready"),result
    assert result.get("requestReview") and result["recommended"] in result["requestReview"]["eligible"], result
    index = next(i for i,r in enumerate(result["candidates"]) if r["token"]==result["recommended"])
    print("M choice",key,index,len(result["requestReview"]["checks"]),result.get("swapSearch"),flush=True)
    return result,field,index,reason


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-p63-"))
    print("M root",root,flush=True)
    await publish(root,CASES,choose)
    with sqlite3.connect((root/"engineering/tasks.sqlite3").as_uri()+"?mode=ro",uri=True) as db:
        tasks = {k:json.loads(t) for k,t in db.execute("select thread,document from tasks")}
    for key in CASES:
        task = tasks[key]
        result = task["result"]
        report = task["plan"][dict(A="layoutComparison",B="plateComparison",C="equipmentComparison")[key]]
        assert report["selected"]==report["recommended"]
        proved = {r["text"] for r in result["requestEvidence"]["rows"] if r.get("decision") and r["status"]=="已核实"}
        assert all(check["source"] in proved for check in report["requestReview"]["checks"]),proved
        assert next(r for r in result["requirements"] if r["kind"]=="annotation_check")["passed"]
        state,detail = await verify_dwg(task)
        print("M saved",key,state,detail)
        assert state=="passed"


if __name__=="__main__":
    asyncio.run(main())
