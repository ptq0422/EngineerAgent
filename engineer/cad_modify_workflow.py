"""AutoCAD 独立执行工作流；由智能体按用户意图选择。"""
import asyncio
import logging
from uuid import uuid4
from starlette.exceptions import HTTPException

from agent_cad import NATIVE_GEOMETRY_EDITS
from cad_coverage import read_saved_geometry
from cad_dimension_layout import choose_positions, conflicts
from cad_resources import draw_with_resources

logger = logging.getLogger(__name__)

PRESERVED_PROPERTIES = ("type", "layer", "color_index", "linetype", "lineweight", "style_name", "dimension_scale")


def verify_native_edit(operation, expected, saved, result):
    from agent_workflows import cad_value_matches, saved_dimension_properties

    if operation == "line_endpoints":
        return all(cad_value_matches(saved.get(key), expected[key][:2]) for key in ("start", "end"))
    if operation == "polyline_vertices":
        return (cad_value_matches(saved.get("vertices"), expected["vertices"])
                and saved.get("closed") is expected["closed"]
                and cad_value_matches(saved.get("bulges", [])[:len(expected["bulges"])], expected["bulges"]))
    values = saved_dimension_properties(result["type"], saved)
    return bool(values) and cad_value_matches(saved.get("measurement"), expected["measurement"]) and all(
        cad_value_matches(values.get(key), expected[key]) for key in ("witnesses", "dimension_point", "rotation_angle"))


async def modify_cad_workflow(service, tool, data_root, source, digest, edits, additions, units, artifact_id=None, phase=None,
                              repair_dimension_layout=False):
    from agent_workflows import (execute, prepare_components, prepare_call_layers, prepare_text_style, cad_source_copy,
                                 cad_value_matches, inspect_edit_entities)
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    async with cad_source_copy(service, tool, data_root, source, False, digest) as (client, drawing, staging, _):
        staged = staging / target.name
        native_ops = {edit.handle: edit.operation for edit in edits if edit.operation in NATIVE_GEOMETRY_EDITS}

        async def prepare(data):
            path = drawing["path"]
            original_unit = await tool(client, "system_variable", name="INSUNITS", drawing=path)
            inspected = await inspect_edit_entities(client, tool, path, dict.fromkeys(edit.handle for edit in edits))
            originals = {row["handle"].upper(): row for row in inspected}
            operations = []
            expected = {}
            for edit in edits:
                original = originals[edit.handle]
                if original.get("editable_model_space") is False:
                    raise HTTPException(422, f"实体 #{edit.handle} 不属于模型空间。")
                name, arguments, properties = edit.tool_call(original)
                operations.append((edit.handle, name, arguments))
                expected.setdefault(edit.handle, {}).update(properties)
            for handle in native_ops:
                for attr in PRESERVED_PROPERTIES:
                    if attr in originals[handle]:
                        expected[handle].setdefault(attr, originals[handle][attr])
            await prepare_components(client, tool, additions)
            created_layers = await prepare_call_layers(client, tool, path, additions)
            await prepare_text_style(client, tool, path, additions)
            return {"unit_code": original_unit["value"], "operations": operations, "expected": expected,
                    "created_layers": created_layers}

        async def apply(data):
            path = drawing["path"]
            for handle, name, arguments in data["operations"]:
                await tool(client, name, drawing=path, handle=handle, **arguments)
            added = []
            for name, arguments in additions:
                added.extend(await draw_with_resources(client, tool, path, name, arguments))
            return {"expected": data["expected"], "added": added, "unit_code": data["unit_code"],
                    "created_layers": data["created_layers"]}

        async def save(data):
            saved = await tool(client, "drawing_save", drawing=drawing["path"], new_path=str(staged))
            drawing["path"] = saved["path"]
            return data

        async def repair_annotations(data):
            focus = {handle for handle, operation in native_ops.items() if operation == "dimension_witnesses"}
            if not (focus or repair_dimension_layout):
                return data
            path = drawing["path"]
            catalog = await tool(client, "drawing_entity_catalog", drawing=path, limit=10000)
            if catalog.get("truncated"):
                raise HTTPException(422, "图元清单超出标注排版能够整图核对的范围。")
            dimensions, texts = {}, {}
            for row in catalog.get("entities", []):
                handle = row["handle"].upper()
                if "Dimension" in row["type"]:
                    dimensions[handle] = row
                elif row["type"] in {"AcDbText", "AcDbMText"} and row.get("bounds"):
                    low, high = row["bounds"]
                    texts[handle] = [(*low[:2], *high[:2])]
            targets = ({handle for handle, row in dimensions.items() if row["type"] in
                        {"AcDbRotatedDimension", "AcDbAlignedDimension"}} if repair_dimension_layout else focus)
            try:
                native = await read_saved_geometry(staged, dimensions)
                for _ in range(2):
                    moves = choose_positions(native, texts, targets)
                    if not moves:
                        break
                    for handle, point in moves.items():
                        geom = native[handle]
                        first, second = geom["witnesses"]
                        await tool(client, "dimension_set_witnesses", drawing=path, handle=handle,
                                   first=first, second=second, dimension_point=point)
                        native_ops[handle] = "dimension_witnesses"
                        properties = data["expected"].setdefault(handle, {})
                        for attr in (*PRESERVED_PROPERTIES, "text_override"):
                            if attr in dimensions[handle]:
                                properties.setdefault(attr, dimensions[handle][attr])
                        properties.setdefault("witnesses", [first, second])
                        properties.setdefault("rotation_angle", geom["rotation_angle"])
                        properties.setdefault("measurement", geom["measurement"])
                        properties["dimension_point"] = point
                    await tool(client, "drawing_save", drawing=path)
                    native = await read_saved_geometry(staged, dimensions)
            except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                raise HTTPException(502, "无法回读修改图纸的标注范围。") from exc
            issues = conflicts(native, texts, targets)
            if missing := targets - {handle for handle, fact in native.items() if fact.get("label_boxes")}:
                issues.append("无法读取尺寸文字 " + "、".join(f"#{handle}" for handle in sorted(missing)))
            data["annotation_check"] = {"id": "__modified_layout", "kind": "annotation_check", "passed": not issues,
                "actual": issues or "已核对保存后的尺寸文字和引线"}
            return data

        async def validate(data):
            if phase:
                await phase("verifying")
            path = drawing["path"]
            unit = await tool(client, "system_variable", name="INSUNITS", drawing=path)
            if unit["value"] != data["unit_code"]:
                raise HTTPException(502, "修改后的图纸单位与来源图纸不一致。")
            try:
                saved_geometry = await read_saved_geometry(staged, native_ops) if native_ops else {}
            except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                raise HTTPException(502, "修改后的 DWG 无法回读原生几何，未发布本次成果。") from exc
            requirements = [data["annotation_check"]] if data.get("annotation_check") else []
            for handle, properties in data["expected"].items():
                result = await tool(client, "entity_inspect", drawing=path, handle=handle)
                native = native_ops.get(handle)
                if native and not verify_native_edit(native, properties, saved_geometry.get(handle, {}), result):
                    raise HTTPException(502, f"修改后的实体 #{handle} 未通过 DWG 几何回读。")
                dxf_fields = {"witnesses", "dimension_point", "rotation_angle"} if native == "dimension_witnesses" else set()
                if any(not cad_value_matches(result.get(key), value) for key, value in properties.items() if key not in dxf_fields):
                    raise HTTPException(502, f"修改后的实体 {handle} 未通过属性校验。")
                if native:
                    actual = (f"测量点已更新，实测 {properties['measurement']:g}" if native == "dimension_witnesses"
                              else "几何已回读，保留原句柄")
                    requirements.append({"id": handle, "kind": native, "passed": True, "actual": actual})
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
                    "source": source.name, "workflow": "modify", "verified": True, "requirements": requirements}

        artifact = await execute("engineering_cad_modify", {}, ("prepare", prepare), ("apply", apply),
                                 ("save", save), ("repair_annotations", repair_annotations), ("validate", validate))
        staged.replace(target)
        return artifact
