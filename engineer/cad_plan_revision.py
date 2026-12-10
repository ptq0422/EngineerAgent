"""Derive a confirmed drawing version from its original feature relationships."""

from copy import deepcopy
import math
import os
from pathlib import Path
import re

from starlette.exceptions import HTTPException

from agent_cad import cad_source_path
from agent_outputs import drawing_title_for_delivery
from cad_geometry_checks import obround_profile
from cad_plan import CadPlanV2, normalize_plan
from cad_plan_contract import HOSTED_OPENING_KINDS, _reference_list
from engineering_parameters import FACTORS
from engineering_tasks import digest


def verify_revision_base(base):
    for name in ("archive", "published"):
        path_text = base.get(name)
        if not path_text:
            continue
        path = Path(path_text)
        if not path.is_file() or path.is_symlink() or digest(path) != base["sha256"]:
            raise HTTPException(409, "来源 DWG 已移动或修改。请基于当前文件重新核对，避免丢失手工改动。")


def active_create_task(tasks, drawing, *, workspace_path=None):
    if not drawing:
        return None
    key = os.path.normcase(os.path.normpath(drawing))
    if workspace_path and not os.path.isabs(drawing) and drawing.lower().endswith(".dwg"):
        try:
            path = cad_source_path(drawing, set(), Path(workspace_path), workspace_path)
        except HTTPException:
            return None
        key = os.path.normcase(os.path.normpath(path))
    for task in tasks:
        if task["status"] != "completed" or task["kind"] != "create":
            continue
        result = task.get("result") or {}
        path = result.get("savedPath")
        if result.get("cadId") and (result["cadId"] == drawing or (path and key == os.path.normcase(os.path.normpath(path)))):
            return task
    return None


def revision_slots(plan):
    if (not plan.get("planV2") or plan.get("coverage") or plan.get("drawingParameters")
            or any(rule.get("id", "").startswith("source_acceptance:") for rule in plan.get("requirements", []))):
        return []
    slots = []
    model = plan["planV2"]
    projected = {ref for op in [*model.get("operations", []), *model.get("annotations", [])]
                 if op["kind"] == "plate_edge_view" for ref in _reference_list(op["inputs"].get("feature_refs"))}
    for feature in model.get("features", []):
        properties = feature.get("properties", {})
        geometry = feature.get("geometry", {})
        if (properties.get("role") != "obround_slot" or geometry.get("circular_reliefs")
                or not {feature["id"], properties.get("pattern")}.intersection(projected)):
            continue
        profile = {**geometry, "vertices": geometry.get("points") or geometry.get("vertices") or []}
        if facts := obround_profile(profile):
            slots.append({"id": feature["id"], "view": feature.get("view"), "group": properties.get("pattern"), **facts})
    return slots


def revision_openings(plan):
    if (not plan.get("planV2") or plan.get("coverage") or plan.get("drawingParameters")
            or any(rule.get("id", "").startswith("source_acceptance:") for rule in plan.get("requirements", []))):
        return []
    return [{"id": feature["id"], "name": feature.get("properties", {}).get("name") or feature["id"],
             "kind": feature["kind"], "width": feature["geometry"]["width"], "wall": feature["geometry"]["wall"],
             "hinge": feature["geometry"].get("hinge")}
            for feature in plan["planV2"]["features"] if feature["kind"].casefold() in HOSTED_OPENING_KINDS]


def plan_opening_revision(base_task, base, opening_id, width_mm, preserve):
    verify_revision_base(base)
    original = base_task["plan"]
    opening = next((item for item in revision_openings(original) if item["id"] == opening_id), None)
    if opening is None:
        raise ValueError("请指定当前计划中关联到墙段的门窗开口。")
    plan = deepcopy(original["planV2"])
    opened = next(item for item in plan["features"] if item["id"] == opening_id)
    shape = opened["geometry"]
    width = width_mm / FACTORS[plan["unit"]]
    before = shape["width"]
    if not math.isfinite(width) or width <= 0 or math.isclose(before, width, rel_tol=0, abs_tol=1e-7):
        raise ValueError("新开口宽度须为正数，且与当前宽度不同。")
    fixed = (opening["hinge"] or "center") if preserve == "default" else preserve
    if fixed not in {"start", "center", "end"}:
        raise ValueError("请指定保持开口起侧、中心或终侧的位置。")
    shape["offset"] -= (width - before) * {"start": 0, "center": 0.5, "end": 1}[fixed]
    shape["width"] = width
    title = drawing_title_for_delivery(original.get("outputTitle")) or "二维图纸"
    if not title.endswith(" - 开口修订"):
        title += " - 开口修订"
    plan.update(output_title=title, stages=[])
    geometry = deepcopy(original["geometry"])
    template = original.get("template") or {}
    v2, compiled = normalize_plan(None, CadPlanV2.model_validate(plan),
                                  layout_annotations=not template or geometry.get("sheet") is not None,
                                  sheet_layout=geometry.get("sheet") is not None,
                                  sheet_area=template.get("profile", {}).get("model_area"))
    v2 = v2.model_copy(update={"stages": compiled["stages"]})
    geometry.update(plan=v2.model_dump(mode="json"), stages=compiled["stages"], output_title=title)
    payload = {key: value for key, value in original.items()
               if key not in {"dependsOn", "projectComponents", "openingChanges", "slotChanges"}}
    payload.update(calls=compiled["calls"], callOutputs=compiled["call_outputs"], callViews=compiled["call_views"],
                   runtimeOperations=compiled["runtime_operations"], requirements=compiled["requirements"],
                   viewOutputs=compiled["view_outputs"], planV2=v2.model_dump(mode="json"), geometry=geometry,
                   outputTitle=title, revisionBase=base,
                   openingChanges=[{**opening, "before": before, "after": width, "fixed": fixed}])
    return payload


def _revise_note(note, slots):
    if "槽" not in note:
        return note
    for slot in slots:
        length, width, updated = (f"{slot[key]:g}" for key in ("before", "width", "after"))
        length, width = map(re.escape, (length, width))
        multiply = r"(\s*[×xX*]\s*)"
        note = re.sub(rf"(?<![\d.]){length}{multiply}({width})(?![\d.])", lambda m: updated + m[1] + m[2], note)
        note = re.sub(rf"(?<![\d.])({width}){multiply}{length}(?![\d.])", lambda m: m[1] + m[2] + updated, note)
        note = re.sub(rf"(槽(?:总)?长(?:度)?\s*[：:=]?\s*){length}(?![\d.])", lambda m: m[1] + updated, note)
        chord = re.escape(f"{slot['before'] - slot['width']:g}")
        note = re.sub(rf"(槽(?:两)?端(?:圆心距|中心距)\s*[：:=]?\s*){chord}(?![\d.])",
                      lambda m: m[1] + f"{slot['after'] - slot['width']:g}", note)
    return note


def _slot_fits_outline(slot, outline):
    geometry = outline["geometry"]
    points = geometry.get("points") or geometry["vertices"]
    cx, cy = slot["center"]
    half_length, half_width = slot["after"] / 2, slot["width"] / 2
    dx, dy = (half_length, half_width) if slot["axis"] == 0 else (half_width, half_length)
    left, right, bottom, top = cx - dx, cx + dx, cy - dy, cy + dy
    stops = sorted({left, right, *(x for x, _ in points if left < x < right)})
    edges = list(zip(points, points[1:] + points[:1]))
    for lo, hi in zip(stops, stops[1:]):
        x = (lo + hi) / 2
        y_edges = sorted(a[1] for a, b in edges if a[1] == b[1] and min(a[0], b[0]) < x < max(a[0], b[0]))
        if not any(a < bottom and top < b for a, b in zip(y_edges[::2], y_edges[1::2])):
            return False
    return True


def plan_slot_revision(base_task, base, slot_ids, delta_mm):
    verify_revision_base(base)
    original = base_task["plan"]
    candidates = revision_slots(original)
    requested = set(slot_ids)
    slots = [slot for slot in candidates if slot["id"] in requested or slot["group"] in requested]
    if not slots or requested - {ref for slot in slots for ref in (slot["id"], slot["group"])}:
        raise ValueError("请使用当前计划中的圆头槽或槽组 ID。")
    selected = {slot["id"] for slot in slots}
    groups = {slot["group"] for slot in slots if slot["group"]}
    if any(slot["group"] in groups and slot["id"] not in selected for slot in candidates):
        raise ValueError("本图的同组槽共用尺寸和说明。请指定整组，单槽变更需要先拆开关联标注。")
    plan = deepcopy(original["planV2"])
    unit = plan["unit"]
    if unit not in FACTORS or not math.isfinite(delta_mm) or delta_mm == 0:
        raise ValueError("请填写非零毫米改变量，延长为正，缩短为负。")
    delta = delta_mm / FACTORS[unit]
    operations = [*plan["operations"], *plan["annotations"]]
    projections = [op for op in operations if op["kind"] == "plate_edge_view"]
    by_feature = {feature["id"]: feature for feature in plan["features"]}
    for operation in operations:
        refs = {*operation.get("depends_on", []), *_reference_list(operation["inputs"].get("feature_refs"))}
        if refs.intersection(selected | groups) and ("points" in operation["parameters"] or "segments" in operation["parameters"]):
            raise ValueError(f"操作 {operation['id']} 使用了固定坐标，需先转换为关联标注或中心线。")
    for slot in slots:
        related_views = [op for op in projections if {slot["id"], slot["group"]}.intersection(_reference_list(op["inputs"].get("feature_refs")))]
        if not related_views:
            raise ValueError(f"槽 {slot['id']} 的俯视投影没有关联源特征，需先核对图纸计划。")
        axis = slot["axis"]
        direction = "xy"[axis]
        peers = {other["id"] for other in slots if other["id"] == slot["id"] or (slot["group"] and other["group"] == slot["group"])}
        if not any(op["kind"] == "anchored_dimension" and op["parameters"].get("axis", direction) == direction
                   and any(set(op["inputs"]["anchors"]) == {f"{peer}:min_{direction}", f"{peer}:max_{direction}"} for peer in peers)
                   for op in operations):
            raise ValueError(f"槽 {slot['id']} 缺少引用槽边界的长度尺寸，需先核对图纸计划。")
        slot.update(before=slot["length"], after=slot["length"] + delta)
        if not math.isfinite(slot["after"]) or slot["after"] <= slot["width"]:
            raise ValueError(f"槽 {slot['id']} 的新长度须大于槽宽。")
        if not all(_slot_fits_outline(slot, by_feature[op["inputs"]["outline"]]) for op in related_views):
            raise ValueError(f"槽 {slot['id']} 修改后超出板件轮廓。")

    for slot in slots:
        geometry = by_feature[slot["id"]]["geometry"]
        axis = slot["axis"]
        center = slot["center"][axis]
        for point in (geometry.get("points") or geometry["vertices"]):
            point[axis] += math.copysign(1, point[axis] - center) * delta / 2
    if any(other["id"] not in selected and any(other["length"] == slot["before"] and other["width"] == slot["width"] for slot in slots)
           for other in candidates):
        raise ValueError("另有相同尺寸的槽，需先确认哪些图面说明随本次修改更新。")
    for op in operations:
        if op["kind"] in {"technical_note", "text"} and (note := op["parameters"].get("content")):
            op["parameters"]["content"] = _revise_note(note, slots)

    template = original.get("template")
    geometry = deepcopy(original["geometry"])
    if sheet := geometry.get("sheet"):
        sheet["notes"] = [_revise_note(note, slots) for note in sheet.get("notes", [])]
    title = drawing_title_for_delivery(original.get("outputTitle")) or "二维图纸"
    if not title.endswith("- 槽长修订"):
        title += " - 槽长修订"
    plan["output_title"] = title
    plan["stages"] = []
    v2, compiled = normalize_plan(None, CadPlanV2.model_validate(plan),
                                  layout_annotations=not template or geometry.get("sheet") is not None,
                                  sheet_area=(template or {}).get("profile", {}).get("model_area"))
    v2 = v2.model_copy(update={"stages": compiled["stages"]})
    geometry.update(plan=v2.model_dump(mode="json"), stages=compiled["stages"], output_title=title)
    views = {view.id: view for view in v2.views}
    rules = list(compiled["requirements"])
    for slot in slots:
        view = views.get(slot["view"])
        origin = (view.origin_point or [0, 0]) if view and view.coordinate_space == "view" else [0, 0]
        scale = view.scale if view else 1
        expected = {"axis": slot["axis"], "length": slot["after"] * scale, "width": slot["width"] * scale,
                    "center": [a + scale * p for a, p in zip(origin, slot["center"])], "unit": unit}
        rules.append({"id": f"revised:{slot['id']}", "kind": "obround_revision", "view": slot["view"],
                      "target": slot["id"], "expected": expected, "severity": "error"})
    payload = {key: value for key, value in original.items() if key not in {"dependsOn", "projectComponents"}}
    payload.update(calls=compiled["calls"], callOutputs=compiled["call_outputs"], callViews=compiled["call_views"],
                   runtimeOperations=compiled["runtime_operations"], requirements=rules, viewOutputs=compiled["view_outputs"],
                   planV2=v2.model_dump(mode="json"), geometry=geometry, outputTitle=title,
                   revisionBase=base, slotChanges=slots)
    return payload
