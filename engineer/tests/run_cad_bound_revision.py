"""Opt-in AutoCAD revision test using the saved H-01 joint planning sample."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
from cad_coverage import read_saved_geometry
from cad_create_workflow import cad_workflow
from cad_plan_audit import verify_dwg
from cad_plan_revision import plan_hole_revision
from cad_request_trace import attach_trace
from cad_trace_report import task_section, write_report
from engineering_tasks import digest


async def main():
    sample = Path(__file__).resolve().parents[2] / "result" / "P1-3联合规划"
    task = json.loads((sample / "H-01.json").read_text(encoding="utf8"))
    path = sample / "H-01.dwg"
    task["result"]["savedPath"] = str(path)
    assert (await verify_dwg(task))[0] == "passed"
    root = Path(tempfile.mkdtemp(prefix="EA-I-"))
    print("I root", root, flush=True)
    archive = {path: digest(path)}
    sections = []
    for index, dy in enumerate([10, -5], 1):
        base = {"archive": str(path), "sha256": archive[path]}
        try:
            plan_hole_revision(task, base, [], "section", [0, 0], 16, {})
        except ValueError as exc:
            print("I blocked", exc, flush=True)
            assert "G3" in str(exc) and "16 mm" in str(exc)
        else:
            raise AssertionError("孔径冲突未拦截")
        plan = plan_hole_revision(task, base, [], "section", [0, dy], None, {})
        attach_trace(plan, f"下排孔沿 Y 移动 {dy:+} mm，保持附件要求。", task["plan"])
        name = f"I-01-R{index}"
        result = await cad_workflow(
            app.service, app.tool, root, plan["calls"], plan["unit"], plan["unitCode"], None,
            artifact_id=name, stages=plan["geometry"]["stages"], call_outputs=plan["callOutputs"],
            call_views=plan["callViews"], runtime_operations=plan["runtimeOperations"], requirements=plan["requirements"])
        path = root / "cad" / (name + ".dwg")
        result["savedPath"] = str(path)
        assert all(digest(k) == v for k, v in archive.items())
        archive[path] = digest(path)
        assert plan["drawingParameters"] == task["plan"]["drawingParameters"]
        task = {"id": name, "plan": plan, "result": result}
        (root / (name + ".json")).write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf8")
        current = await verify_dwg(task)
        print("I saved", name, len(result["requirements"]), current, flush=True)
        assert current[0] == "passed" and all(row.get("passed") is True for row in result["requirements"])
        handles = dict(result["geometryHandles"])
        saved = await read_saved_geometry(path, set(handles.values()))
        expected_y = 35 if index == 1 else 30
        for key, value in {"lower_y": expected_y, "row_pitch": 115 - expected_y, "pitch": 90,
                           "detail_diameter": 12, "width": 240}.items():
            assert abs(saved[handles[key]]["measurement"] - value) < 1e-6, key
        assert abs(saved[handles["section.cut_line"]]["start"][1] - expected_y) < 1e-6
        sections.append(task_section(task, current))
    write_report(root / "I-01.html", sections)


if __name__ == "__main__":
    asyncio.run(main())
