"""Derive a confirmed drawing version from its original feature relationships."""

from copy import deepcopy
import math
import os
from pathlib import Path
import re

from starlette.exceptions import HTTPException

from agent_cad import cad_source_path
from agent_outputs import drawing_title_for_delivery
from cad_coverage import DrawingCriterion, check_drawing_coverage, coverage_errors
from cad_geometry_checks import compiled_geometry, obround_profile
from cad_parameter_guard import check_parameter_revision
from cad_plan import CadPlanV2, normalize_plan
from cad_plan_contract import HOSTED_OPENING_KINDS, _CIRCLE_FEATURE_KINDS, _reference_list, pattern_members
from cad_relations import TOLERANCE, _pitch_values, circle_overlaps_opening, evaluate_relation
from cad_revision_impact import revision_impact
from cad_interval import Interval, IntervalConflict, PositionQuestion, solve_interval
from cad_source_checks import compile_source_rules
from engineering_parameters import FACTORS, source_unit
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


def _revise_member_sizes(model, changes, *, diameter=False, protected=()):
    """Carry an explicit size edit through matching, unbound checks in the original unit."""
    groups = pattern_members(model["features"])
    updates = []
    for rule in model.get("requirements", []):
        target = rule.get("target")
        expected = rule["expected"]
        if rule["kind"] == "feature_dimension":
            axis = expected.get("axis")
        elif diameter and rule["kind"] in {"feature_diameter", "feature_geometry"}:
            axis = None
        else:
            continue
        keys = groups.get(target, [target])
        touched = [key for key in keys if key in changes and (diameter or changes[key][0] == axis)]
        fields = [key for key in ("value", "diameter") if key in expected]
        if not touched or not fields:
            continue
        if rule.get("request_quote") or rule.get("source_sha256") or rule.get("id") in protected:
            raise ValueError(f"验收规则 {rule['id']} 有独立约束，请先确认其来源及目标值。")
        if len(touched) != len(keys):
            raise ValueError(f"验收规则 {rule['id']} 约束整组 {target}。请修改整组，或先拆分成员验收。")
        factor = FACTORS[source_unit(expected.get("unit", model["unit"]))] / FACTORS[model["unit"]]
        for field in fields:
            before = expected[field] * factor
            if not all(math.isclose(changes[key][1], before, rel_tol=0, abs_tol=TOLERANCE) for key in keys):
                raise ValueError(f"验收规则 {rule['id']} 与原尺寸不同，请明确修订验收值。")
            after = {changes[key][2] for key in keys}
            if max(after) - min(after) > TOLERANCE:
                raise ValueError(f"验收规则 {rule['id']} 对应多个新尺寸，请先拆分成员验收。")
            value = changes[keys[0]][2] / factor
            updates.append(dict(id=rule.get("id") or rule["kind"], target=target, field=field, before=expected[field],
                                after=value, unit=expected.get("unit", model["unit"])))
            expected[field] = value
    return updates


def _legacy_coverage(plan):
    return plan.get("coverage") and not plan.get("drawingCriteria")


def _rebind_coverage(payload, v2, compiled, original):
    if targets := check_parameter_revision(original, payload["planV2"]):
        payload["parameterTargets"] = targets
    sources = [{**rule, "expected": rule.get("source_expected", rule["expected"])}
               for rule in original.get("requirements", []) if (rule.get("id") or "").startswith("source_acceptance:")]
    payload["requirements"].extend(compile_source_rules(sources, v2, compiled))
    if not payload.get("drawingCriteria"):
        return
    criteria = [DrawingCriterion(**item) for item in payload["drawingCriteria"]]
    rows, rules = check_drawing_coverage(criteria, v2, compiled)
    if issues := coverage_errors(rows):
        raise ValueError("修订不符合原始验收要求：" + "；".join(issues))
    payload["coverage"] = rows
    payload["requirements"].extend(rules)


def revision_slots(plan):
    if not plan.get("planV2") or _legacy_coverage(plan):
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
    if not plan.get("planV2") or _legacy_coverage(plan):
        return []
    walls = {f["id"]: f["geometry"]["points"] for f in plan["planV2"]["features"]
             if f["kind"].casefold() == "wall"}
    return [{"id": feature["id"], "name": feature.get("properties", {}).get("name") or feature["id"],
             "wall_endpoints": walls.get(feature["geometry"]["wall"]),
             "kind": feature["kind"], "width": feature["geometry"]["width"], "wall": feature["geometry"]["wall"],
             "offset": feature["geometry"]["offset"], "hinge": feature["geometry"].get("hinge"),
             **({"leaf_count": feature["geometry"].get("leaf_count", feature.get("properties", {}).get("leaf_count", 1))}
                if feature["kind"].casefold() == "door_opening" else {})}
            for feature in plan["planV2"]["features"] if feature["kind"].casefold() in HOSTED_OPENING_KINDS]


def _hole_ids(holes, references):
    return {key for key, hole in holes.items() if key in references or hole["group"] in references}


def revision_holes(plan):
    if not plan.get("planV2") or _legacy_coverage(plan):
        return {}
    model = plan["planV2"]
    operations = model.get("operations", [])
    projections = {op["id"]: set(_reference_list(op["inputs"].get("feature_refs")))
                   for op in operations if op["kind"] == "plate_edge_view"}
    references = set().union(*projections.values())
    holes = {}
    for feature in model["features"]:
        group = feature.get("properties", {}).get("pattern")
        if feature["kind"].casefold() not in _CIRCLE_FEATURE_KINDS or not {feature["id"], group} & references:
            continue
        geometry = feature["geometry"]
        if "radius_from" in geometry:
            continue
        holes[feature["id"]] = {"view": feature["view"], "group": group,
                                "center": geometry.get("center") or geometry["points"][0],
                                "diameter": 2 * geometry["radius"]}
    if not holes:
        return {}
    views = {view["id"]: view for view in model["views"]}
    sections = {}
    for op in operations:
        if op["kind"] != "plate_section_view" or op["inputs"]["source"] not in projections:
            continue
        view = views[op["inputs"]["view"]]
        section = view["section"]
        axis = 1 if section["viewing_direction"] in ("up", "down") else 0
        a, b = section["cutting_line"]
        first, last = sorted((a[1 - axis], b[1 - axis]))
        projected = _hole_ids(holes, projections[op["inputs"]["source"]])
        cut = [key for key in holes if key in projected
               and abs(holes[key]["center"][axis] - a[axis]) <= TOLERANCE
               and first <= holes[key]["center"][1 - axis] <= last]
        if cut:
            sections[view["id"]] = {"name": view.get("name") or section["label"], "label": section["label"],
                                    "axis": "xy"[axis], "station": a[axis], "holes": cut}
    notes = [{"id": op["id"], "text": op["parameters"]["content"]}
             for op in [*operations, *model.get("annotations", [])] if op["kind"] == "technical_note"]
    return {"holes": holes, "sections": sections, "notes": notes}


def _recompile_revision(original, base, plan, title, *, previous=None, **changes):
    plan.update(output_title=title, stages=[])
    geometry = deepcopy(original["geometry"])
    template = original.get("template") or {}
    profile = template.get("profile", {})
    if template and not profile.get("model_area") and not profile.get("inferred"):
        from cad_sheet import infer_template_profile
        profile = {**profile, **infer_template_profile(template)}
        template = {**template, "profile": profile}
    v2, compiled = normalize_plan(None, CadPlanV2.model_validate(plan),
                                  layout_annotations=not template or geometry.get("sheet") is not None or bool(profile.get("model_area")),
                                  sheet_layout=geometry.get("sheet") is not None,
                                  template_profile=profile if template else None,
                                  sheet_area=profile.get("model_area"))
    v2 = v2.model_copy(update={"stages": compiled["stages"]})
    geometry.update(plan=v2.model_dump(mode="json"), stages=compiled["stages"], output_title=title)
    payload = {key: value for key, value in original.items()
               if key not in {"dependsOn", "projectComponents", "openingChanges", "slotChanges", "holeChanges", "featureRevision", "excelRevision"}}
    if template:
        payload["template"] = template
    payload.update(calls=compiled["calls"], callOutputs=compiled["call_outputs"], callViews=compiled["call_views"],
                   runtimeOperations=compiled["runtime_operations"], requirements=compiled["requirements"],
                   viewOutputs=compiled["view_outputs"], viewFrames=compiled["view_frames"], planV2=v2.model_dump(mode="json"), geometry=geometry,
                   outputTitle=title, revisionBase=base, **changes)
    if slots := changes.get("slotChanges"):
        _append_slot_checks(payload, v2, slots)
    _rebind_coverage(payload, v2, compiled, original)
    payload["revisionImpact"] = revision_impact(previous or original, plan, v2, payload)
    return payload


def plan_version_revision(base_task, base, request):
    """Recompile a targeted revision while retaining the source drawing's acceptance."""
    verify_revision_base(base)
    original = base_task["plan"]
    plan = deepcopy(original["planV2"])
    features = {item["id"]: item for item in plan["features"]}
    annotations = {item["id"]: item for item in [*plan["operations"], *plan["annotations"]]}
    edits = request.model_dump(exclude_none=True)

    def update(index, changes, field):
        for key, patch in changes.items():
            if key not in index:
                raise ValueError(f"找不到原计划中的 {key}。")
            index[key][field].update(patch)

    update(features, edits["geometry_updates"], "geometry")
    update(annotations, edits["parameter_updates"], "parameters")
    update(annotations, edits["input_updates"], "inputs")
    for key in edits["remove_annotations"]:
        if key not in annotations or annotations[key]["kind"] not in {
                "text", "technical_note", "dimension", "anchored_dimension", "view_label"}:
            raise ValueError(f"{key} 不是可移除的已有标注。")
    for collection in ("annotations", "operations"):
        plan[collection] = [op for op in plan[collection] if op["id"] not in edits["remove_annotations"]]
    plan["features"].extend(edits["add_features"])
    plan["annotations"].extend(edits["add_annotations"])
    requirements = {rule["id"]: rule for rule in plan["requirements"] if rule.get("id")}
    for key, expected in edits["requirement_updates"].items():
        if key not in requirements:
            raise ValueError(f"找不到原有验收规则 {key}。请用 requirement_updates 引用原规则 ID。")
        requirements[key]["expected"] = expected
    if any(rule.get("id") in requirements for rule in edits["add_requirements"]):
        raise ValueError("已有验收规则请通过 requirement_updates 修改，避免同一规则出现两次。")
    plan["requirements"].extend(edits["add_requirements"])
    if edits["point_links"]:
        links = {link["id"]: link for link in plan.get("point_links", [])}
        links.update({link["id"]: link for link in edits["point_links"]})
        plan["point_links"] = list(links.values())
    if plan == original["planV2"]:
        raise ValueError("请指定实际需要联动修改的计划对象。")

    if _legacy_coverage(original):
        raise ValueError("来源任务含请求覆盖检查。请通过具备覆盖复核的工具提交修订。")
    return _recompile_revision(original, base, plan, request.output_title,
                               featureRevision={"summary": request.summary})


def plan_opening_revision(base_task, base, opening_id, width_mm, preserve,
                          start_margin_mm=None, end_margin_mm=None):
    verify_revision_base(base)
    original = base_task["plan"]
    opening = next((item for item in revision_openings(original) if item["id"] == opening_id), None)
    if opening is None:
        raise ValueError("请指定当前计划中关联到墙段的门窗开口。")
    plan = deepcopy(original["planV2"])
    opened = next(item for item in plan["features"] if item["id"] == opening_id)
    shape = opened["geometry"]
    factor = FACTORS[plan["unit"]]
    before = shape["width"]
    prior = Interval(shape["offset"], shape["offset"] + before)
    wall = next(item for item in plan["features"] if item["id"] == shape["wall"])
    length = math.dist(*wall["geometry"]["points"])
    explicit = start_margin_mm is not None or end_margin_mm is not None
    if not explicit and width_mm is None and preserve != "wall_center":
        raise PositionQuestion("请指定新洞宽、距墙起点或终点的边距，或说明是否沿墙居中。")
    fixed = preserve
    if preserve == "default":
        fixed = "margins" if explicit else (opening["hinge"] or "center")
    if fixed not in {"start", "center", "end", "margins", "wall_center"}:
        raise ValueError("请指定保持开口起侧、中心、终侧或沿墙居中。")
    constraints = {}
    if start_margin_mm is not None:
        constraints["start"] = start_margin_mm / factor
    if end_margin_mm is not None:
        constraints["end"] = length - end_margin_mm / factor
    if fixed != "margins":
        key = "center" if fixed == "wall_center" else fixed
        value = length / 2 if fixed == "wall_center" else getattr(prior, key)
        if key in constraints and abs(constraints[key] - value) > TOLERANCE:
            margin = value if key == "start" else length - value
            side = "起" if key == "start" else "终"
            raise PositionQuestion(f"固定洞口{side}侧时，距墙{side}点应为 {margin*factor:.12g} mm，"
                                   "与指定边距冲突。请确认保留哪一项。")
        constraints[key] = value
    if width_mm is not None:
        constraints["length"] = width_mm / factor
    elif len(constraints) < 2:
        constraints["length"] = before
    try:
        solved = solve_interval(**constraints)
    except IntervalConflict as exc:
        labels = {"起点": "洞口起侧", "终点": "洞口终侧", "中心": "洞口中心", "跨度": "洞宽"}
        terms = "、".join(f"{labels[k]} {v*factor:.12g}" for k, v in exc.basis.items())
        raise PositionQuestion(f"定位冲突。沿墙从起点量取，按{terms} 推得{labels[exc.field]} "
                               f"{exc.derived*factor:.12g} mm，指定值 {exc.requested*factor:.12g} mm。"
                               "请确认要调整哪项条件。") from exc
    width = solved.length
    if abs(width - before) <= TOLERANCE and abs(solved.start - prior.start) <= TOLERANCE:
        raise ValueError("洞口位置和宽度均未变化。")
    shape.update(offset=solved.start, width=width)
    title = drawing_title_for_delivery(original.get("outputTitle")) or "二维图纸"
    if not title.endswith(" - 开口修订"):
        title += " - 开口修订"
    return _recompile_revision(original, base, plan, title,
                               openingChanges=[{**opening, "before": before, "after": width, "fixed": fixed,
                                                "marginsBefore": [prior.start, length - prior.end],
                                                "marginsAfter": [solved.start, length - solved.end]}])


def plan_hole_revision(base_task, base, hole_ids, section_view_id, offset_mm, diameter_mm, note_updates):
    verify_revision_base(base)
    original = base_task["plan"]
    options = revision_holes(original)
    if not options or bool(hole_ids) == bool(section_view_id):
        raise ValueError("请选择一组已关联的圆孔 ID，或指定一张剖视图来选取剖切线穿过圆心的孔。")
    holes, sections = options["holes"], options["sections"]
    section = sections.get(section_view_id)
    selected = set(section["holes"]) if section else _hole_ids(holes, set(hole_ids))
    if not selected or set(hole_ids) - {ref for key in selected for ref in (key, holes[key]["group"])}:
        raise ValueError("当前参数计划找不到所指定的孔或剖视图。")
    model = deepcopy(original["planV2"])
    unit = model["unit"]
    factor = FACTORS[unit]
    offset = [value / factor for value in offset_mm]
    features = {item["id"]: item for item in model["features"]}
    operations = [*model["operations"], *model["annotations"]]
    known = {item["id"] for item in [*operations, *model["features"], *model["views"]]}

    def unique_id(prefix):
        prefix = prefix[:90]
        key = prefix
        index = 1
        while key in known:
            key = f"{prefix}_{index}"
            index += 1
        known.add(key)
        return key

    changes = []
    for key, before in holes.items():
        if key not in selected:
            continue
        center = [coordinate + delta for coordinate, delta in zip(before["center"], offset)]
        radius = (diameter_mm / factor if diameter_mm is not None else before["diameter"]) / 2
        if not all(math.isfinite(value) for value in [*center, radius]) or radius <= 0:
            raise ValueError("修改后的孔位或孔径无效。")
        geometry = features[key]["geometry"]
        if "center" in geometry:
            geometry["center"] = center
        else:
            geometry["points"][0] = center
        geometry["radius"] = radius
        changes.append({"id": key, "before": before, "center": center, "radius": radius})
    if all(math.dist(change["before"]["center"], change["center"]) <= TOLERANCE
           and abs(change["before"]["diameter"] - 2 * change["radius"]) <= TOLERANCE for change in changes):
        raise ValueError("所选孔的孔位和孔径没有变化。")

    if diameter_mm is not None:
        check_parameter_revision(original, model)
        _revise_member_sizes(model, {key: (None, holes[key]["diameter"], diameter_mm / factor)
                                     for key in selected if holes[key]["diameter"] != diameter_mm / factor},
                             diameter=True)
    moved_sections = []
    for view in model["views"]:
        cut = sections.get(view["id"])
        if not cut or not selected.intersection(cut["holes"]):
            continue
        axis = "xy".index(cut["axis"])
        if abs(offset[axis]) <= TOLERANCE:
            continue
        if not set(cut["holes"]) <= selected:
            raise ValueError(f"{cut['name']} 同时经过未选择的孔。请确认整排移动，或另行确定剖切位置。")
        start, end = view["section"]["cutting_line"]
        low, high = sorted((start[1 - axis], end[1 - axis]))
        if any(not low <= holes[key]["center"][1 - axis] + offset[1 - axis] <= high for key in cut["holes"]):
            raise ValueError(f"{cut['name']} 的剖切范围需随孔位重新确定。")
        for point in (start, end):
            point[axis] += offset[axis]
        moved_sections.append({**cut, "after": start[axis]})

    related_groups = {holes[key]["group"] for key in selected if holes[key]["group"]}
    diameter_marked = set()
    reference_views = {holes[key]["view"] for key in selected}
    for operation in operations:
        refs = set(_reference_list(operation["inputs"].get("feature_refs")))
        parameters = operation["parameters"]
        if operation["kind"] == "hole_diameter_dimension":
            diameter_marked.update(refs)
        if (refs | set(operation.get("depends_on", []))) & (selected | related_groups) and {"points", "segments"} & parameters.keys():
            raise ValueError(f"操作 {operation['id']} 使用与孔相关的固定坐标，需先转换为关联表达。")
        if (operation["kind"] in {"dimension", "rotated_dimension", "aligned_dimension", "diametric_dimension", "radial_dimension"}
                and operation["inputs"].get("view") in reference_views and "points" in parameters):
            if any(abs(math.dist(point, change["before"]["center"]) - change["before"]["diameter"] / 2) <= TOLERANCE
                   or math.dist(point, change["before"]["center"]) <= TOLERANCE
                   for point in parameters["points"][:2] for change in changes):
                raise ValueError(f"尺寸 {operation['id']} 的固定测量点与所选孔有关，请先建立特征引用。")
    if diameter_mm is not None:
        for view in sorted(reference_views):
            candidates = [key for key in selected if holes[key]["view"] == view]
            if not diameter_marked.intersection(candidates):
                key = max(candidates, key=lambda item: (*holes[item]["center"], item))
                model["annotations"].append({
                    "id": unique_id(f"{key}.revision_diameter"), "kind": "hole_diameter_dimension",
                    "inputs": {"view": view, "feature_refs": [key]}, "parameters": {},
                })

    projected = {op["id"]: op for op in model["operations"] if op["kind"] == "plate_edge_view"
                 and _hole_ids(holes, set(_reference_list(op["inputs"].get("feature_refs")))) & selected}
    updated = {key: {"center": item["geometry"].get("center") or item["geometry"]["points"][0],
                     "radius": item["geometry"]["radius"]} for key, item in features.items() if key in holes}
    for pattern in model.get("hole_patterns", []):
        members = _hole_ids(holes, set(pattern["holes"]))
        if selected & members:
            for axis, field in enumerate(("pitch_x", "pitch_y")):
                if pattern.get(field) is None or abs(offset[axis]) <= TOLERANCE:
                    continue
                pitches = _pitch_values((updated[key] for key in members), axis)
                pattern[field] = pitches[0] if pitches and max(pitches) - min(pitches) <= TOLERANCE else None

    notes = {op["id"]: op["parameters"] for op in operations if op["kind"] == "technical_note"}
    if set(note_updates) - notes.keys():
        raise ValueError("技术说明修改须引用当前计划中的说明 ID。")
    for key, content in note_updates.items():
        if not content.strip():
            raise ValueError("技术说明内容不能为空。")
        notes[key]["content"] = content
    subject = section["name"] if section else "关联孔组"
    members = f"{len(selected)} 个安装孔"
    if diameter_mm is not None:
        members += f"，新孔径 Ø{diameter_mm:g} mm"
    detail = f"{subject}孔位修订：{members}；位移 X={offset_mm[0]:+g}、Y={offset_mm[1]:+g} mm。"
    note_id = unique_id("linked_hole_revision_note")
    if prior := (original.get("holeChanges") or {}).get("noteId"):
        model["annotations"] = [annotation for annotation in model["annotations"] if annotation["id"] != prior]
    model["annotations"].append({"id": note_id, "kind": "technical_note", "inputs": {},
                                 "parameters": {"content": detail, "height": 3.5, "insertion_point": [0, 0]}})
    title = drawing_title_for_delivery(original.get("outputTitle")) or "二维图纸"
    if not title.endswith(" - 孔位修订"):
        title += " - 孔位修订"
    payload = _recompile_revision(original, base, model, title, holeChanges={
        "ids": sorted(selected), "count": len(selected), "deltaMm": offset_mm, "diameterMm": diameter_mm,
        "originalDiametersMm": sorted({holes[key]["diameter"] * factor for key in selected}),
        "sections": moved_sections, "unit": unit, "noteId": note_id,
    })
    affected_views = reference_views | set(payload["revisionImpact"]["views"])
    facts = compiled_geometry(payload["calls"], payload["callOutputs"])
    rules = payload["requirements"]
    for op in projected.values():
        refs = set(_reference_list(op["inputs"].get("feature_refs")))
        openings = {key for key, item in features.items()
                    if key in facts and (key in refs or item.get("properties", {}).get("pattern") in refs)}
        members = sorted(openings & selected)
        rule = {"id": f"revised:{op['id']}:outline", "kind": "hole_pattern_relation", "severity": "error",
                "expected": {"outline": op["inputs"]["outline"], "holes": members}}
        passed, reason = evaluate_relation(rule, facts)
        if not passed:
            raise ValueError(reason)
        for key in members:
            if other := next((candidate for candidate in sorted(openings - {key})
                              if circle_overlaps_opening(facts[key], facts[candidate])), None):
                raise ValueError(f"修改后圆孔 {key} 与开口 {other} 相交。")
        rules.append(rule)
    geometry = [{"id": key, "geometry": {**facts[key], **({"layer": facts[key]["layer"] or "0"}
                 if "layer" in facts[key] else {})}}
                for key, view in zip(payload["callOutputs"], payload["callViews"])
                if view in affected_views and key in facts and "measurement" not in facts[key]]
    rules.append({"id": "revised:linked_views", "kind": "generated_geometry", "severity": "error",
                  "expected": {"entities": geometry}})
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

    _revise_member_sizes(plan, {slot["id"]: ("xy"[slot["axis"]], slot["before"], slot["after"]) for slot in slots})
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

    title = drawing_title_for_delivery(original.get("outputTitle")) or "二维图纸"
    if not title.endswith(" - 槽长修订"):
        title += " - 槽长修订"
    payload = _recompile_revision(original, base, plan, title, slotChanges=slots)
    if sheet := payload["geometry"].get("sheet"):
        sheet["notes"] = [_revise_note(note, slots) for note in sheet.get("notes", [])]
    return payload


def _append_slot_checks(payload, v2, slots):
    views = {view.id: view for view in v2.views}
    for slot in slots:
        view = views.get(slot["view"])
        origin = (view.origin_point or [0, 0]) if view and view.coordinate_space == "view" else [0, 0]
        scale = view.scale if view else 1
        expected = {"axis": slot["axis"], "length": slot["after"] * scale, "width": slot["width"] * scale,
                    "center": [a + scale * p for a, p in zip(origin, slot["center"])], "unit": v2.unit}
        payload["requirements"].append({"id": f"revised:{slot['id']}", "kind": "obround_revision",
                                        "view": slot["view"], "target": slot["id"],
                                        "expected": expected, "severity": "error"})
