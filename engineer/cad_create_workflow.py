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
from cad_dimension_layout import (inset_label_shifts, note_shifts, caption_shifts, choose_positions,
                                  conflicts, diameter_text_anchor, linear_slides, exchange_lanes, chain_cost, clear_lane_obstacles)
from cad_drawing_style import drawing_layer_lineweights, with_default_text_style
from cad_revision_checks import comparable, verify_revision
from cad_geometry_checks import check_geometry
from cad_plan_contract import PENDING_REQUIREMENT_KINDS, require_executable_checks
from cad_presentation import check_saved_annotations, straight_edges, geometry_bounds, saved_lane_warnings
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


async def repair_created_captions(client, tool, drawing, inspected, targets):
    moves = caption_shifts(inspected, targets)
    if not moves:
        return
    original = {key: inspected[key]["bounds"] for key in moves}

    async def apply(direction):
        for handle, dy in moves.items():
            await tool(client, "entity_transform", drawing=drawing, handle=handle,
                       operation="move", base=[0, 0], second=[0, direction * dy])
        await tool(client, "drawing_save", drawing=drawing)
        for handle in moves:
            inspected[handle] = await tool(client, "entity_inspect", drawing=drawing, handle=handle)

    def at_expected_position(factor):
        for handle, dy in moves.items():
            bounds = inspected[handle].get("bounds")
            if not bounds or any(abs(bounds[i][j] - original[handle][i][j] - j * factor * dy) > 1e-7
                                 for i in (0, 1) for j in (0, 1)):
                return False
        return True

    await apply(1)
    if not at_expected_position(1):
        await apply(-1)
        if not at_expected_position(0):
            raise HTTPException(502, "回退视图标题后位置异常，已停止交付。")


async def repair_inset_labels(client, tool, drawing, calls, outputs, handles, inspected, geometry, previous, *, staged):
    """Commit translations only after the saved bounds and collision set improve."""
    moves = inset_label_shifts(calls, outputs, inspected, geometry)
    note_shifts(calls, outputs, inspected, geometry, moves)
    if not moves:
        return False, previous, {}
    if not drawing or not staged.is_absolute() or Path(drawing).name != staged.name:
        raise HTTPException(502, "临时图档未指定或与任务不符，已停止文字调整。")
    drawing = str(staged)
    original = {key: inspected[key] for key in moves}

    async def apply(direction):
        docs = await tool(client,"drawing_list")
        if not any(doc.get("path") and Path(doc["path"]) == staged and not doc.get("read_only")
                   for doc in docs["drawings"]):
            raise HTTPException(502, "临时图档未打开，已停止文字调整。")
        for key,(dx,dy) in moves.items():
            await tool(client,"entity_transform",drawing=drawing,handle=handles[key],
                       operation="move",base=[0,0],second=[direction*dx,direction*dy])
        saved = await tool(client,"drawing_save",drawing=drawing)
        if not saved.get("path") or Path(saved["path"]) != staged:
            raise HTTPException(502, "图内文字调整后未确认临时图档路径。")
        for key in moves:
            inspected[key] = await tool(client,"entity_inspect",drawing=drawing,handle=handles[key])

    def stable(factor):
        for key,delta in moves.items():
            before, after = original[key], inspected[key]
            if (not after.get("bounds") or after.get("text") != before.get("text")
                    or any(abs(after["bounds"][i][j]-before["bounds"][i][j]-factor*delta[j]) > 1e-6
                           for i in (0,1) for j in (0,1))):
                return False
        return True

    await apply(1)
    passed, notes = check_saved_annotations(calls,outputs,inspected,geometry)
    if stable(1) and (passed or set(notes) < set(previous)):
        return passed, notes, moves
    await apply(-1)
    if not stable(0):
        raise HTTPException(502, "回退图内文字后位置或内容异常，已停止交付。")
    return False, previous, {}


async def repair_created_dimensions(client, tool, drawing, staged, dimensions, texts, targets, matches, circles=(), edges=(), bounds=None, lane_groups=None):
    """Keep a second placement pass only when the saved DWG has fewer collisions."""
    async def placements(geometry, positions):
        for handle, point in positions.items():
            if geometry[handle].get("axis") == "diametric":
                await tool(client, "diameter_set_text_position", drawing=drawing, handle=handle, position=point)
                continue
            first, second = geometry[handle]["witnesses"]
            await tool(client, "dimension_set_witnesses", drawing=drawing, handle=handle,
                       first=first, second=second, dimension_point=point)
        await tool(client, "drawing_save", drawing=drawing)

    def obstacles(snapshot):
        return {**snapshot, "geometry": {"annotation_lines": edges}} if edges else snapshot

    repaired = set()
    try:
        original = await read_saved_geometry(staged, dimensions)
        # Keep narrow spans local before trying long extensions. For longer
        # spans try the margin before TextPosition pins the label in place.
        for mode in ("linear", "lanes", "outside", "margin", "slide", "exchange"):
            exchange = mode == "exchange"
            slide = mode in ("slide", "outside")
            if mode == "margin" and not bounds:
                continue
            if exchange:
                if not lane_groups:
                    continue
                moves = exchange_lanes(obstacles(original), texts, lane_groups, circles)
            elif slide:
                moves = linear_slides(obstacles(original), texts, targets, circles, outside=mode == "outside")
            else:
                eligible = {h for h in targets if mode != "linear" or original.get(h, {}).get("axis") != "diametric"}
                moves = choose_positions(obstacles(original), texts, eligible, circles,
                                         bounds=bounds if mode == "margin" else None)
            if not moves:
                continue
            if slide:
                reverse = {}
                for key, delta in moves.items():
                    result = await tool(client, "linear_dimension_slide", drawing=drawing, handle=key, delta=delta)
                    reverse[key] = result["reverse"]
                await tool(client, "drawing_save", drawing=drawing)
            else:
                await placements(original, moves)
            readback = await read_saved_geometry(staged, dimensions)
            def measured(value):
                # DWG readers can serialize the same length as 18 or 18.0000000000001.
                if isinstance(value, list):
                    return [measured(item) for item in value]
                return float(value) if type(value) is int else value

            def stable(snapshot):
                return all(
                    snapshot.get(handle, {}).get("label_boxes")
                    and all(matches(snapshot[handle].get(key), measured(before[key]))
                            for key in ("axis", "witnesses", "measurement", "text_override") if key in before)
                    for handle, before in original.items() if before.get("label_boxes")
                )

            checked = set(moves) if exchange else targets
            previous = set(conflicts(obstacles(original), texts, checked))
            remaining = set(conflicts(obstacles(readback), texts, checked))
            improved = remaining < previous
            if exchange:
                before = chain_cost(original, moves)
                after = chain_cost(readback, moves) if all(k in readback for k in moves) else before
                improved = (not remaining and after[0] <= before[0] and after[1] < before[1]
                            and after[2] <= before[2]
                            and clear_lane_obstacles(original, readback, moves, edges, circles) and all(
                                matches(readback[k].get("dimension_point"), measured(point))
                                for k, point in moves.items()))
            if not stable(readback) or not improved:
                restore = {key: (diameter_text_anchor(original[key]) if original[key].get("axis") == "diametric"
                                 else original[key]["dimension_point"]) for key in moves}
                if slide:
                    for key, delta in reverse.items():
                        await tool(client, "linear_dimension_slide", drawing=drawing, handle=key, delta=delta)
                    await tool(client, "drawing_save", drawing=drawing)
                else:
                    await placements(original, restore)
                restored = await read_saved_geometry(staged, dimensions)
                if (not stable(restored) or set(conflicts(obstacles(restored), texts, checked)) - previous
                        or (exchange and not all(restored.get(k, {}).get("annotation_lines") and
                                                 matches(restored[k].get("dimension_point"), measured(point))
                                                 for k, point in restore.items()))):
                    raise HTTPException(502, "回退标注排版后测量数据或碰撞状态异常，已停止交付。")
                if not stable(readback):
                    break
                original = restored
                continue
            repaired.update(moves)
            original = readback
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        raise HTTPException(502, "无法回读 AutoCAD 保存后的尺寸标注。") from exc
    return repaired


class DrawingCreationUncertain(HTTPException):
    """The desktop may already have created a document. Require a manual retry."""


async def cad_workflow(service, tool, data_root, calls, unit, unit_code, template, artifact_id=None, phase=None,
                       stages=None, call_outputs=None, call_views=None, runtime_operations=None, requirements=None,
                       component_block=None, sheet=None, revision_check=None, revision_base=None):
    try:
        require_executable_checks(requirements or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from agent_workflows import execute, prepare_components, prepare_call_layers, prepare_text_style, cad_source_copy, cad_value_matches
    # A template may default to a single-byte SHX font. Preserve explicit styles.
    calls = with_default_text_style(calls)
    drawing_id = artifact_id or uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    drawing = None
    area, title_handle, title_values, text_slots = sheet or (None, None, {}, {})
    unicode_slots = {key for key, (text, _) in text_slots.items() if not text.isascii()}
    line_layers = {args["layer"].upper(): args["layer"] for command, args in calls
                   if command in {"draw_line", "draw_circle", "draw_polyline"}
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
                    try:
                        opened = await tool(client, "drawing_new", **({"template_path": str(template)} if template else {}))
                    except HTTPException as exc:
                        # No output file does not mean Documents.Add had no side effects.
                        if exc.status_code < 500:
                            raise
                        raise DrawingCreationUncertain(exc.status_code, f"{exc.detail} 为避免重复新建，请确认图档状态后手动重试。") from exc
                drawing = opened["name"]
                layers = await tool(client, "layer_list", drawing=drawing) if template else {"layers": []}
                operation_layers = [(operation["kind"], {"layer": operation.get("layer")})
                                    for operation in runtime_operations or []]
                if text_slots:
                    operation_layers.append(("text_create", {"layer": "TITLE_BLOCK"}))
                created_layers = await prepare_call_layers(client, tool, drawing, [*data["calls"], *operation_layers])
                if unicode_slots or (template and any(name == "dimension_create" and "annotation_scale" in args
                                                     for name, args in data["calls"])):
                    await tool(client, "text_style_create", drawing=drawing, name="ENGINEER_CN",
                               font_file=r"C:\Windows\Fonts\simhei.ttf", reuse_existing=True)
                else:
                    await prepare_text_style(client, tool, drawing, data["calls"])
                await tool(client, "system_variable", name="INSUNITS", value=unit_code, drawing=drawing)
                if template is None:
                    weights = drawing_layer_lineweights([*data["calls"], *operation_layers])
                    if weights:
                        applied = await tool(client, "drawing_lineweights_apply", drawing=drawing, layers=weights)
                        if applied.get("layers") != weights:
                            raise HTTPException(502, "AutoCAD 未应用图层线宽。")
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
                            if template and name == "dimension_create":
                                arguments = {**arguments, "nominal_only": True}
                            if name == "component_insert":
                                inserted = await tool(client, name, drawing=drawing, **arguments)
                                generated = [inserted["handle"]]
                                components.append({"handle": inserted["handle"], "id": output_id or inserted["handle"],
                                                   "block": inserted["destination_block_name"],
                                                   "name": inserted["source_block_name"],
                                                   "position": [float(n) for n in arguments["position"]],
                                                   "angle": arguments.get("angle", 0), "scale": inserted["scale"]})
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
                for key, (text, slot) in text_slots.items():
                    x, y, _, _, height = slot
                    item = await tool(client, "text_create", drawing=drawing, content=text, insertion_point=[x, y],
                                      height=height, layer="TITLE_BLOCK", **({"style": "ENGINEER_CN"} if key in unicode_slots else {}))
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

            # Workflow output dictionaries interpret dots in keys as nested paths.
            # Keep the ID-indexed readback local until the workflow has succeeded.
            revision_result = {}

            async def validate(data):
                nonlocal drawing
                if phase:
                    await phase("verifying")
                unit_result = await tool(client, "system_variable", name="INSUNITS", drawing=drawing)
                if unit_result["value"] != unit_code:
                    raise HTTPException(502, "保存后的 CAD 图纸单位校验失败。")
                handles_by_id = {output_id: handle for output_id, _, handle in data["entity_refs"] if output_id}
                inspected = {}
                for handle in data["handles"]:
                    actual = await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                    if area and not actual.get("bounds"):
                        actual = await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                    inspected[handle] = actual
                    if area and not inside_sheet(area, actual.get("bounds")):
                        raise HTTPException(502, f"图元 #{handle} 边界 {actual.get('bounds')} 未通过模板绘图区 {area} 核验。")
                layout = next((rule["expected"] for rule in data["requirements"]
                               if rule["kind"] == "annotation_check" and rule["id"] == "__auto_layout"), {})
                if (template is None or area) and not component_block and layout.get("repair_saved_dimensions"):
                    dimensions = {
                        handles_by_id[output].upper(): args for output, (name, args) in zip(call_outputs or [], calls)
                        if output in handles_by_id and name == "dimension_create"
                    }
                    targets = {handle for handle, args in dimensions.items()
                               if args["kind"] in {"aligned", "rotated"} and "annotation_scale" in args
                               and "text_position" not in args}
                    targets.update(handles_by_id[key].upper() for key in layout.get("auto_diameters", [])
                                   if key in handles_by_id and dimensions.get(handles_by_id[key].upper(), {}).get("kind") == "diametric")
                    # Auto layouts can contain model-suggested positions in scaled details.
                    # Manual layouts never enable repair_saved_dimensions.
                    targets.update(handle for handle, args in dimensions.items()
                                   if args["kind"] == "diametric" and "annotation_scale" in args
                                   and "text_position" in args and not args.get("diameter_layout"))
                    # A named side permits reordering on that side, never a free move.
                    eligible_lanes = targets.copy()
                    targets.difference_update(handles_by_id[key].upper() for key in layout.get("fixed_dimensions", [])
                                              if key in handles_by_id)
                    eligible_lanes.intersection_update(targets | {handles_by_id[key].upper()
                        for key in layout.get("side_dimensions", []) if key in handles_by_id})
                    if targets or eligible_lanes:
                        texts = {handle.upper(): [(*info["bounds"][0][:2], *info["bounds"][1][:2])]
                                 for handle, info in inspected.items()
                                 if info.get("type") in {"AcDbText", "AcDbMText"} and info.get("bounds")}
                        grouped = {}
                        for view, call in zip(call_views or (), calls):
                            grouped.setdefault(view, []).append(call)
                        frames = {view: geometry_bounds(group) for view, group in grouped.items()}
                        repaired = await repair_created_dimensions(
                            client, tool, drawing, staged_dwg, dimensions, texts, targets, cad_value_matches,
                            circles=[args for name, args in calls if name == "draw_circle"],
                            edges=[edge for name, args in calls for edge in straight_edges(name, args)],
                            lane_groups={handles_by_id[key].upper(): (view, frames.get(view))
                                         for key, view in zip(call_outputs or (), call_views or ())
                                         if key in handles_by_id and handles_by_id[key].upper() in eligible_lanes},
                            bounds={handles_by_id[key].upper(): frames[view]
                                    for key, view in zip(call_outputs or (), call_views or ()) if key in handles_by_id},
                        )
                        for handle in repaired:
                            inspected[handle] = await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                    captions = {handles_by_id[key] for key, view, (name, args)
                                in zip(call_outputs or (), call_views or (), calls)
                                if view and key in handles_by_id and name == "text_create"
                                and str(args.get("layer")).upper() == "VIEW_LABEL" and args.get("alignment") == "center"}
                    if captions:
                        await repair_created_captions(client, tool, drawing, inspected, captions)
                for output, (name, args) in zip(call_outputs or (), calls):
                    if name != "dimension_create" or "measurement_scale" not in args:
                        continue
                    dimension = inspected[handles_by_id[output]]
                    if not cad_value_matches(dimension.get("measurement_scale"), args["measurement_scale"]):
                        raise HTTPException(502, f"尺寸 {output} 的实际测量比例与视图比例不符。")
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
                handles_by_view = {}
                for _, view_id, handle in data["entity_refs"]:
                    if view_id:
                        handles_by_view.setdefault(view_id, set()).add(handle)
                requirement_results = []
                for component in data["components"]:
                    actual = inspected[component["handle"]]
                    position = actual.get("insertion_point") or []
                    expected = component["position"]
                    rotation = actual.get("rotation")
                    scales = [actual.get(f"{axis}_scale_factor") for axis in "xyz"]
                    if (actual.get("type") != "AcDbBlockReference"
                            or str(actual.get("block_name", "")).casefold() != component["block"].casefold()
                            or not cad_value_matches(position[:len(expected)], expected)
                            or rotation is None
                            or not math.isclose(math.remainder(rotation - component["angle"], math.tau), 0, abs_tol=1e-7)
                            or not cad_value_matches(scales, [component["scale"]] * 3)):
                        raise HTTPException(502, f"保存后的组件 {component['id']} 未通过图块、位置、旋转或比例核验。")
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
                    if requirement.get("target") and not target_handle and kind in {"entity_exists", "text", "dimension"}:
                        passed = False
                    elif kind == "entity_exists":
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
                geometry_outputs = {
                    proof["output"] for item in coverage_requirements
                    for group in item["expected"].get("groups", []) for proof in group
                    if proof.get("rectangle") or "pattern" in proof
                }
                geometry_outputs.update(
                    output for item in coverage_requirements
                    for output in item["expected"].get("geometry", {}).get("outputs", {}).values() if output
                )
                geometry_outputs.update(output for rule in relations for output in relation_outputs(rule))
                if check_annotations:
                    geometry_outputs.update(output for output, (name, args) in zip(call_outputs or [], calls)
                                            if name == "dimension_create" and "annotation_scale" in args)
                indexed = comparable(calls, call_outputs or [])
                geometry_outputs.update(indexed)
                geometry_handles = {handles_by_id[output] for output in geometry_outputs if output in handles_by_id}
                geometry_handles.update(handle for handle, _ in data["styled_lines"])
                if (check_annotations and layout.get("repair_saved_dimensions")
                        and (template is None or area) and not component_block
                        and any(k == "text_create" for k, _ in calls)):
                    legends = {k:args for k,(name,args) in zip(call_outputs or [],calls)
                               if k in handles_by_id and name=="text_create" and args.get("content")}
                    preview = await read_saved_geometry(staged_dwg, geometry_handles | {handles_by_id[k] for k in legends})
                    shapes = {k:preview.get(h.upper(),{}) for k,h in handles_by_id.items() if k in geometry_outputs}
                    for key in legends:
                        shapes[key] = preview.get(handles_by_id[key].upper(),{})
                    items = {k:inspected[h] for k,h in handles_by_id.items()}
                    clean, issues = check_saved_annotations(calls, call_outputs or [], items, shapes)
                    if not clean:
                        _, _, shifts = await repair_inset_labels(
                            client, tool, drawing, calls, call_outputs or [], handles_by_id,
                            items, shapes, issues, staged=staged_dwg.resolve())
                        if shifts:
                            revision_result["labelShifts"] = shifts
                            for key in shifts:
                                inspected[handles_by_id[key]] = items[key]
                                geometry_handles.add(handles_by_id[key])
                if area and any(not inside_sheet(area, item.get("bounds")) for item in inspected.values()):
                    raise HTTPException(502, "标注调整后图元超出模板绘图区，已停止交付。")
                template_dims = {handles_by_id[key].upper() for key, (name, _) in zip(call_outputs or [], calls)
                                 if template and name == "dimension_create" and key in handles_by_id}
                geometry_handles.update(template_dims)
                template_labels = {handles_by_id[key].upper() for key, (name, args) in zip(call_outputs or [], calls)
                                   if template and name == "text_create" and args.get("style") == "ENGINEER_CN"
                                   and key in handles_by_id}
                template_labels.update(item["handle"].upper() for item in data.get("titleTexts", [])
                                       if not item["text"].isascii())
                geometry_handles.update(template_labels)
                # AutoCAD may mark the new drawing dirty again during inspection.
                # Only flush this workflow's private DWG, then verify the closed file.
                await tool(client, "drawing_close", drawing=str(staged_dwg.resolve()), save_if_dirty=True)
                drawing = None
                if not staged_dwg.is_file() or staged_dwg.stat().st_size < 6:
                    raise HTTPException(502, "AutoCAD 未写出有效的 DWG。")
                with staged_dwg.open("rb") as stream:
                    if not stream.read(6).startswith(b"AC10"):
                        raise HTTPException(502, "AutoCAD 输出未通过 DWG 文件校验。")
                try:
                    saved_geometry = await read_saved_geometry(staged_dwg, geometry_handles)
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("Could not read saved DWG geometry", exc_info=True)
                    raise HTTPException(502, "DWG 已保存到临时位置，但无法读取验收所需的几何图元。") from exc
                if any(not saved_geometry.get(h, {}).get("tolerance_free") for h in template_dims):
                    raise HTTPException(502, "保存后无法排除模板附加的尺寸公差，已停止交付。")
                if any(str(saved_geometry.get(h, {}).get("style")).upper() != "ENGINEER_CN" for h in template_labels):
                    raise HTTPException(502, "保存后未能确认新增中文文字样式，已停止交付。")
                for key, delta in revision_result.get("labelShifts",{}).items():
                    moved = saved_geometry.get(handles_by_id[key].upper(),{})
                    expected_point = [x+d for x,d in zip(shapes[key]["text_origin"],delta)]
                    if (moved.get("text") != shapes[key]["text"] or not moved.get("text_origin")
                            or math.dist(moved["text_origin"],expected_point) > 1e-6):
                        raise HTTPException(502, "关闭后回读未能确认图内文字和位置，已停止交付。")
                geometry_by_output = {output: saved_geometry.get(handle.upper(), {}) for output, handle in handles_by_id.items()
                                      if output in geometry_outputs}
                # Retain only what can be tied to a saved entity, never just planned calls.
                revision_result["drawingReadback"] = {
                    "dimensions": [key for key, item in geometry_by_output.items() if "measurement" in item],
                    "diameters": {key: 2 * item["radius"] for key, item in geometry_by_output.items()
                                  if "center" in item and "radius" in item},
                }
                if check_annotations:
                    by_output = {output: inspected[handle] for output, handle in handles_by_id.items()}
                    passed, actual = check_saved_annotations(calls, call_outputs or [], by_output, geometry_by_output)
                    lane_checks = saved_lane_warnings(calls, call_outputs or [], geometry_by_output)
                    for number, warning in enumerate(lane_checks):
                        key = warning["output"]
                        requirement_results.append({"id": f"lane:{key}:{number}", "kind": "annotation_check",
                                                    "passed": False if warning.get("conflict") else None, "target": key,
                                                    "actual": warning["message"]})
                    requirement_results.append({"id": "__auto_layout", "kind": "annotation_check", "passed": passed, "actual": actual})
                geometry_errors = []
                for rule in relations:
                    passed, actual = evaluate_relation(rule, geometry_by_output)
                    requirement_results.append({"id": rule["id"], "kind": rule["kind"], "passed": passed, "actual": actual})
                    if not passed and rule.get("severity", "error") == "error":
                        label = rule.get("source") or rule["id"]
                        geometry_errors.append(f"DWG 几何关系验收未通过：{rule.get('view') or '全图'} · {label} · {actual}。")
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
                        geometry_errors.append(f"DWG 完整性验收未通过：「{requirement['source']}」{failure_detail}")
                if revision_check:
                    try:
                        revision_result["revisionComparison"] = await verify_revision(
                            revision_check, revision_base, handles_by_id, saved_geometry)
                    except (KeyError, OSError, RuntimeError, ValueError, TimeoutError, TypeError) as exc:
                        geometry_errors.append(f"DWG 修订复核未通过，{exc}")
                if geometry_errors:
                    raise HTTPException(502, "\n".join(geometry_errors))
                for role, style in sorted(line_styles.items()):
                    requirement_results.append({"id": role, "kind": "drawing_linetype", "passed": True,
                                                "actual": style["linetype"]})
                return {"cadId": str(drawing_id), "entities": len(data["handles"]), "unit": unit,
                        "verified": True, "template": template.name if template else None,
                        **({"nominalDimensionsVerified": True} if template_dims else {}),
                        **({"sheetAreaVerified": bool(area), "sheetTitleVerified": bool(title_handle or text_slots)}
                           if area or title_handle or text_slots else {}),
                        **({"laneAuditVersion": 1} if check_annotations else {}),
                        "geometryIndexVersion": 1,
                        "geometryHandles": [[key, handle.upper()] for key, handle in handles_by_id.items()
                                            if key in geometry_outputs],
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
                artifact.update(revision_result)
                staged_dwg.replace(target)
                return artifact
            finally:
                if drawing is not None:
                    try:
                        await tool(client, "drawing_close", drawing=drawing, discard_changes=True)
                    except HTTPException:
                        logger.warning("Could not close the CAD workflow staging drawing")
