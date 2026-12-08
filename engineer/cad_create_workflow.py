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

logger = logging.getLogger(__name__)

async def cad_workflow(service, tool, data_root, calls, unit, unit_code, template, artifact_id=None, phase=None,
                       stages=None, call_outputs=None, call_views=None, runtime_operations=None, requirements=None,
                       component_block=None):
    from agent_workflows import execute, prepare_components, prepare_call_layers, prepare_text_style, cad_source_copy, cad_value_matches
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    drawing = None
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
                created_layers = await prepare_call_layers(client, tool, drawing, [*data["calls"], *operation_layers])
                await prepare_text_style(client, tool, drawing, data["calls"])
                await tool(client, "system_variable", name="INSUNITS", value=unit_code, drawing=drawing)
                for role, layer in sorted(line_layers.items()):
                    line_styles[role] = await tool(client, "layer_apply_drawing_linetype", drawing=drawing,
                                                   name=layer, role=role)
                # Workflow state treats dots in map keys as paths. Keep logical IDs as values.
                return {"handles": [], "entity_refs": [], "styled_lines": [],
                        "layers": [layer["name"] for layer in layers["layers"]] + created_layers,
                        "runtime_operations": runtime_operations or [], "requirements": requirements or []}

            def draw_stage(title, stage_calls, stage_outputs, stage_views):
                async def draw(data):
                    handles = list(data["handles"])
                    entity_refs = list(data["entity_refs"])
                    styled_lines = list(data["styled_lines"])
                    with activity("tool", title):
                        for index, (name, arguments) in enumerate(stage_calls):
                            role = str(arguments.get("layer")).upper() if name == "draw_line" else ""
                            style = None if arguments.get("_styling") else line_styles.get(role)
                            if style:
                                cycle = sum(map(abs, style["pattern"])) * style["global_scale"]
                                length = math.dist(arguments["start"], arguments["end"])
                                arguments = {**arguments, "linetype_scale": min(1.0, length / (2 * cycle))}
                            generated = await draw_with_resources(client, tool, drawing, name, arguments)
                            handle = generated[0]
                            handles.extend(generated)
                            if style:
                                styled_lines.append([handle, role])
                            output_id = stage_outputs[index] if index < len(stage_outputs) else None
                            if output_id:
                                view_id = stage_views[index] if index < len(stage_views) else None
                                entity_refs.append([output_id, view_id, handle])
                                entity_refs.extend([None, view_id, extra] for extra in generated[1:] if view_id)
                    return {**data, "handles": handles, "entity_refs": entity_refs, "styled_lines": styled_lines}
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
                for handle in data["handles"]:
                    await tool(client, "entity_inspect", drawing=drawing, handle=handle)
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
                coverage_requirements = []
                for requirement in data["requirements"]:
                    kind = requirement["kind"]
                    if kind == "request_coverage":
                        coverage_requirements.append(requirement)
                        continue
                    expected = requirement.get("expected", {})
                    target_handle = handles_by_id.get(requirement.get("target"))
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
                                inspected = await tool(client, "entity_inspect", drawing=drawing, handle=row["handle"])
                                actual = inspected.get("diameter")
                                if actual is None and inspected.get("radius") is not None:
                                    actual = float(inspected["radius"]) * 2
                                if actual is not None and abs(float(actual) - expected_value) <= float(expected.get("tolerance", 1e-7)):
                                    matches.append(row)
                                continue
                            if not str(row.get("type", "")).casefold().endswith("dimension"):
                                continue
                            inspected = await tool(client, "entity_inspect", drawing=drawing, handle=row["handle"])
                            if inspected.get("measurement") is not None and abs(float(inspected["measurement"]) - expected_value) <= float(expected.get("tolerance", 1e-7)):
                                matches.append(row)
                        passed = len(matches) >= int(expected.get("minimum", 1))
                    elif kind == "layer_exists":
                        layers = await tool(client, "layer_list", drawing=drawing)
                        passed = any(layer["name"] == expected.get("name") for layer in layers.get("layers", []))
                    elif kind == "view_exists":
                        view_id = requirement.get("view") or requirement.get("target")
                        passed = bool(handles_by_view.get(view_id))
                    elif kind in {"projection_alignment", "deferred"}:
                        passed = False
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
                geometry_handles = {handles_by_id[output] for output in geometry_outputs if output in handles_by_id}
                geometry_handles.update(handle for handle, _ in data["styled_lines"])
                try:
                    saved_geometry = await read_saved_geometry(staged_dwg, geometry_handles)
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("Could not read saved DWG geometry", exc_info=True)
                    raise HTTPException(502, "DWG 已保存到临时位置，但无法读取验收所需的几何图元。") from exc
                geometry_by_output = {output: saved_geometry.get(handle.upper(), {}) for output, handle in handles_by_id.items()
                                      if output in geometry_outputs}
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
