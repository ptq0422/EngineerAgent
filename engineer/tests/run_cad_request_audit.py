"""Opt-in M-01 regression. Fixed planner input, real chat adapter helpers, AutoCAD and WPS."""
import asyncio
from base64 import b64encode
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from starlette.exceptions import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import agent_backend as app
import engineering_runtime as runtime
from cad_quality import evaluate, summarize
from engineering_tasks import TaskStore, digest
from test_cad_complex_plate import plate


async def fixed_planner(query, instructions, *tools, axis_layout=False, **kwargs):
    create = next(tool for tool in tools if tool.__name__ == "create_drawing")
    raw = plate()
    raw["features"][0]["geometry"].update(width=320, height=180)
    raw["features"][1]["geometry"].update(diameter=14, grid={"x": [40,120,200,280], "y": [35,145]})
    raw["views"][2]["section"]["cutting_line"] = [[0,35],[320,35]]
    raw["operations"][0]["parameters"]["thickness"] = 15
    raw["hole_patterns"][0].update(count=8, pitch_x=80, pitch_y=110)
    if axis_layout:
        holes = raw["features"][1]["geometry"]
        del holes["grid"]["x"]
        holes["axis_layout"] = dict(columns=4, start_margin=40, end_margin=40)
        del raw["hole_patterns"][0]["pitch_x"]
    next(a for a in raw["annotations"] if a["id"] == "gap")["inputs"]["anchors"][1] = "holes_5:center"
    raw["presentation"]["drawing_number"] = "M-01"
    with app.activity("tool", "create_drawing"):
        result = await create(plan=raw, output_title="M-01 八孔安装底板",
            parameter_bindings={"features.holes.geometry.diameter": "diameter", "features.plate.geometry.width": "width"},
            source_parameters=[dict(id=key, label=label, unit=unit, evidence=[dict(source_id=1, cell=cell, unit=unit)])
                               for key, label, unit, cell in [("diameter","安装孔径","cm","G3"),("width","板宽","mm","G4")]])
        assert result.get("status") == "planned", result
    return "已提交"


async def main():
    root = Path(tempfile.mkdtemp(prefix="EA-M-audit-"))
    store = TaskStore(root / "engineering")
    owner = uuid4()
    print("M root", root, flush=True)

    async def submit(key, text, drawing=None, folder=None, *, execute=True):
        attachments = []
        if folder:
            path = ROOT.parent / "outputs" / "P3-M01" / folder / "M-01.xlsx"
            upload = await app.extract_chat_attachment(app.ChatAttachment(
                user_id=owner, name=path.name, content_base64=b64encode(path.read_bytes()).decode()))
            attachments.append(dict(kind="document", path="上传/" + path.name, attachmentId=upload["attachmentId"]))
        script = """import {cadAttachmentIds,messageWithReferences} from './app/lib/cad-attachments.mjs';
            const [text,refs]=JSON.parse(process.argv[1]);
            console.log(JSON.stringify([messageWithReferences(text,refs,refs),cadAttachmentIds([],refs)]));"""
        content, ids = json.loads(subprocess.check_output(
            ["node", "--input-type=module", "-e", script, json.dumps([text, attachments])], cwd=ROOT))
        request = app.ChatRequest(user_id=owner, thread_id="M-01", workspace_path=str(root), request_id=key,
            active_dwg=drawing, attachment_ids=ids, messages=[dict(role="user", content=content)])
        if not execute:
            try:
                await app.invoke_request(request, app.chat)
            except HTTPException as exc:
                if key == "unbound":
                    assert all(word in exc.detail for word in ("G2", "固定左列", "固定右列", "孔阵列居中", "孔心边距")), exc.detail
                    print("M choices", exc.detail, flush=True)
                elif key == "both":
                    assert "固定两端" in exc.detail and "孔距应为" in exc.detail, exc.detail
            return
        task = (await app.invoke_request(request, app.chat))["engineeringTask"]
        assert task["status"] == "awaiting_confirmation"
        replay = await app.invoke_request(request, app.chat)
        assert replay["engineeringTask"]["id"] == task["id"]
        await runtime.execute_task(store.confirm(owner, task["id"], task["revision"]))
        done = store.get(owner, task["id"])
        assert done["status"] == "completed", done.get("error")
        print("M saved", done["result"]["savedPath"], flush=True)
        return done["result"].get("cadId")

    with (patch.object(app, "DATA", root), patch.object(app, "STORE", store),
          patch.object(runtime, "STORE", store), patch.object(runtime, "open_published_geometry", AsyncMock()),
          patch.object(app, "drawing_unit", AsyncMock(return_value=None)),
          patch.object(app, "ability", lambda fn, *_: fn), patch.object(app, "run_react", fixed_planner)):
        report = "根据当前图纸生成 WPS 验收报告"
        update = "按新版 Excel 更新当前图纸"
        first = await submit("drawing", "按附件用 AutoCAD 新建 M-01 八孔安装底板二维工程图。", folder="01原版")
        await submit("original-report", report, first)
        second = await submit("resize", update, first, "02修订")
        await submit("updated-report", report, second)
        def snapshot():
            return {t["id"]: digest(t["result"]["savedPath"]) for t in store.list(owner, "M-01")}
        before = snapshot()
        await submit("unbound", update, second, "03冲突", execute=False)
        await submit("mixed", update + "，另改板宽", second, "02修订", execute=False)
        await submit("missing", update, second, execute=False)
        await submit("old-report", report, first, execute=False)
        manifest = Path(__file__).with_name("m01_baseline.json")
        assert len(before) == 4 and snapshot() == before
        if "--spacing" in sys.argv:
            extra = manifest.with_name("m01_spacing.json")
            cases = json.loads(manifest.read_text(encoding="utf8")) + json.loads(extra.read_text(encoding="utf8"))
            manifest = root / "combined.json"
            manifest.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf8")
            await submit("both", update + "，固定两端", second, "03冲突", execute=False)
            assert snapshot() == before
            await submit("left", update + "，固定左列", second, "03冲突")
            await submit("right", update + "，固定右列", second, "03冲突")
            center = await submit("center", update + "，孔阵列居中", second, "03冲突")
            await submit("center-report", report, center)
        passed = summarize(*await evaluate(store.path, manifest))
        assert passed
        print("M verified", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
