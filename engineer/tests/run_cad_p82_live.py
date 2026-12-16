"""Opt-in two-turn test of the actual CAD planner and AutoCAD. Run with --live."""
import argparse
import asyncio
import json
import math
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
import engineering_runtime as runtime
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg
from engineering_tasks import TaskStore, digest

BRIEF = """# EC-735 光电编码器转接盘 · 正面加工图
单位 mm。盘外径 176，厚 8，平板无台阶，中心通孔直径 42。
正面观察，盘心为原点，向右为 X 正向，向上为 Y 正向。
五个直径 10 的安装通孔均布于直径 116 的分布圆上，首孔从 X 正向逆时针 18°，逐孔逆时针排列。
另有两个直径 6 的定位通孔，孔心分别在 (-32,-16) 和 (32,-16)，独立于安装孔组。
只需正面视图，1:1。画分布圆、中心线及孔中心标记，标注外径、中心孔、孔组规格、分布圆直径、首孔相位和定位孔坐标。厚度写入技术说明。
"""
CREATE = "请依据工作区中的 EC-735.md 用 AutoCAD 新建完整的二维零件工程图，保存为 DWG。"
REVISE = "请修改当前图纸，将安装孔分布圆直径从 116 改为 132 mm，其他要求保持不变。"


async def check_pair(root):
    """Use the brief's coordinates, not the planned locations, as the oracle."""
    contacts = None
    for version, pitch in (("A", 116), ("B", 132)):
        task = json.loads((root / (version + ".json")).read_text(encoding="utf-8"))
        plan, result = task["plan"], task["result"]
        assert result["verified"] and all(r.get("passed") is True for r in result["requirements"])
        assert (await verify_dwg(task))[0] == "passed"
        if version == "B":
            assert result["revisionComparison"]["status"] == "passed"
        handles = dict(result["geometryHandles"])
        shapes = await read_saved_geometry(Path(result["savedPath"]), set(handles.values()))
        facts = {key: shapes[h] for key, h in handles.items() if h in shapes}
        circles = {k: f for k, f in facts.items() if "radius" in f and "center" in f}
        assert len(circles) == 10, circles
        origin = max(circles.values(), key=lambda f: f["radius"])["center"]

        def locate(radius, x=0, y=0):
            matches = [k for k, f in circles.items()
                       if math.isclose(f["radius"], radius, abs_tol=1e-6)
                       and math.dist(f["center"], [origin[0]+x, origin[1]+y]) < 1e-5]
            assert len(matches) == 1, (version, radius, x, y, matches)
            return matches[0]

        locate(88)
        locate(21)
        locate(3, -32, -16)
        locate(3, 32, -16)
        circle = locate(pitch/2)
        holes = set()
        for i in range(5):
            a = math.radians(18 + 72*i)
            holes.add(locate(5, pitch/2*math.cos(a), pitch/2*math.sin(a)))
        links = {rule["id"]: rule["expected"]["anchor"] for rule in plan["planV2"]["requirements"]
                 if rule["kind"] == "anchor_contact_relation" and rule["expected"].get("circle") == circle}
        assert set(links.values()) == {key + ":center" for key in holes}, links
        if contacts is not None:
            assert links == contacts, "original contact IDs or anchors changed"
        contacts = links
        measurements = [f["measurement"] for f in facts.values() if "measurement" in f]
        for target in (176, 42, pitch, 10, 6, 32, 16, math.radians(18)):
            assert any(math.isclose(x, target, abs_tol=1e-6) for x in measurements), (target, measurements)
        other_pitch = 132 if version == "A" else 116
        assert not any(math.isclose(x, other_pitch, abs_tol=1e-6) for x in measurements)
        print("CHECK", version, pitch, "five contacts, hole coordinates and dimensions passed", flush=True)


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-EC735-"))
    print("LIVE", root, flush=True)
    folder = root / "output"
    folder.mkdir()
    (folder / "EC-735.md").write_text(BRIEF, encoding="utf-8")
    store = TaskStore(root / "engineering")
    owner = uuid4()
    messages = []
    active = None
    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock())):
        for version, text in (("A", CREATE), ("B", REVISE)):
            messages.append(dict(role="user", content=text))
            body = app.ChatRequest(user_id=owner, model_profile="gpt-6.2-sol", thread_id="EC735",
                workspace_path=str(folder), active_dwg=active, web_search=False, messages=messages,
                workspace={"files": [{"path": "EC-735.md", "content": BRIEF}]} if not active else None)
            response = await app.invoke_request(body, app.chat)
            task = response.get("engineeringTask")
            if not task:
                raise ValueError(str(response.get("text", ""))[:400])
            plan = task["plan"]
            print("LIVE", version, task["kind"], task["status"], len(plan.get("calls", [])), flush=True)
            assert task["kind"] == "create" and Path(plan["outputFolder"]).resolve() == folder
            if active:
                assert plan["revisionBase"]["taskId"] == previous["id"]
            if task["status"] == "awaiting_confirmation":
                await runtime.execute_task(store.confirm(owner, task["id"], task["revision"]))
            elif task["id"] in runtime.JOBS:
                await runtime.JOBS[task["id"]]
            done = store.get(owner, task["id"])
            assert done["status"] == "completed", done.get("error")
            result = done["result"]
            active = result["cadId"]
            path = Path(result["savedPath"])
            (root / (version + ".json")).write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            print("LIVE", version, path, await verify_dwg(done), flush=True)
            messages.append(dict(role="assistant", content="已保存图纸。", cad_id=active))
            if version == "A":
                previous, original, sha = done, path, digest(path)
            else:
                assert original != path and digest(original) == sha
    await check_pair(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--live", action="store_true")
    modes.add_argument("--check", type=Path, help="Recheck a previous isolated test directory")
    args = parser.parse_args()
    asyncio.run(main() if args.live else check_pair(args.check))
