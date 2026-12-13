"""Opt-in Excel -> confirmation -> AutoCAD regression in an isolated task store."""
import asyncio
from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_backend as app
import engineering_runtime as runtime
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg
from cad_trace_report import task_section, write_report
from engineering_tasks import TaskStore, digest


async def report(store, owner, drawing, root):
    body = app.ChatRequest(user_id=owner, active_dwg=drawing, thread_id="excel", workspace_path=str(root),
        messages=[{"role": "user", "content": "根据当前图纸重新生成 WPS 验收报告"}])
    pending = (await app.chat(body))["engineeringTask"]
    assert pending["status"] == "awaiting_confirmation" and pending["kind"] == "wps"
    await runtime.execute_task(store.confirm(owner, pending["id"], pending["revision"]))
    done = store.get(owner, pending["id"])
    assert done["status"] == "completed", done.get("error")
    return done


async def main():
    sample = Path(__file__).resolve().parents[2] / "result" / "P1-3联合规划"
    original = json.loads((sample / "H-01.json").read_text(encoding="utf8"))
    root = Path(tempfile.mkdtemp(prefix="EA-L-"))
    print("L root", root, flush=True)
    owner, drawing = uuid4(), str(uuid4())
    store = TaskStore(root / "engineering")
    source = root / "cad" / (drawing + ".dwg")
    source.parent.mkdir(exist_ok=True)
    shutil.copyfile(sample / "H-01.dwg", source)
    sha = digest(source)
    original["result"].update(cadId=drawing, savedPath=str(source))
    task = store.create(owner, "excel", "base", "create", original["plan"])
    store.checkpoint(task, original["result"], source)
    store.state(task, "completed", result=original["result"])
    book = load_workbook(sample / "H-01.xlsx")
    book["CAD 验收"]["G3"] = 1.6
    raw = BytesIO()
    book.save(raw)
    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "output_folder", AsyncMock(return_value=str(root))),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "run_react", AsyncMock(side_effect=AssertionError("unexpected planning")))):
        if "--wps" in sys.argv:
            first = await report(store, owner, drawing, root)
            first_path = Path(first["result"]["savedPath"])
            original_hash = digest(first_path)
            print("L first", first_path, flush=True)
        uploaded = await app.extract_chat_attachment(app.ChatAttachment(
            user_id=owner, name="H-01.xlsx", content_base64=b64encode(raw.getvalue()).decode()))
        body = app.ChatRequest(user_id=owner, active_dwg=drawing, thread_id="excel",
            attachment_ids=[uploaded["attachmentId"]], messages=[{"role": "user", "content": "按新版 Excel 更新当前图纸"}])
        pending = (await app.chat(body))["engineeringTask"]
        assert pending["status"] == "awaiting_confirmation"
        print("L pending", pending["plan"]["excelRevision"], flush=True)
        await runtime.execute_task(store.confirm(owner, pending["id"], pending["revision"]))
        updated = store.get(owner, pending["id"])
        assert updated["status"] == "completed", updated.get("error")
        if "--wps" in sys.argv:
            from docx import Document
            second = await report(store, owner, updated["result"]["cadId"], root)
            versions = {t["id"]: t["reportOutdated"] for t in store.list(owner, "excel") if t["kind"] == "wps"}
            assert versions == {first["id"]: True, second["id"]: False}
            second_path = Path(second["result"]["savedPath"])
            assert first_path != second_path and digest(first_path) == original_hash
            text = " ".join(p.text for p in Document(second_path).paragraphs)
            assert "12 调整为 16 mm" in text and "直径尺寸" in text and "16（#" in text
            assert digest(Path(updated["result"]["savedPath"]))[:16] in text
            print("L WPS verified", second_path, versions, flush=True)
    result = updated["result"]
    path = Path(result["savedPath"])
    current = await verify_dwg(updated)
    print("L saved", path, len(result["requirements"]), current, flush=True)
    assert current[0] == "passed" and all(row.get("passed") is True for row in result["requirements"])
    assert sha == digest(source) == digest(sample / "H-01.dwg")
    handles = dict(result["geometryHandles"])
    saved = await read_saved_geometry(path, set(handles.values()))
    for key, value in {"pitch": 90, "detail_diameter": 16, "width": 240}.items():
        assert abs(saved[handles[key]]["measurement"] - value) < 1e-6, key
    for i in range(1, 7):
        assert abs(saved[handles[f"holes_{i}"]]["radius"] - 8) < 1e-6
    assert abs(saved[handles["bore"]]["radius"] - 32) < 1e-6
    (root / "L-01.json").write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf8")
    write_report(root / "L-01.html", [task_section(updated, current)])
    print("L verified", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
