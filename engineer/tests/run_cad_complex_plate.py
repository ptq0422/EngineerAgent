"""Opt-in G-01 integration run. Uses real AutoCAD via MCP and writes only to a fresh directory."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
from cad_create_workflow import cad_workflow
from cad_plan_audit import verify_dwg
from cad_plan_revision import plan_hole_revision
from cad_request_trace import attach_trace
from cad_source_checks import read_sheet_rules, source_rules
from cad_trace_report import task_section, write_report
from engineering_tasks import digest
from test_cad_complex_plate import prepare


def fixture_rules(root):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "CAD 验收"
    sheet.append(["要求类型", "视图 ID", "对象 ID", "起点", "终点", "方向", "数值", "单位", "图元类型", "名称"])
    sheet.append(["线性尺寸", "front", "pitch", "holes_1:center", "holes_2:center", "x", 90, "mm", None, "横向孔距"])
    sheet.append(["必画图元", "zoom", "bore", None, None, None, None, None, "circle", "放大孔"])
    path = root / "G-01.xlsx"
    book.save(path)
    rows = read_sheet_rules(openpyxl.load_workbook(path)["CAD 验收"])
    rules, errors = source_rules({path.name: {"sheet": {"drawing_acceptance": rows, "sha256": digest(path)}}})
    if errors or len(rules) != 2:
        raise ValueError(errors or "测试表未解析到两条验收要求")
    return rules


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-G-"))
    print("本次回归目录", root, flush=True)
    plan = prepare(fixture_rules(root))
    archive = {}
    sections = []
    for index, (shift, diameter) in enumerate(((0, 12), (10, 16), (-5, 14))):
        if index:
            previous = plan
            base = {"archive": str(path), "sha256": archive[path]}
            plan = plan_hole_revision({"plan": previous}, base, [], "section", [0, shift], diameter, {})
            attach_trace(plan, f"下排孔 Y 方向移动 {shift} mm，全排改为 Ø{diameter}，剖切线与详图联动。", previous)
        name = f"G-01-R{index}"
        plan["outputTitle"] = name
        result = await cad_workflow(
            app.service, app.tool, root, plan["calls"], "毫米", 4, None, artifact_id=name,
            call_outputs=plan["callOutputs"], call_views=plan["callViews"],
            runtime_operations=plan["runtimeOperations"], requirements=plan["requirements"])
        path = root / "cad" / (name + ".dwg")
        archive[path] = digest(path)
        result["savedPath"] = str(path)
        task = {"id": name, "plan": plan, "result": result}
        (root / (name + ".json")).write_text(json.dumps(task, ensure_ascii=False), encoding="utf8")
        current = await verify_dwg(task)
        sections.append(task_section(task, current))
        failed = [rule for rule in result["requirements"] if rule.get("passed") is not True]
        print(name, result["entities"], len(result["requirements"]), current, failed, flush=True)
        if current[0] != "passed" or failed or any(digest(k) != h for k, h in archive.items()):
            raise RuntimeError(f"{name} 保存复核或历史版本校验未通过")
    write_report(root / "G-01.html", sections)


if __name__ == "__main__":
    asyncio.run(main())
