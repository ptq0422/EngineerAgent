"""AutoCAD 独立执行工作流；由智能体按用户意图选择。"""
import asyncio
import logging
import math
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from starlette.exceptions import HTTPException
from cad_resources import draw_with_resources
from agent_activity import activity
from cad_coverage import read_saved_geometry, verify_saved_coverage
from cad_geometry_checks import check_geometry
from cad_plan_contract import PENDING_REQUIREMENT_KINDS, require_executable_checks
from cad_presentation import check_saved_annotations
from cad_relations import RELATION_KINDS, evaluate_relation, relation_outputs

logger = logging.getLogger(__name__)

def sheet_metadata(profile, fields):
    area = profile.get("model_area")
    if area is not None and (not isinstance(area, list) or len(area) != 4
            or not all(type(value) in (int, float) and math.isfinite(value) for value in area)
            or area[0] >= area[2] or area[1] >= area[3]):
        raise ValueError("模板 model_area 需要有效的模型空间矩形。")
    if not fields:
        return area, None, {}, {}
    title = profile.get("title_block")
    if not isinstance(title, dict):
        raise ValueError("模板未登记可编辑标题栏。")
    handle, mapping = title.get("handle"), title.get("fields")
    slots = title.get("text_slots", {})
    if not isinstance(slots, dict) or not all(text.strip() and len(text) <= 120 for text in fields.values()):
        raise ValueError("标题栏字段与模板档案不匹配。")
    tags, text_slots = {}, {}
    for key, text in fields.items():
        slot = slots.get(key)
        if isinstance(slot, list) and len(slot) == 5 and all(type(v) in (int, float) and math.isfinite(v) for v in slot):
            x, y, right, top, height = slot
            if x < right and 0 < height <= top - y:
                text_slots[key] = (text, slot)
                continue
        tag = mapping.get(key) if isinstance(mapping, dict) else None
        if not isinstance(handle, str) or not isinstance(tag, str) or not tag.strip() or tag.upper() in tags:
            raise ValueError(f"模板没有为「{key}」登记可编辑属性或文字格。")
        tags[tag.upper()] = text
    return area, handle if tags else None, tags, text_slots


def inside_sheet(area, bounds):
    if not bounds or len(bounds) != 2 or any(len(point) < 2 for point in bounds):
        return False
    return all(area[axis] - 1e-7 <= point[axis] <= area[axis + 2] + 1e-7
               for point in bounds for axis in range(2))


async def cad_workflow(service, tool, data_root, calls, unit, unit_code, template, artifact_id=None, phase=None,
                       stages=None, call_outputs=None, call_views=None, runtime_operations=None, requirements=None,
                       component_block=None, sheet=None):
    try:
        require_executable_checks(requirements or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from agent_workflows import execute, prepare_components, prepare_call_layers, prepare_text_style, cad_source_copy, cad_value_matches
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    drawing = None
    area, title_handle, title_values, text_slots = sheet or (None, None, {}, {})
    line_layers = {args["layer"].upper(): args["layer"] for command, args in calls if command == "draw_line"
                   and not args.get("_styling") and str(args.get("layer")).upper() in {"CENTER", "HIDDEN"}}
    line_styles = {}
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
                operation_layers = [(operation["kind"], {"layer": operation.get("layer")})
                                    for operation in runtime_operations or []]
                if text_slots:
                    operation_layers.append(("text_create", {"layer": "TITLE_BLOCK"}))
                created_layers = await prepare_call_layers(client, tool, drawing, [*data["calls"], *operation_layers])
                await prepare_text_style(client, tool, drawing, data["calls"])
                await tool(client, "system_variable", name="INSUNITS", value=unit_code, drawing=drawing)
                for role, layer in sorted(line_layers.items()):
                    line_styles[role] = await tool(client, "layer_apply_drawing_linetype", drawing=drawing,
                                                   name=layer, role=role)
                # Workflow state treats dots in map keys as paths. Keep logical IDs as values.
                return {"handles": [], "entity_refs": [], "styled_lines": [], "components": [],
                        "layers": [layer["name"] for layer in layers["layers"]] + created_layers,
                        "runtime_operations": runtime_operations or [], "requirements": requirements or []}

            def draw_stage(title, stage_calls, stage_outputs, stage_views):
                async def draw(data):
                    handles = list(data["handles"])
                    entity_refs = list(data["entity_refs"])
                    styled_lines = list(data["styled_lines"])
                    components = list(data["components"])
                    with activity("tool", title):
                        for index, (name, arguments) in enumerate(stage_calls):
                            role = str(arguments.get("layer")).upper() if name == "draw_line" else ""
                            style = None if arguments.get("_styling") else line_styles.get(role)
                            if style:
                                cycle = sum(map(abs, style["pattern"])) * style["global_scale"]
                                length = math.dist(arguments["start"], arguments["end"])
                                arguments = {**arguments, "linetype_scale": min(1.0, length / (2 * cycle))}
                            output_id = stage_outputs[index] if index < len(stage_outputs) else None
                            if name == "component_insert":
                                inserted = await tool(client, name, drawing=drawing, **arguments)
                                generated = [inserted["handle"]]
                                components.append({"handle": inserted["handle"], "id": output_id or inserted["handle"],
                                                   "block": inserted["destination_block_name"],
                                                   "name": inserted["source_block_name"],
                                                   "position": [float(n) for n in arguments["position"]]})
                            else:
                                generated = await draw_with_resources(client, tool, drawing, name, arguments)
                            handle = generated[0]
                            handles.extend(generated)
                            if style:
                                styled_lines.append([handle, role])
                            if output_id:
                                view_id = stage_views[index] if index < len(stage_views) else None
                                entity_refs.append([output_id, view_id, handle])
                                entity_refs.extend([None, view_id, extra] for extra in generated[1:] if view_id)
                    return {**data, "handles": handles, "entity_refs": entity_refs, "styled_lines": styled_lines,
                            "components": components}
                return draw

            async def apply_runtime_operations(data):
                handles_by_id = {output_id: handle for output_id, _, handle in data["entity_refs"] if output_id}
                for operation in data["runtime_operations"]:
                    if operation["kind"] != "hatch":
                        raise HTTPException(422, f"暂不支持的运行时操作：{operation['kind']}。")
                    try:
                        boundary_handles = [handles_by_id[ref] for ref in operation["boundary_refs"]]
                    except KeyError as exc:
                        raise HTTPException(422, f"填充操作引用了未生成的边界：{exc.args[0]}。") from None
                    resource = operation.get("pattern_resource")
                    options = {"pattern_file": resource["path"]} if resource else {}
                    result = await tool(client, "boundary_create", drawing=drawing, kind="hatch",
                                        handles=boundary_handles, pattern=operation["pattern"], **options)
                    for entity in result.get("entities", []):
                        handle = entity["handle"]
                        await tool(client, "entity_style", drawing=drawing, handle=handle,
                                   property_name="layer", value=operation["layer"])
                        data["handles"].append(handle)
                        if operation.get("view"):
                            data["entity_refs"].append([None, operation["view"], handle])
                    for output_id in operation["outputs"]:
                        if result.get("entities"):
                            handle = result["entities"][0]["handle"]
                            handles_by_id[output_id] = handle
                            data["entity_refs"].append([output_id, operation.get("view"), handle])
                return data

            async def fill_title(data):
                if title_handle:
                    await tool(client, "sheet_title_attributes", drawing=drawing, handle=title_handle, values=title_values)
                inserted = []
                for text, slot in text_slots.values():
                    x, y, _, _, height = slot
                    item = await tool(client, "text_create", drawing=drawing, content=text, insertion_point=[x, y],
                                      height=height, layer="TITLE_BLOCK")
                    actual = await tool(client, "entity_inspect", drawing=drawing, handle=item["handle"])
                    cell = (x - 0.2, y - height * 0.3, slot[2], slot[3])
                    if not inside_sheet(cell, actual.get("bounds")):
                        raise HTTPException(422, "标题栏文字超出已登记的单元格。")
                    inserted.append({"handle": item["handle"], "text": text, "bounds": cell})
                return {**data, "titleTexts": inserted}

            async def save(data):
                nonlocal drawing
                if component_block:
                    block = await tool(client, "block_create", drawing=drawing, name=component_block["block_name"],
                                       base=component_block["base_point"], handles=data["handles"], unit_code=unit_code)
                    if block.get("count") != len(data["handles"]):
                        raise HTTPException(502, "组件图块定义未包含全部计划几何。")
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
                inspected = {}
                for handle in data["handles"]:
                    actual = await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                    inspected[handle] = actual
                    if area and not inside_sheet(area, actual.get("bounds")):
                        raise HTTPException(502, "保存后图元未通过图框区域核验。")
                if title_handle:
                    actual = await tool(client, "sheet_title_attributes", drawing=drawing, handle=title_handle)
                    if any(actual["values"].get(tag) != text for tag, text in title_values.items()):
                        raise HTTPException(502, "保存后标题栏属性与任务单不符。")
                for item in data.get("titleTexts", []):
                    actual = await tool(client, "entity_inspect", drawing=drawing, handle=item["handle"])
                    if actual.get("text") != item["text"] or not inside_sheet(item["bounds"], actual.get("bounds")):
                        raise HTTPException(502, "保存后标题栏文字未通过内容和位置校验。")
                if data["layers"]:
                    layers = await tool(client, "layer_list", drawing=drawing)
                    if not set(data["layers"]).issubset(layer["name"] for layer in layers["layers"]):
                        raise HTTPException(502, "保存后的 CAD 图纸缺少模板图层。")
                catalog = await tool(client, "drawing_entity_catalog", drawing=drawing, limit=10000)
                rows = catalog.get("entities", [])
                rows_by_handle = {row["handle"]: row for row in rows}
                handles_by_id = {output_id: handle for output_id, _, handle in data["entity_refs"] if output_id}
                handles_by_view = {}
                for _, view_id, handle in data["entity_refs"]:
                    if view_id:
                        handles_by_view.setdefault(view_id, set()).add(handle)
                requirement_results = []
                for component in data["components"]:
                    actual = inspected[component["handle"]]
                    position = actual.get("insertion_point") or []
                    expected = component["position"]
                    if (actual.get("type") != "AcDbBlockReference"
                            or str(actual.get("block_name", "")).casefold() != component["block"].casefold()
                            or not cad_value_matches(position[:len(expected)], expected)):
                        raise HTTPException(502, f"保存后的组件 {component['id']} 未通过图块或位置核验。")
                    requirement_results.append({"id": f"component:{component['id']}", "kind": "component_placement",
                                                "passed": True, "actual": component["name"]})
                coverage_requirements = []
                relations = []
                check_annotations = False
                for requirement in data["requirements"]:
                    kind = requirement["kind"]
                    if kind in RELATION_KINDS:
                        relations.append(requirement)
                        continue
                    if kind == "request_coverage":
                        coverage_requirements.append(requirement)
                        continue
                    expected = requirement.get("expected", {})
                    target_handle = handles_by_id.get(requirement.get("target"))
                    if kind == "annotation_check" and requirement["id"] == "__auto_layout":
                        check_annotations = True
                        continue
                    if kind == "entity_exists":
                        entity_type = str(expected.get("entity_type", "")).casefold()
                        candidate_handles = (handles_by_view.get(requirement["view"], set())
                                             if requirement.get("view") else None)
                        if target_handle:
                            candidate_handles = ({target_handle} if candidate_handles is None
                                                 else candidate_handles & {target_handle})
                        matches = [row for row in rows if (candidate_handles is None or row["handle"] in candidate_handles)
                                   and (not entity_type or str(row.get("type", "")).casefold().endswith(entity_type))
                                   and (not expected.get("layer") or row.get("layer") == expected["layer"])]
                        passed = len(matches) >= int(expected.get("minimum", 1))
                    elif kind == "text":
                        candidate_handles = (handles_by_view.get(requirement["view"], set())
                                             if requirement.get("view") else None)
                        if target_handle:
                            candidate_handles = ({target_handle} if candidate_handles is None
                                                 else candidate_handles & {target_handle})
                        matches = [row for row in rows if (candidate_handles is None or row["handle"] in candidate_handles)
                                   and str(row.get("text", "")) == str(expected.get("content", ""))]
                        passed = len(matches) >= int(expected.get("minimum", 1))
                    elif kind == "dimension":
                        expected_value = float(expected.get("value", expected.get("diameter")))
                        matches = []
                        candidates = ([row for row in rows if row["handle"] == target_handle]
                                      if target_handle else rows)
                        if requirement.get("view"):
                            view_handles = handles_by_view.get(requirement["view"], set())
                            candidates = [row for row in candidates if row["handle"] in view_handles]
                        for row in candidates:
                            if target_handle and "diameter" in expected:
                                entity = inspected.get(row["handle"]) or await tool(client, "entity_inspect", drawing=drawing, handle=row["handle"])
                                actual = entity.get("diameter")
                                if actual is None and entity.get("radius") is not None:
                                    actual = float(entity["radius"]) * 2
                                if actual is not None and abs(float(actual) - expected_value) <= float(expected.get("tolerance", 1e-7)):
                                    matches.append(row)
                                continue
                            if not str(row.get("type", "")).casefold().endswith("dimension"):
                                continue
                            entity = inspected.get(row["handle"]) or await tool(client, "entity_inspect", drawing=drawing, handle=row["handle"])
                            if entity.get("measurement") is not None and abs(float(entity["measurement"]) - expected_value) <= float(expected.get("tolerance", 1e-7)):
                                matches.append(row)
                        passed = len(matches) >= int(expected.get("minimum", 1))
                    elif kind == "layer_exists":
                        layers = await tool(client, "layer_list", drawing=drawing)
                        passed = any(layer["name"] == expected.get("name") for layer in layers.get("layers", []))
                    elif kind == "view_exists":
                        view_id = requirement.get("view") or requirement.get("target")
                        passed = bool(handles_by_view.get(view_id))
                    elif kind in PENDING_REQUIREMENT_KINDS:
                        requirement_results.append({"id": requirement.get("id", ""), "kind": kind, "passed": None})
                        continue
                    else:
                        raise HTTPException(422, f"暂不支持的验收规则：{kind}。")
                    requirement_results.append({"id": requirement.get("id", ""), "kind": kind, "passed": passed})
                    if not passed and requirement.get("severity", "error") == "error":
                        raise HTTPException(502, f"图纸验收未通过：{requirement.get('id') or kind}。")
                await tool(client, "drawing_close", drawing=drawing)
                drawing = None
                if not staged_dwg.is_file() or staged_dwg.stat().st_size < 6:
                    raise HTTPException(502, "AutoCAD 未写出有效的 DWG。")
                with staged_dwg.open("rb") as stream:
                    if not stream.read(6).startswith(b"AC10"):
                        raise HTTPException(502, "AutoCAD 输出未通过 DWG 文件校验。")
                geometry_outputs = {
                    proof["output"] for item in coverage_requirements
                    for group in item["expected"].get("groups", []) for proof in group if proof.get("rectangle")
                }
                geometry_outputs.update(
                    output for item in coverage_requirements
                    for output in item["expected"].get("geometry", {}).get("outputs", {}).values() if output
                )
                geometry_outputs.update(output for rule in relations for output in relation_outputs(rule))
                if check_annotations:
                    geometry_outputs.update(output for output, (name, args) in zip(call_outputs or [], calls)
                                            if name == "dimension_create" and "annotation_scale" in args)
                geometry_handles = {handles_by_id[output] for output in geometry_outputs if output in handles_by_id}
                geometry_handles.update(handle for handle, _ in data["styled_lines"])
                try:
                    saved_geometry = await read_saved_geometry(staged_dwg, geometry_handles)
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("Could not read saved DWG geometry", exc_info=True)
                    raise HTTPException(502, "DWG 已保存到临时位置，但无法读取验收所需的几何图元。") from exc
                geometry_by_output = {output: saved_geometry.get(handle.upper(), {}) for output, handle in handles_by_id.items()
                                      if output in geometry_outputs}
                if check_annotations:
                    by_output = {output: inspected[handle] for output, handle in handles_by_id.items()}
                    passed, actual = check_saved_annotations(calls, call_outputs or [], by_output, geometry_by_output)
                    requirement_results.append({"id": "__auto_layout", "kind": "annotation_check", "passed": passed, "actual": actual})
                for rule in relations:
                    passed, actual = evaluate_relation(rule, geometry_by_output)
                    requirement_results.append({"id": rule["id"], "kind": rule["kind"], "passed": passed, "actual": actual})
                    if not passed and rule.get("severity", "error") == "error":
                        label = rule.get("source") or rule["id"]
                        raise HTTPException(502, f"DWG 几何关系验收未通过：{rule.get('view') or '全图'} · {label} · {actual}。")
                for handle, role in data["styled_lines"]:
                    entity = saved_geometry.get(handle.upper(), {})
                    actual = entity.get("linetype", {})
                    expected_style = line_styles[role]
                    if (str(entity.get("layer", "")).upper() != role
                            or str(actual.get("name", "")).casefold() != expected_style["linetype"].casefold()
                            or actual.get("pattern") != expected_style["pattern"]):
                        raise HTTPException(502, f"DWG 线型验收未通过：{role} 图层 #{handle} 应使用 {expected_style['linetype']}。")
                    cycle = sum(map(abs, actual["pattern"])) * actual["scale"]
                    if cycle > math.dist(entity["start"], entity["end"]) * (1 + 1e-6):
                        raise HTTPException(502, f"DWG 线型验收未通过：{role} 图层 #{handle} 的线型比例无法显示完整一组线段。")
                for requirement in coverage_requirements:
                    expected = requirement["expected"]
                    if "geometry" in expected:
                        passed, expected_text, actual = check_geometry(expected["geometry"], geometry_by_output)
                        failure_detail = f"预期 {expected_text}，DWG 实测 {actual}。"
                    else:
                        passed, actual = verify_saved_coverage(expected, rows_by_handle, handles_by_id, saved_geometry)
                        qualifier = "至少 " if expected["minimum"] else ""
                        failure_detail = f"要求 {qualifier}{expected['count']} 项，实际核对到 {actual} 项。"
                    requirement_results.append({"id": requirement["id"], "kind": requirement["kind"],
                                                "passed": passed, "actual": actual})
                    if not passed:
                        raise HTTPException(502, f"DWG 完整性验收未通过：「{requirement['source']}」{failure_detail}")
                for role, style in sorted(line_styles.items()):
                    requirement_results.append({"id": role, "kind": "drawing_linetype", "passed": True,
                                                "actual": style["linetype"]})
                return {"cadId": str(drawing_id), "entities": len(data["handles"]), "unit": unit,
                        "verified": True, "template": template.name if template else None,
                        **({"sheetAreaVerified": bool(area), "sheetTitleVerified": bool(title_handle or text_slots)}
                           if area or title_handle or text_slots else {}),
                        "requirements": requirement_results}

            try:
                steps = []
                offset = 0
                for index, stage in enumerate(stages or [{"title": "绘制图元", "entity_count": len(calls)}], 1):
                    end = offset + stage["entity_count"]
                    steps.append((f"draw_{index}", draw_stage(stage["title"], calls[offset:end],
                                                              (call_outputs or [])[offset:end],
                                                              (call_views or [])[offset:end])))
                    offset = end
                if offset != len(calls):
                    raise HTTPException(422, "绘制计划没有覆盖全部图元，请重新规划。")
                runtime_step = [("operations", apply_runtime_operations)] if runtime_operations else []
                if title_handle or text_slots:
                    runtime_step.append(("fill_title", fill_title))
                artifact = await execute("engineering_cad_create", {"calls": calls},
                                         ("prepare", prepare), *steps, *runtime_step, ("save", save), ("validate", validate))
                staged_dwg.replace(target)
                return artifact
            finally:
                if drawing is not None:
                    try:
                        await tool(client, "drawing_close", drawing=drawing, discard_changes=True)
                    except HTTPException:
                        logger.warning("Could not close the CAD workflow staging drawing")
