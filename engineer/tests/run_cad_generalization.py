"""Opt-in real model + AutoCAD regression. Only synthetic conversations in an isolated store."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
from agent_activity import track
from cad_create_workflow import cad_workflow
from cad_coverage import read_saved_geometry
from cad_geometry_checks import obround_profile
from cad_plan_audit import planning_outcome, verify_dwg
from cad_plan_revision import verify_revision_base
from engineering_tasks import TaskStore, digest


CASES = {
    "J1": [
        "用 AutoCAD 新建双槽张紧座二维工程图，图号 J1，单位 mm。正视外轮廓为 180×100 的矩形，厚 10。"
        "以左下角为原点，四个 Ø10 通孔的中心在距相邻两边各 15 的位置。另有两个水平长圆通槽，"
        "中心分别为 (90,30)、(90,70)，槽总长 56，宽 12，两端为半圆。"
        "请画正视和关联俯视，俯视能看出板厚和孔槽的隐藏边。标注总体尺寸、孔径、孔位、槽总长与槽宽，"
        "加中心线、视图名称和技术说明。自动排版，其余自行决定。",
        "修改当前图纸，两条长圆槽以各自中心对称延长 8 mm，保持槽宽和四个孔不变，联动投影、尺寸与说明，另存新版。",
    ],
    "J2": [
        "用 AutoCAD 新建工作室建筑平面图，图号 J2，单位毫米。四面直墙中心线围成 6000×4200 矩形，"
        "墙厚 200，西南角墙轴交点为原点，东为右、北为上。南墙开一樘入口门，西侧洞边距西墙轴 800，"
        "洞宽 900，西侧铰链，向室内开启。北墙开一樘居中窗，窗洞宽 1800。"
        "绘制真实断墙、开启弧、门扇和双线窗，标注两处洞宽和房间轴线总长总宽，室内注明工作室。"
        "无需家具，其余自行决定。",
        "修改当前图纸，入口门洞宽改为 1050 mm，固定西侧铰链，其他不变，联动墙体、门扇、开启弧和标注，另存新版。",
        "修改当前图纸，北窗洞宽改为 2100 mm，保持居中，保留刚才的门宽和全部其他尺寸，另存新版。",
    ],
}


async def check_brief(record, case, index):
    """Test the synthetic brief against file measurements, independently of model-authored rules."""
    result = record["result"]
    handles = dict(result["geometryHandles"])
    saved = await read_saved_geometry(result["savedPath"], set(handles.values()))
    facts = {key: saved[h] for key, h in handles.items() if h in saved}
    values = {round(f["measurement"], 5) for f in facts.values() if "measurement" in f}
    if case == "J1":
        length = 56 + 8 * index
        slots = [s for f in facts.values() if (s := obround_profile(f))]
        assert len(slots) == 2 and all(s["axis"] == 0 and abs(s["width"] - 12) < 1e-6
                                       and abs(s["length"] - length) < 1e-6 for s in slots), slots
        holes = [f for f in facts.values() if "radius" in f]
        assert len(holes) == 4 and all(abs(h["radius"] - 5) < 1e-6 for h in holes), holes
        x, y = min(h["center"][0] for h in holes), min(h["center"][1] for h in holes)
        assert sorted((round(h["center"][0]-x, 5), round(h["center"][1]-y, 5)) for h in holes) == [
            (0, 0), (0, 70), (150, 0), (150, 70)]
        assert sorted((round(s["center"][0]-x, 5), round(s["center"][1]-y, 5)) for s in slots) == [(75, 15), (75, 55)]
        hidden = [f for k, f in facts.items() if ".hidden_" in k]
        xs = sorted(round(f["start"][0], 5) for f in hidden)
        assert len(xs) == 6 and [round(t-xs[0], 5) for t in xs] == [0, 10, 80-length/2, 80+length/2, 150, 160], xs
        assert all(abs(abs(f["start"][1] - f["end"][1]) - 10) < 1e-6 for f in hidden)
        assert {180, 100, 10, 12, length} <= values, values
        return f"四孔 Ø10，双槽 {length}×12，六条投影隐藏边，板厚 10"
    door, window = (900 if index == 0 else 1050), (2100 if index == 2 else 1800)
    assert {6000, 4200, door, window} <= values, values
    leaf, = [f for k, f in facts.items() if k.endswith(".leaf")]
    glass = [f for k, f in facts.items() if ".glazing_" in k]
    assert len(glass) == 2
    assert abs(leaf["end"][1] - leaf["start"][1] - door) < 1e-6
    assert abs(leaf["end"][0] - leaf["start"][0]) < 1e-6
    for pane in glass:
        a, b = pane["start"][0], pane["end"][0]
        assert abs(abs(b-a)-window) < 1e-6 and abs((a+b)/2 - leaf["start"][0] - 2200) < 1e-6
    return f"轴线 6000×4200，门宽 {door}，北窗宽 {window}，窗中心至铰链水平距离 2200"


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


async def run(root, store, owner, case):
    messages, archive, active = [], {}, None
    for index, text in enumerate(CASES[case]):
        name = f"{case}-R{index}"
        print("J planning", name, flush=True)
        messages.append({"role": "user", "content": text, "request_id": name})
        body = app.ChatRequest(user_id=owner, thread_id=case, request_id=name, messages=messages, active_dwg=active)
        with track(owner, uuid4()) as events:
            try:
                response = await app.chat(body)
            finally:
                save(root / (name + "-events.json"), list(events))
                for event in events:
                    print("J", name, event["name"], event["status"], event.get("detail", "").replace("\n", " ")[:350], flush=True)
        if "engineeringTask" not in response:
            save(root / (name + "-response.json"), response)
            raise RuntimeError(response["text"])
        task = response["engineeringTask"]
        store.record_activity(task, "planning", "生成任务单", "done", list(events))
        print("J outcome", name, planning_outcome(events, revision=bool(index)), flush=True)
        plan = task["plan"]
        save(root / (name + "-plan.json"), plan)
        if task["kind"] != "create" or plan.get("template"):
            raise RuntimeError("需要无模板的可追踪计划")
        if active:
            base = plan.get("revisionBase") or {}
            if base.get("taskId") != active:
                raise RuntimeError("修订未关联上一版")
            verify_revision_base(base)
        task = store.confirm(owner, task["id"], task["revision"])
        if not store.claim(task):
            raise RuntimeError("任务未进入执行")
        result = await cad_workflow(
            app.service, app.tool, root, plan["calls"], plan["unit"], plan["unitCode"], None,
            artifact_id=task["id"], stages=plan["geometry"]["stages"], call_outputs=plan["callOutputs"],
            call_views=plan["callViews"], runtime_operations=plan["runtimeOperations"], requirements=plan["requirements"])
        active = result["cadId"]
        path = root / "cad" / (active + ".dwg")
        result["savedPath"] = str(path)
        archive[path] = digest(path)
        record = {"id": task["id"], "plan": plan, "result": result, "prompt": text, "events": list(events)}
        current = await verify_dwg(record)
        save(root / (name + ".json"), record)
        print("J saved", name, len(result["requirements"]), current, flush=True)
        if (current[0] != "passed" or not all(row.get("passed") is True for row in result["requirements"])
                or any(digest(k) != v for k, v in archive.items())):
            raise RuntimeError("DWG 核对失败")
        print("J brief", name, await check_brief(record, case, index), flush=True)
        store.checkpoint(task, result, path)
        store.state(task, "completed", result=result)
        messages.append({"role": "assistant", "content": response["text"], "cad_id": active})


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-J-"))
    print("J root", root, flush=True)
    store = TaskStore(root / "engineering")
    failed = []
    with patch.object(app, "DATA", root), patch.object(app, "STORE", store):
        for case in sys.argv[1:] or CASES:
            try:
                await run(root, store, uuid4(), case)
            except Exception as exc:
                import traceback
                (root / (case + "-error.txt")).write_text(traceback.format_exc(), encoding="utf8")
                print("J failed", case, str(exc).replace("\n", " ")[:600], flush=True)
                failed.append(case)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
