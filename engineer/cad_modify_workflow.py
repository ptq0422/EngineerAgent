"""AutoCAD 独立执行工作流；由智能体按用户意图选择。"""
import asyncio
import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from starlette.exceptions import HTTPException

from cad_resources import draw_with_resources

logger = logging.getLogger(__name__)

async def modify_cad_workflow(service, tool, data_root, source, digest, edits, additions, units, artifact_id=None, phase=None):
    from agent_workflows import execute, prepare_components, prepare_call_layers, prepare_text_style, cad_source_copy, cad_value_matches
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    async with cad_source_copy(service, tool, data_root, source, False, digest) as (client, drawing, staging, _):
        staged = staging / target.name

        async def prepare(data):
            path = drawing["path"]
            original_unit = await tool(client, "system_variable", name="INSUNITS", drawing=path)
            originals = {}
            for edit in edits:
                originals[edit.handle] = await tool(client, "entity_inspect", drawing=path, handle=edit.handle)
            await prepare_components(client, tool, additions)
            created_layers = await prepare_call_layers(client, tool, path, additions)
            await prepare_text_style(client, tool, path, additions)
            return {"unit_code": original_unit["value"], "originals": originals, "created_layers": created_layers}

        async def apply(data):
            path = drawing["path"]
            expected = {}
            for edit in edits:
                handle = edit.handle
                actual = data["originals"][handle]
                name, arguments, properties = edit.tool_call(actual)
                await tool(client, name, drawing=path, handle=handle, **arguments)
                expected.setdefault(handle, {}).update(properties)
            added = []
            for name, arguments in additions:
                added.extend(await draw_with_resources(client, tool, path, name, arguments))
            return {"expected": expected, "added": added, "unit_code": data["unit_code"],
                    "created_layers": data["created_layers"]}

        async def save(data):
            saved = await tool(client, "drawing_save", drawing=drawing["path"], new_path=str(staged))
            drawing["path"] = saved["path"]
            return data

        async def validate(data):
            if phase:
                await phase("verifying")
            path = drawing["path"]
            unit = await tool(client, "system_variable", name="INSUNITS", drawing=path)
            if unit["value"] != data["unit_code"]:
                raise HTTPException(502, "修改后的图纸单位与来源图纸不一致。")
            for handle, properties in data["expected"].items():
                result = await tool(client, "entity_inspect", drawing=path, handle=handle)
                if any(not cad_value_matches(result.get(key), value) for key, value in properties.items()):
                    raise HTTPException(502, f"修改后的实体 {handle} 未通过属性校验。")
            for handle in data["added"]:
                await tool(client, "entity_inspect", drawing=path, handle=handle)
            created_layers = data.get("created_layers", [])
            if created_layers:
                layers = await tool(client, "layer_list", drawing=path)
                existing = {str(layer["name"]).casefold() for layer in layers.get("layers", [])}
                if not all(name.casefold() in existing for name in created_layers):
                    raise HTTPException(502, "修改后的图纸缺少计划中的标注图层。")
            await tool(client, "drawing_close", drawing=path)
            drawing["path"] = None
            with staged.open("rb") as stream:
                header = stream.read(6)
                if len(header) != 6 or not header.startswith(b"AC10") or not header[4:].isdigit():
                    raise HTTPException(502, "修改后的 DWG 文件校验失败。")
            code = data["unit_code"]
            return {"cadId": str(drawing_id), "entities": len(data["expected"]), "added": len(data["added"]),
                    "unit": next((label for label, number in units.values() if number == code), f"INSUNITS {code}"),
                    "source": source.name, "workflow": "modify"}

        artifact = await execute("engineering_cad_modify", {}, ("prepare", prepare), ("apply", apply),
                                 ("save", save), ("validate", validate))
        staged.replace(target)
        return artifact
