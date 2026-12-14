"""Opt-in test using the configured model and a synthetic attachment in a temporary task store."""
import asyncio
from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
from agent_activity import track
from engineering_tasks import TaskStore
from cad_create_workflow import cad_workflow
from cad_plan_audit import verify_dwg
from cad_trace_report import task_section, write_report


def workbook():
    book = Workbook()
    sheet = book.active
    sheet.title = "CAD 验收"
    sheet.append(["要求类型", "视图 ID", "对象 ID", "起点", "终点", "方向", "数值", "单位", "图元类型", "名称"])
    sheet.append(["线性尺寸", "front", "pitch", "holes_1:center", "holes_2:center", "x", 90, "mm", None, "横向孔距"])
    sheet.append(["直径", "front", "holes", None, None, None, 1.2, "cm", None, "安装孔径"])
    sheet.append(["外廓尺寸", "front", "plate", None, None, "x", 240, "mm", None, "板宽"])
    sheet.append(["必画图元", "zoom", "bore", None, None, None, None, None, "circle", "放大孔"])
    raw = BytesIO()
    book.save(raw)
    return raw.getvalue()


async def draw(root, plan):
    result = await cad_workflow(
        app.service, app.tool, root, plan["calls"], plan["unit"], plan["unitCode"], None, artifact_id="H-01",
        call_outputs=plan["callOutputs"], call_views=plan["callViews"],
        runtime_operations=plan["runtimeOperations"], requirements=plan["requirements"])
    result["savedPath"] = str(root / "cad" / "H-01.dwg")
    task = {"id": "H-01", "plan": plan, "result": result}
    (root / "H-01.json").write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf8")
    current = await verify_dwg(task)
    print("H saved", len(result["requirements"]), current)
    write_report(root / "H-01.html", [task_section(task, current)])
    assert current[0] == "passed" and all(row.get("passed") is True for row in result["requirements"])


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-H-"))
    print("H root", root, flush=True)
    owner = uuid4()
    text = ("按附件用 AutoCAD 新建六孔定位板二维工程图 H-01。板宽 240 mm，板高 140 mm，厚 12 mm，"
            "横向孔距 92 mm，安装孔径 12 mm。正视图左下角为原点，六个贯穿孔为三列两排阵列，"
            "左列距左边30 mm，两排分别距下边25、115 mm。画正视、俯视、穿过下排孔心的 A-A 全剖视和"
            "左下孔 4:1 关联放大详图，源孔修改后详图应联动。标注外形、孔距、孔位和孔径，自动排版，其余自行决定。")
    with patch.object(app, "DATA", root), patch.object(app, "STORE", TaskStore(root / "engineering")):
        raw = workbook()
        (root / "H-01.xlsx").write_bytes(raw)
        uploaded = await app.extract_chat_attachment(app.ChatAttachment(
            user_id=owner, name="H-01.xlsx", content_base64=b64encode(raw).decode()))
        messages = [{"role": "user", "content": text}]
        request = app.ChatRequest(user_id=owner, messages=messages, attachment_ids=[uploaded["attachmentId"]])
        response = await app.chat(request)
        form = response["workflowClarification"]
        group, = form["groups"]
        q, = group["questions"]
        assert q["label"] == "横向孔距" and "G2" in q["prompt"]
        answer = f"工程确认单答复\n{group['title']}\n{q['label']}（{q['prompt']}）：{q['options'][0]}"
        messages.extend([{"role": "assistant", "content": response["text"]}, {"role": "user", "content": answer}])
        with track(owner, uuid4()) as events:
            try:
                response = await app.chat(app.ChatRequest(user_id=owner, messages=messages,
                                                          attachment_ids=form["cadAttachmentIds"]))
            finally:
                (root / "events.json").write_text(json.dumps(list(events), ensure_ascii=False), encoding="utf8")
                for e in events:
                    print("H", e["name"], e["status"], e.get("detail", ""))
        if "engineeringTask" not in response:
            raise RuntimeError(response["text"])
        plan = response["engineeringTask"]["plan"]
        (root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf8")
        rules = plan["requirements"]
        print("H rules", [r["id"] for r in rules])
        assert sum(bool(r.get("source_sha256")) for r in rules) == 4
        assert any(r["kind"] == "detail_diameter_relation" for r in rules)
        assert any(r["kind"] == "section_hatch_relation" for r in rules)
        assert any(r["id"] == "source_acceptance:2" and len(r["expected"].get("members", [])) == 6
                   for r in rules)
        assert {view["kind"] for view in plan["planV2"]["views"]} >= {"section", "detail"}
        assert any(view["id"] == "zoom" and view["scale"] == 4 for view in plan["planV2"]["views"])
        if "--draw" in sys.argv:
            await draw(root, plan)


if __name__ == "__main__":
    asyncio.run(main())
