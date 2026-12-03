"""AutoCAD 独立执行工作流；由智能体按用户意图选择。"""
import asyncio
import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from starlette.exceptions import HTTPException
from agent_activity import activity

logger = logging.getLogger(__name__)

async def cad_workflow(service, tool, data_root, calls, unit, unit_code, template, artifact_id=None, phase=None, stages=None):
    from agent_workflows import execute, prepare_components, cad_source_copy, cad_value_matches
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    drawing = None
    async with service("autocad") as client:
        with TemporaryDirectory(prefix="cad-", dir=data_root, ignore_cleanup_errors=True) as folder:
            staging = Path(folder)
            staged_dwg = staging / f"{drawing_id}.dwg"

            async def prepare(data):
                nonlocal drawing
                await tool(client, "acad_start", wait_seconds=100)
                await prepare_components(client, tool, data["calls"])
                if template and template.suffix.lower() == ".dwg":
                    copy = staging / f"base-{drawing_id}.dwg"
                    await asyncio.to_thread(shutil.copyfile, template, copy)
                    opened = await tool(client, "drawing_open", path=str(copy), read_only=False)
                else:
                    opened = await tool(client, "drawing_new", **({"template_path": str(template)} if template else {}))
                drawing = opened["name"]
                layers = await tool(client, "layer_list", drawing=drawing) if template else {"layers": []}
                await tool(client, "system_variable", name="INSUNITS", value=unit_code, drawing=drawing)
                return {"handles": [], "layers": [layer["name"] for layer in layers["layers"]]}

            def draw_stage(title, stage_calls):
                async def draw(data):
                    handles = list(data["handles"])
                    with activity("tool", title):
                        for name, arguments in stage_calls:
                            entity = await tool(client, name, drawing=drawing, **arguments)
                            handles.append(entity["handle"])
                    return {**data, "handles": handles}
                return draw

            async def save(data):
                nonlocal drawing
                saved = await tool(client, "drawing_save", drawing=drawing, new_path=str(staged_dwg))
                drawing = saved["name"]
                return data

            async def validate(data):
                nonlocal drawing
                if phase:
                    await phase("verifying")
                unit_result = await tool(client, "system_variable", name="INSUNITS", drawing=drawing)
                if unit_result["value"] != unit_code:
                    raise HTTPException(502, "保存后的 CAD 图纸单位校验失败。")
                for handle in data["handles"]:
                    await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                if data["layers"]:
                    layers = await tool(client, "layer_list", drawing=drawing)
                    if not set(data["layers"]).issubset(layer["name"] for layer in layers["layers"]):
                        raise HTTPException(502, "保存后的 CAD 图纸缺少模板图层。")
                await tool(client, "drawing_close", drawing=drawing)
                drawing = None
                if not staged_dwg.is_file() or staged_dwg.stat().st_size < 6:
                    raise HTTPException(502, "AutoCAD 未写出有效的 DWG。")
                with staged_dwg.open("rb") as stream:
                    if not stream.read(6).startswith(b"AC10"):
                        raise HTTPException(502, "AutoCAD 输出未通过 DWG 文件校验。")
                return {"cadId": str(drawing_id), "entities": len(data["handles"]), "unit": unit,
                        "verified": True, "template": template.name if template else None}

            try:
                steps = []
                offset = 0
                for index, stage in enumerate(stages or [{"title": "绘制图元", "entity_count": len(calls)}], 1):
                    end = offset + stage["entity_count"]
                    steps.append((f"draw_{index}", draw_stage(stage["title"], calls[offset:end])))
                    offset = end
                if offset != len(calls):
                    raise HTTPException(422, "绘制计划没有覆盖全部图元，请重新规划。")
                artifact = await execute("engineering_cad_create", {"calls": calls},
                                         ("prepare", prepare), *steps, ("save", save), ("validate", validate))
                staged_dwg.replace(target)
                return artifact
            finally:
                if drawing is not None:
                    try:
                        await tool(client, "drawing_close", drawing=drawing, discard_changes=True)
                    except HTTPException:
                        logger.warning("Could not close the CAD workflow staging drawing")
