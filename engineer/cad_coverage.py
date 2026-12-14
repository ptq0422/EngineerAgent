"""Audit explicit drawing requirements independently of the model's plan."""

import asyncio
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess

from cad_geometry_checks import (
    bind_circle_set, bind_geometry, bind_span, check_geometry, compiled_geometry, rectangular_vertices,
)

_ACCEPTANCE_LINE = re.compile(r"^\s*(?:[-*]\s+|#{1,6}\s+)?(?:\*\*)?验收(?:要求|条件)?(?:\*\*)?\s*[:：](?:\*\*)?\s*(.*?)\s*$")
_REQUEST_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:请\s*)?(?:绘制|画|生成|必须包含|需要)\s*(.+?)\s*[。.]?$")
_SEPARATORS = re.compile(r"\[[^\]]*\]|(?P<separator>[、，,；;。]|以及|和|及)")
_VIEW = re.compile(r"(?:(?P<label>[a-z0-9]+[-–—][a-z0-9]+)\s*)?(?P<kind>正视图|主视图|俯视图|(?:局部)?剖视图?)", re.I)
_VIEW_KINDS = {"正视图": "front", "主视图": "front", "俯视图": "top", "局部剖视图": "section", "剖视图": "section",
               "局部剖视": "section", "剖视": "section"}
_COUNT = re.compile(r"(?:(?P<mode>至少|不少于|恰好|共|总计)\s*)?(?P<count>[0-9]{1,4})\s*(?:个|条|项|处|道)\s*(?P<noun>\S.*?)", re.I)
_NUMBER = r"[+-]?[0-9]{1,9}(?:\.[0-9]{1,9})?"
_POINT = rf"\[\s*({_NUMBER})\s*[,，]\s*({_NUMBER})\s*\]"
_GEOMETRY_PATTERNS = {
    "hole_geometry": (rf"圆孔\s*{_POINT}\s*[Ø⌀Φφ]\s*({_NUMBER})", True),
    "slot_geometry": (rf"矩形槽\s*{_POINT}\s*({_NUMBER})\s*[×xX]\s*({_NUMBER})", True),
    "rounded_profile": (rf"圆角矩形\s*{_POINT}\s*({_NUMBER})\s*[×xX]\s*({_NUMBER})\s*R\s*({_NUMBER})", True),
    "plate_thickness": (rf"板厚\s*({_NUMBER})", True),
    "dimension_span": (rf"尺寸\s*{_POINT}\s*(?:至|到|–|—|-)\s*{_POINT}\s*({_NUMBER})", True),
    "dimension_value": (rf"尺寸(?:测量)?值\s*({_NUMBER})", True),
    "slot_projection": (rf"矩形槽\s*{_POINT}\s*隐藏边对齐", False),
}
_NOUNS = {
    "圆孔": "hole", "圆": "circle", "矩形槽": "rectangular_slot", "闭合矩形槽": "rectangular_slot",
    "中心线": "centerline", "隐藏线": "hidden_line", "尺寸": "dimension", "尺寸标注": "dimension",
    "填充": "hatch", "剖面填充": "hatch", "HATCH": "hatch",
}
_UNSUPPORTED = {"圆头长槽", "圆头槽", "圆端槽", "腰形槽", "圆角", "倒角", "沉孔"}
_TYPES = {
    "draw_circle": "Circle", "draw_polyline": "Polyline", "draw_line": "Line",
    "component_insert": "BlockReference", "dimension_create": "Dimension",
}


@dataclass(frozen=True)
class DrawingCriterion:
    source: str
    kind: str
    count: int = 1
    minimum: bool = False
    view: str | None = None
    section: str | None = None
    pattern: str | None = None
    values: tuple[float, ...] = ()
    millimeters: bool = False
    dimensioned: bool = False
    tolerance: float | None = None
    tolerance_mm: bool = False


def _section_label(label):
    return re.sub(r"\s+", "", label).upper().replace("–", "-").replace("—", "-")


def _parse_criterion(source):
    text = re.sub(r"^(?:须有|必须有|包含)\s*", "", source)
    view = _VIEW.match(text)
    view_kind = _VIEW_KINDS[view["kind"]] if view else None
    section = _section_label(view["label"]) if view and view["label"] else None
    if section and view_kind != "section":
        return DrawingCriterion(source, "unrecognized")
    if view:
        text = re.sub(r"^(?:中|有|包含)?\s*[:：]?\s*", "", text[view.end():].strip())
        if not text:
            return DrawingCriterion(source, "view", minimum=True, view=view_kind, section=section)
    if text in _UNSUPPORTED:
        return DrawingCriterion(source, "unsupported")
    if view_kind:
        for kind, (expression, has_size) in _GEOMETRY_PATTERNS.items():
            match = re.fullmatch(expression + (r"\s*(mm)?" if has_size else ""), text, re.I)
            if not match or (kind in {"plate_thickness", "slot_projection"} and view_kind != "top"):
                continue
            coordinates = match.groups()[:-1] if has_size else match.groups()
            values = tuple(map(float, coordinates))
            size_index = 2 if kind in {"hole_geometry", "slot_geometry", "slot_projection", "rounded_profile"} else 0
            if kind == "dimension_span":
                size_index = 4
            if all(value > 0 for value in values[size_index:]):
                return DrawingCriterion(source, kind, view=view_kind, section=section, values=values,
                                        millimeters=has_size and bool(match.groups()[-1]))
    count = _COUNT.fullmatch(text)
    if count:
        noun = count["noun"].upper()
        pattern = "ANSI31" if noun in {"ANSI31 填充", "ANSI31填充", "ANSI31 HATCH"} else None
        kind = "hatch" if pattern else _NOUNS.get(noun)
        if kind:
            return DrawingCriterion(source, kind, int(count["count"]), count["mode"] in {"至少", "不少于"},
                                    view_kind, section, pattern)
        if noun in _UNSUPPORTED:
            return DrawingCriterion(source, "unsupported")
    return DrawingCriterion(source, "unrecognized")


_BULLET = re.compile(r"^\s*(?:[-*+]\s+|\d+[.、)]\s*|[（(]\d+[）)]\s*)(.+)$")
_RING_GROUP = re.compile(
    rf"(?:以|圆心(?:为|在)?\s*)?\s*[(（\[]\s*({_NUMBER})\s*[,，]\s*({_NUMBER})\s*[)）\]]"
    r"\s*(?:为(?:共同)?圆心)?\s*[,，]?\s*(?:绘制|画)?\s*(?:直径(?:分别)?(?:为)?\s*|(?=[Ø⌀Φφ]))"
    rf"(?P<sizes>[Ø⌀Φφ]?\s*{_NUMBER}(?:\s*(?:、|,|，|和|及)\s*[Ø⌀Φφ]?\s*{_NUMBER})+)"
    r"\s*(mm)?\s*(?:的\s*)?(?:(\d+|[二两三四五六七八九十])\s*个)?\s*同心圆", re.I)
_RING_COUNT = dict(zip("二两三四五六七八九十", (2, 2, 3, 4, 5, 6, 7, 8, 9, 10)))


def _circle_requests(message):
    """Only bind explicit center + diameter lists, without guessing a view from geometry."""
    clauses = [s for s in re.split(r"[。；;\n]", message)
               if not re.search(r"示例|例如|举例|假设|不要|无需|不必|不画|取消|删除|改为|改成", s)]
    matches = [m for s in clauses for m in _RING_GROUP.finditer(s)]
    if not matches:
        return
    message = "。".join(clauses)
    total = sum(len(re.findall(_NUMBER, m["sizes"])) for m in matches)
    per_circle = re.search(r"(?:每个圆|逐圆)[^。；;\n]{0,20}?(?:直径尺寸|直径标注|标注直径)", message)
    counted = re.search(r"标注\s*(\d+|[二两三四五六七八九十])\s*个直径", message)
    limit = re.search(rf"最大(?:两两)?圆心距\s*(?:不超过|≤|<=)\s*({_NUMBER})\s*(mm)?", message, re.I)
    native = per_circle or (counted if counted and int(_RING_COUNT.get(counted[1], counted[1])) == total else None)
    for match in matches:
        x, y, sizes, mm, count = match.groups()
        diameters = tuple(sorted(map(float, re.findall(_NUMBER, sizes))))
        source = match[0].strip()
        if (min(diameters) <= 0 or len(set(diameters)) != len(diameters)
                or count and int(_RING_COUNT.get(count, count)) != len(diameters)):
            yield DrawingCriterion(source, "invalid_circle_set")
            continue
        if native:
            source += "；" + native[0]
        tolerance = None
        if limit and len(matches) == 1 and float(limit[1]) >= 0:
            source += "；" + limit[0]
            tolerance = float(limit[1])
        yield DrawingCriterion(source, "circle_set", values=(float(x), float(y), *diameters),
                               millimeters=bool(mm), dimensioned=bool(native), tolerance=tolerance,
                               tolerance_mm=bool(tolerance is not None and limit[2]))
    if len(matches) == 2:
        span = re.search(rf"标注[^。；;]{{0,30}}?两组中心距\s*(?:为)?\s*({_NUMBER})\s*(mm)?(?![\d.a-z])", message, re.I)
        if span and float(span[1]) > 0:
            points = tuple(float(m[i]) for m in matches for i in (1, 2))
            yield DrawingCriterion(span[0], "dimension_span", values=(*points, float(span[1])),
                                   millimeters=bool(span[2]))


def drawing_criteria(message):
    def clauses(text):
        parts = []
        start = 0
        for match in _SEPARATORS.finditer(text):
            if match["separator"]:
                parts.append(text[start:match.start()].strip())
                start = match.end()
        parts.append(text[start:].strip())
        return [part for part in parts if part]

    lines = message.splitlines()
    marked = []
    in_list = explicit = False
    for line in lines:
        if match := _ACCEPTANCE_LINE.fullmatch(line):
            in_list = explicit = True
            marked.append(match[1])
        elif in_list and (bullet := _BULLET.fullmatch(line)):
            marked.append(bullet[1])
        elif line.strip():
            in_list = False
    if explicit:
        sources = {}
        for line in marked:
            for part in re.split(r"[；;。]", line):
                rings = list(_circle_requests(part)) if _RING_GROUP.fullmatch(part.strip()) else []
                for item in rings or [_parse_criterion(s) for s in clauses(part)]:
                    sources[item.source] = item
        return list(sources.values()) or [DrawingCriterion("验收条目未填写", "unrecognized")]

    candidates = list(_circle_requests(message))
    for line in lines:
        match = _REQUEST_LINE.fullmatch(line)
        if not match:
            continue
        parsed = [_parse_criterion(source) for source in clauses(match[1])]
        if all(item.kind not in {"unrecognized", "unsupported"} for item in parsed):
            candidates.extend(parsed)
    groups = Counter((item.kind, item.view, item.section, item.pattern, item.values) for item in candidates)
    return [item for item in candidates if item.kind in {"circle_set", "invalid_circle_set"}
            or groups[item.kind, item.view, item.section, item.pattern, item.values] == 1]


def _matches_count(actual, count, minimum):
    return actual >= count if minimum else actual == count


def _planned_evidence(plan, compiled):
    features = {feature.id: feature for feature in plan.features}
    line_operations = [item for item in [*plan.operations, *plan.annotations]
                       if item.kind.casefold() in {"centerline", "center_line", "hidden_line", "hidden_lines"}]
    markers = {f"{view.id}.{suffix}" for view in plan.views if view.section
               for suffix in ("cut_line", "arrow_1_-1", "arrow_1_1", "arrow_2_-1", "arrow_2_1")}
    for (call, parameters), output, owner in zip(compiled["calls"], compiled["call_outputs"], compiled["call_views"]):
        if call not in _TYPES or output in markers:
            continue
        proof = {"output": output, "type": _TYPES[call]}
        feature = features.get(output)
        role = feature.properties.get("role") if feature else None
        kinds = set()
        if call == "draw_circle":
            kinds.add("circle")
            if role == "hole" or (feature and feature.kind.casefold() in {"hole", "cylindrical_bore"}):
                kinds.add("hole")
        elif call == "draw_polyline" and parameters.get("closed"):
            if role != "rectangular_slot":
                kinds.add("closed_profile")
            elif not any(parameters.get("bulges", [])) and rectangular_vertices(parameters["vertices"]):
                kinds.add("rectangular_slot")
                proof["rectangle"] = True
        elif call == "draw_line":
            layer = parameters.get("layer")
            if str(layer).upper() == "CENTER":
                kinds.add("centerline")
            if str(layer).upper() == "HIDDEN":
                kinds.add("hidden_line")
            for operation in line_operations:
                if output in operation.outputs or output.startswith(f"{operation.id}."):
                    kinds.add("centerline" if operation.kind.casefold().startswith("center") else "hidden_line")
            if kinds and layer:
                proof["layer"] = layer
        elif call == "dimension_create":
            kinds.add("dimension")
        if call != "dimension_create":
            kinds.add("view")
        yield owner, kinds, proof
    for operation in compiled["runtime_operations"]:
        if operation["kind"] == "hatch":
            for output in operation["outputs"]:
                yield operation["view"], {"hatch"}, {"output": output, "type": "Hatch",
                                                     "layer": operation["layer"], "pattern": operation["pattern"]}


def _view_matches(view, criterion):
    if criterion.view == "section":
        return view.kind.casefold() in {"section", "partial_section"} and (
            not criterion.section or _section_label(view.section.label) == criterion.section
        )
    return view.kind.casefold() == criterion.view or view.direction == criterion.view


def check_drawing_coverage(criteria, plan, compiled):
    evidence = list(_planned_evidence(plan, compiled))
    facts = compiled_geometry(compiled["calls"], compiled["call_outputs"]) if any(item.values for item in criteria) else {}
    checklist, requirements = [], []
    used_ids = {item["id"] for item in compiled["requirements"]}
    for index, criterion in enumerate(criteria, 1):
        identifier = f"request_coverage_{index}"
        while identifier in used_ids:
            identifier += "_"
        used_ids.add(identifier)
        row = {"id": identifier, "source": criterion.source,
               "expected": criterion.count, "minimum": criterion.minimum, "planned": 0, "status": "planned"}
        checklist.append(row)
        if criterion.kind in {"unsupported", "unrecognized", "invalid_circle_set"}:
            row["status"] = criterion.kind
            continue

        views = [view.id for view in plan.views if criterion.view and _view_matches(view, criterion)]
        if criterion.view and not views:
            row["status"] = "missing_view"
            continue
        if criterion.kind != "view" and len(views) > 1:
            row["status"] = "ambiguous_view"
            continue

        if criterion.values:
            if criterion.kind in {"circle_set", "dimension_span"}:
                drawing_views = [v for v in plan.views if v.kind != "sheet" and (not views or v.id in views)]
                if len(drawing_views) > 1:
                    row["status"] = "ambiguous_view"
                    continue
                view = drawing_views[0] if drawing_views else None
                binder = bind_circle_set if criterion.kind == "circle_set" else bind_span
                geometry = binder(criterion, view, plan, compiled, facts)
            else:
                view = next(view for view in plan.views if view.id == views[0])
                geometry = bind_geometry(criterion, view, plan, evidence, facts)
            passed, expected_text, actual_text = check_geometry(geometry, facts)
            row.update(expected=expected_text, planned=actual_text, status="planned" if passed else "geometry_mismatch")
            if passed:
                requirements.append({"id": row["id"], "kind": "request_coverage", "severity": "error",
                                     "source": criterion.source, "expected": {"geometry": geometry}})
            continue

        if criterion.kind == "view":
            groups = [[proof for owner, kinds, proof in evidence if owner == view and "view" in kinds] for view in views]
            groups = [group for group in groups if group]
        else:
            groups = [[proof] for owner, kinds, proof in evidence
                      if criterion.kind in kinds and (not views or owner in views)
                      and (not criterion.pattern or str(proof.get("pattern", "")).upper() == criterion.pattern)]
        row["planned"] = len(groups)
        if not _matches_count(row["planned"], criterion.count, criterion.minimum):
            row["status"] = "count_mismatch"
            continue
        requirements.append({"id": row["id"], "kind": "request_coverage", "severity": "error",
                             "source": criterion.source, "expected": {"count": criterion.count,
                                                                       "minimum": criterion.minimum,
                                                                       "groups": groups}})
    return checklist, requirements


def coverage_errors(checklist):
    descriptions = {"invalid_circle_set": "同心圆数量、直径清单或直径值有冲突，请核对原始要求",
                    "missing_view": "任务单缺少指定视图", "ambiguous_view": "匹配了多个视图，请指明目标视图",
                    "unsupported": "当前完整性检查未支持核对此类型", "unrecognized": "验收条件无法解析"}
    errors = []
    for row in checklist:
        status = row["status"]
        if status == "planned":
            continue
        if status == "count_mismatch":
            expectation = f"至少 {row['expected']}" if row["minimum"] else str(row["expected"])
            detail = f"要求 {expectation} 项，任务单实际规划 {row['planned']} 项"
        elif status == "geometry_mismatch":
            detail = f"预期 {row['expected']}，任务单实际为 {row['planned']}"
        else:
            detail = descriptions[status]
        errors.append(f"「{row['source']}」{detail}")
    return errors


async def read_saved_geometry(path, handles):
    if not handles:
        return {}
    script = Path(__file__).with_name("read-dwg-geometry.mjs")
    process = await asyncio.create_subprocess_exec(
        "node", str(script), str(path), *sorted(handles), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(stderr.decode(errors="replace").strip() or "DWG reader exited unexpectedly")
    return json.loads(stdout)


def verify_saved_coverage(expected, rows, handles_by_id, saved_geometry):
    counted = set()
    for group in expected["groups"]:
        for proof in group:
            handle = handles_by_id.get(proof["output"])
            if not handle or handle in counted:
                continue
            if proof.get("rectangle"):
                polyline = saved_geometry.get(handle.upper(), {})
                if any(polyline.get("bulges", [])) or not rectangular_vertices(polyline.get("vertices", [])):
                    continue
                counted.add(handle)
                break
            entity = rows.get(handle)
            if not entity or not str(entity.get("type", "")).casefold().endswith(proof["type"].casefold()):
                continue
            if "layer" in proof and str(entity.get("layer", "")).casefold() != str(proof["layer"]).casefold():
                continue
            # ModelSpace enumeration can expose only IAcadEntity, without the pattern name.
            if "pattern" in proof and str(saved_geometry.get(handle.upper(), {}).get("pattern", "")).casefold() != proof["pattern"].casefold():
                continue
            counted.add(handle)
            break
    actual = len(counted)
    return _matches_count(actual, expected["count"], expected["minimum"]), actual
