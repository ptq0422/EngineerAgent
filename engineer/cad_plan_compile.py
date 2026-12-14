"""Compile validated CAD plans into two-dimensional drawing calls."""

import math

from cad_resources import add_resource_options
from cad_plan_contract import (
    MAX_STAGE_ENTITIES, CadPlanV2, PlanAnnotation, PlanFeature, PlanRequirement, _ANNOTATION_LAYER_BY_KIND,
    _CIRCLE_FEATURE_KINDS, _DIMENSION_KINDS, _HOLE_DIMENSION_KINDS,
    _POLYLINE_FEATURE_KINDS, _SECTION_DIRECTIONS, _SECTION_TOLERANCE, _TEXT_KINDS,
    _as_list, _finite_point, _ordered_operations, _reference_list, _require_line,
)


def _transform_point(point, view):
    point = list(point)
    if view is None or view.coordinate_space == "sheet":
        return point
    origin = view.origin or [0, 0]
    return [origin[0] + view.scale * point[0], origin[1] + view.scale * point[1]]


def _transform_length(value, view):
    if view is None or view.coordinate_space == "sheet":
        return value
    return value * view.scale


def _view_for(plan: CadPlanV2, view_id):
    if not view_id:
        return None
    return next((view for view in plan.views if view.id == view_id), None)


def _labeled_view_ids(operations, views):
    labeled = set()
    for operation in operations:
        view = views.get(operation.inputs.get("view"))
        kind = operation.kind.casefold()
        if view is None or kind not in _TEXT_KINDS:
            continue
        layer = str(operation.parameters.get("layer", "")).strip().upper()
        if (kind == "view_label" or layer == "VIEW_LABEL"
                or (view.name and operation.parameters.get("content") == view.name)):
            labeled.add(view.id)
    return labeled


def _section_mark_calls(view, parent_view):
    section = view.section
    first, second = section.cutting_line
    direction = _SECTION_DIRECTIONS[section.viewing_direction]
    perpendicular = [-direction[1], direction[0]]
    label = section.label.split("-", 1)[0]
    calls = []
    outputs = []
    calls.append(("draw_line", {"start": _transform_point(first, parent_view),
                                 "end": _transform_point(second, parent_view), "layer": section.layer}))
    outputs.append(f"{view.id}.cut_line")
    for index, endpoint in enumerate((first, second), 1):
        base = [endpoint[0] - direction[0] * 3, endpoint[1] - direction[1] * 3]
        for side in (-1, 1):
            wing = [base[0] + perpendicular[0] * side * 1.2,
                    base[1] + perpendicular[1] * side * 1.2]
            calls.append(("draw_line", {"start": _transform_point(wing, parent_view),
                                         "end": _transform_point(endpoint, parent_view), "layer": section.layer}))
            outputs.append(f"{view.id}.arrow_{index}_{side}")
        label_point = [endpoint[0] + perpendicular[0] * 2.5,
                       endpoint[1] + perpendicular[1] * 2.5]
        calls.append(("text_create", {"content": label,
                                      "insertion_point": _transform_point(label_point, parent_view),
                                      "height": _transform_length(section.text_height, parent_view),
                                      "layer": section.layer, "style": "ENGINEER_CN"}))
        outputs.append(f"{view.id}.label_{index}")
    return calls, outputs


def _feature_call(feature: PlanFeature, view=None):
    geometry = feature.geometry
    layer = geometry.get("layer") or feature.properties.get("layer")
    kind = feature.kind.casefold()
    points = geometry.get("points") or geometry.get("vertices")
    if kind in {"line", "edge"}:
        points = points or [geometry.get("start"), geometry.get("end")]
        if not points or len(points) != 2 or not all(_finite_point(point) for point in points):
            raise ValueError(f"特征 {feature.id} 的直线几何无效。")
        return "draw_line", {"start": _transform_point(points[0], view),
                              "end": _transform_point(points[1], view), "layer": layer}, feature.id
    if kind in _CIRCLE_FEATURE_KINDS:
        center = geometry.get("center") or (points[0] if points and len(points) == 1 else None)
        radius = geometry.get("radius")
        if not _finite_point(center) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
            raise ValueError(f"特征 {feature.id} 的圆形几何无效。")
        return "draw_circle", {"center": _transform_point(center, view),
                                "radius": _transform_length(radius, view), "layer": layer}, feature.id
    if kind in _POLYLINE_FEATURE_KINDS:
        if not isinstance(points, list) or len(points) < 2 or not all(_finite_point(point) for point in points):
            raise ValueError(f"特征 {feature.id} 的折线几何无效。")
        closed = bool(geometry.get("closed", kind != "polyline"))
        arguments = {"vertices": [_transform_point(point, view) for point in points], "closed": closed, "layer": layer}
        if geometry.get("bulges") is not None:
            arguments["bulges"] = geometry["bulges"]
        return "draw_polyline", arguments, feature.id
    if kind == "block":
        position = geometry.get("position") or geometry.get("insertion_point") or (points[0] if points else None)
        component_id = geometry.get("component_id") or feature.properties.get("component_id")
        if not _finite_point(position) or not component_id:
            raise ValueError(f"特征 {feature.id} 的图块引用无效。")
        scale = geometry.get("scale", 1)
        angle = geometry.get("angle", 0)
        if (not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0
                or not isinstance(angle, (int, float)) or not math.isfinite(angle)):
            raise ValueError(f"特征 {feature.id} 的组件比例或旋转角无效。")
        return "component_insert", {"component_id": component_id, "position": _transform_point(position, view),
                                      "scale": scale, "angle": angle, "layer": layer}, feature.id
    raise ValueError(f"暂不支持的 v2 特征类型：{feature.kind}。")


def _closed_profile_points(feature):
    kind = feature.kind.casefold()
    points = feature.geometry.get("points") or feature.geometry.get("vertices")
    if kind not in _POLYLINE_FEATURE_KINDS or not feature.geometry.get("closed", kind != "polyline"):
        raise ValueError(f"板件特征 {feature.id} 必须使用闭合二维轮廓。")
    if points[0] == points[-1]:
        points = points[:-1]
    return points


def _orthogonal_profile_edges(outline):
    points = _closed_profile_points(outline)
    edges = list(zip(points, points[1:] + points[:1]))
    if any(outline.geometry.get("bulges") or []) or len(points) < 4 or any(
        (a[0] == b[0]) == (a[1] == b[1]) for a, b in edges
    ):
        raise ValueError(f"板件特征 {outline.id} 的正视轮廓必须由水平和垂直边组成。")
    return edges


def _plate_openings(operation, outline, feature_by_id):
    for ref in _reference_list(operation.inputs.get("feature_refs")):
        feature = feature_by_id[ref]
        members = [feature]
        if feature.kind.casefold() == "feature_group":
            members = [item for item in feature_by_id.values() if item.properties.get("pattern") == ref]
            if not members:
                raise ValueError(f"板件操作 {operation.id} 引用的阵列 {ref} 没有二维实体。")
        for member in members:
            if member.view != outline.view:
                raise ValueError(f"板件开孔 {member.id} 不属于正视图。")
            yield member


def _rectangular_opening_extents(opening):
    edges = _orthogonal_profile_edges(opening)
    points = [start for start, _ in edges]
    xs, ys = sorted({x for x, _ in points}), sorted({y for _, y in points})
    if len(points) != 4 or len(xs) != 2 or len(ys) != 2 or len({tuple(point) for point in points}) != 4:
        raise ValueError(f"板件开孔 {opening.id} 必须是圆孔或轴对齐的矩形槽。")
    return xs, ys


def _plate_edge_calls(operation, view, feature_by_id):
    parameters = operation.parameters
    thickness = parameters["thickness"]
    layer = parameters.get("layer", "0")
    hidden_layer = parameters.get("hidden_layer", "HIDDEN")
    outline = feature_by_id[operation.inputs["outline"]]
    edges = _orthogonal_profile_edges(outline)

    xs = sorted({a[0] for a, _ in edges})
    horizontal_edges = [(min(a[0], b[0]), max(a[0], b[0]), a[1])
                        for a, b in edges if a[1] == b[1]]
    exposed_edges = []
    for left, right in zip(xs, xs[1:]):
        midpoint = (left + right) / 2
        visible_y = max((y for start, end, y in horizontal_edges if start < midpoint < end), default=None)
        if visible_y is None:
            raise ValueError(f"板件俯视操作 {operation.id} 的轮廓在 X 方向不连续。")
        exposed_edges.append(visible_y)
    left, right = xs[0], xs[-1]
    steps = [x for x, a, b in zip(xs[1:-1], exposed_edges, exposed_edges[1:]) if a != b]
    visible_xs = {left, right, *steps}
    hidden_xs = set()
    for member in _plate_openings(operation, outline, feature_by_id):
        if member.kind.casefold() in _CIRCLE_FEATURE_KINDS:
            center = member.geometry.get("center") or member.geometry["points"][0]
            radius = member.geometry["radius"]
            limits = [center[0] - radius, center[0] + radius]
        else:
            limits, _ = _rectangular_opening_extents(member)
        if not left < limits[0] < limits[1] < right:
            raise ValueError(f"板件俯视操作 {operation.id} 的开孔 {member.id} 超出板轮廓。")
        hidden_xs.update(limits)

    corners = [[left, 0], [right, 0], [right, thickness], [left, thickness]]
    calls = [("draw_polyline", {"vertices": [_transform_point(point, view) for point in corners],
                                "closed": True, "layer": layer})]
    outputs = [f"{operation.id}.outline"]
    for label, positions, line_layer in (("step", steps, layer), ("hidden", sorted(hidden_xs - visible_xs), hidden_layer)):
        for index, x in enumerate(positions, 1):
            calls.append(("draw_line", {"start": _transform_point([x, 0], view),
                                        "end": _transform_point([x, thickness], view), "layer": line_layer}))
            outputs.append(f"{operation.id}.{label}_{index}")
    if operation.outputs and len(operation.outputs) != len(outputs):
        raise ValueError(f"板件俯视操作 {operation.id} 的 outputs 数量必须与生成实体数一致。")
    return calls, operation.outputs or outputs


def _plate_section_intervals(section, source, feature_by_id):
    first, second = section.cutting_line
    direction = _SECTION_DIRECTIONS[section.viewing_direction]
    normal_axis = 1 if direction[1] else 0
    span_axis = 1 - normal_axis
    station = first[normal_axis]
    if station != second[normal_axis]:
        raise ValueError("板件剖切线必须水平或垂直，观察方向必须垂直于剖切线。")
    cut_start, cut_end = sorted((first[span_axis], second[span_axis]))
    normal_sign = direction[normal_axis]

    def crosses(a, b):
        low, high = sorted((a, b))
        # At an edge, use the material on the side the arrows point towards.
        return low <= station < high if normal_sign > 0 else low < station <= high

    outline = feature_by_id[source.inputs["outline"]]
    crossings = sorted(a[span_axis] for a, b in _orthogonal_profile_edges(outline)
                       if a[span_axis] == b[span_axis] and crosses(a[normal_axis], b[normal_axis]))
    if len(crossings) % 2:
        raise ValueError(f"板件轮廓 {outline.id} 的剖切交点无法配对。")

    openings = []
    for opening in _plate_openings(source, outline, feature_by_id):
        if opening.kind.casefold() in _CIRCLE_FEATURE_KINDS:
            center = opening.geometry.get("center") or opening.geometry["points"][0]
            radius = opening.geometry["radius"]
            distance = abs(center[normal_axis] - station)
            if distance < radius:
                half_chord = math.sqrt((radius - distance) * (radius + distance))
                openings.append((center[span_axis] - half_chord, center[span_axis] + half_chord))
        else:
            extents = _rectangular_opening_extents(opening)
            if crosses(*extents[normal_axis]):
                openings.append(tuple(extents[span_axis]))
    openings.sort()

    material = []
    for start, end in zip(crossings[::2], crossings[1::2]):
        cursor, end = max(start, cut_start), min(end, cut_end)
        for left, right in openings:
            if left >= end:
                break
            if right <= cursor:
                continue
            if left - cursor > _SECTION_TOLERANCE:
                material.append((cursor, left))
            cursor = max(cursor, right)
        if end - cursor > _SECTION_TOLERANCE:
            material.append((cursor, end))
    if not material:
        raise ValueError(f"剖切线 {section.label} 的指定范围内没有可绘制的板件材料。")
    # Section-local x grows to the viewer's right. Preserve the source coordinate datum.
    if direction[1] < 0 or direction[0] > 0:
        material = [(-end, -start) for start, end in reversed(material)]
    return material


def _plate_section_calls(operation, view, source, feature_by_id, include_label):
    intervals = _plate_section_intervals(view.section, source, feature_by_id)
    thickness = source.parameters["thickness"]
    layer = view.section.layer
    pattern = operation.parameters.get("pattern", "ANSI31")
    calls, outputs, hatches = [], [], []
    for index, (left, right) in enumerate(intervals, 1):
        boundary = f"{operation.id}.material_{index}"
        hatch = f"{operation.id}.hatch_{index}"
        corners = [[left, 0], [right, 0], [right, thickness], [left, thickness]]
        calls.append(("draw_polyline", {"vertices": [_transform_point(point, view) for point in corners],
                                        "closed": True, "layer": layer}))
        outputs.append(boundary)
        hatches.append({"id": hatch, "kind": "hatch", "boundary_refs": [boundary], "view": view.id,
                        "pattern": pattern, "layer": layer, "outputs": [hatch]})
    if include_label:
        midpoint = (intervals[0][0] + intervals[-1][1]) / 2
        height = view.section.text_height
        calls.append(("text_create", {"content": view.name or f"{view.section.label} 剖视",
                                      "insertion_point": _transform_point([midpoint, -3 * height], view),
                                      "height": _transform_length(height, view), "layer": "VIEW_LABEL",
                                      "style": "ENGINEER_CN"}))
        outputs.append(f"{operation.id}.caption")
    return calls, outputs, hatches


def _hole_dimension_call(operation, view, feature_by_id):
    if len(operation.outputs) > 1 or (view and view.scale != 1):
        raise ValueError(f"关联尺寸操作 {operation.id} 使用 1:1 视图，且最多声明一个 output。")
    feature = feature_by_id[_reference_list(operation.inputs["feature_refs"])[0]]
    if feature.kind.casefold() not in _CIRCLE_FEATURE_KINDS:
        raise ValueError(f"尺寸操作 {operation.id} 必须引用一个圆孔实体。")
    center = feature.geometry.get("center") or feature.geometry["points"][0]
    parameters = operation.parameters
    arguments = {"layer": parameters.get("layer", "DIM")}
    if operation.kind.casefold() == "hole_diameter_dimension":
        leader_length = parameters.get("leader_length", 0)
        if not _finite_point([leader_length, 0]) or leader_length < 0:
            raise ValueError(f"尺寸操作 {operation.id} 的 leader_length 必须为非负数。")
        x, y = center
        radius = feature.geometry["radius"]
        points = [[x - radius, y], [x + radius, y]]
        arguments.update(kind="diametric", leader_length=leader_length)
    else:
        datum = parameters["datum"]
        horizontal = parameters["axis"] == "x"
        coordinate = 0 if horizontal else 1
        if datum[coordinate] == center[coordinate]:
            raise ValueError(f"尺寸操作 {operation.id} 的孔心与基准在标注方向上重合。")
        points = [datum, center, parameters["position"]]
        arguments.update(kind="rotated", rotation=0 if horizontal else math.pi / 2)
    arguments["points"] = [_transform_point(point, view) for point in points]
    return "dimension_create", arguments


def compile_plan(plan: CadPlanV2):
    """Compile the first operation slice while preserving logical references."""
    coordinates = plan.coordinate_system
    if (coordinates.model_origin != [0, 0] or coordinates.view_origin != [0, 0]
            or coordinates.sheet_origin != [0, 0]
            or coordinates.model_axes or coordinates.view_axes or coordinates.sheet_axes):
        raise ValueError("当前执行器只支持默认 WCS/图纸坐标，非默认 coordinate_system 尚未接入变换编译。")
    calls = []
    call_outputs = []
    runtime_operations = []
    section_requirements = []
    feature_by_id = {feature.id: feature for feature in plan.features}

    views = {view.id: view for view in plan.views}
    for feature in plan.features:
        if feature.kind.casefold() in {"reference", "hole_projection", "feature_group"}:
            continue
        name, arguments, output = _feature_call(feature, views.get(feature.view))
        add_resource_options(name, arguments, hatch=feature.geometry.get("hatch_pattern"),
                             style=feature.geometry.get("line_style"))
        calls.append((name, arguments))
        call_outputs.append(output)

    output_views = {feature.id: feature.view for feature in plan.features}
    for view in plan.views:
        if view.kind.casefold() not in {"section", "partial_section"}:
            continue
        parent_view = views[view.parent_view]
        section_calls, section_outputs = _section_mark_calls(view, parent_view)
        calls.extend(section_calls)
        call_outputs.extend(section_outputs)
        output_views.update({output: parent_view.id for output in section_outputs})

    operations = _ordered_operations([*plan.operations, *plan.annotations])
    operation_by_id = {operation.id: operation for operation in operations}
    labeled_views = _labeled_view_ids(operations, views)
    include_labels = "view_labels" not in _as_list(plan.presentation.get("omit_annotations"))
    for operation in operations:
        kind = operation.kind.casefold()
        parameters = dict(operation.parameters)
        view = _view_for(plan, operation.inputs.get("view"))
        if kind == "plate_edge_view":
            edge_calls, edge_outputs = _plate_edge_calls(operation, view, feature_by_id)
            calls.extend(edge_calls)
            call_outputs.extend(edge_outputs)
        elif kind == "plate_section_view":
            source = operation_by_id[operation.inputs["source"]]
            section_calls, section_outputs, hatches = _plate_section_calls(
                operation, view, source, feature_by_id, include_labels and view.id not in labeled_views,
            )
            calls.extend(section_calls)
            call_outputs.extend(section_outputs)
            runtime_operations.extend(hatches)
            section_requirements.append(PlanRequirement(
                id=operation.id, kind="entity_exists", view=view.id,
                expected={"entity_type": "HATCH", "layer": view.section.layer, "minimum": len(hatches)},
            ))
        elif kind in _HOLE_DIMENSION_KINDS:
            calls.append(_hole_dimension_call(operation, view, feature_by_id))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in _DIMENSION_KINDS:
            if len(operation.outputs) > 1:
                raise ValueError(f"尺寸操作 {operation.id} 最多只能声明一个 output。")
            annotation_kind = parameters.pop("kind", "aligned" if kind == "dimension" else kind.removesuffix("_dimension"))
            points = parameters.pop("points", None)
            expected_points = {"aligned": 3, "rotated": 3, "angular": 4, "radial": 2, "diametric": 2}
            if annotation_kind not in expected_points or not isinstance(points, list) or len(points) != expected_points[annotation_kind] or not all(_finite_point(point) for point in points):
                raise ValueError(f"尺寸操作 {operation.id} 必须提供 points。")
            leader_length = parameters.pop("leader_length", 0)
            if not isinstance(leader_length, (int, float)) or not math.isfinite(leader_length) or leader_length < 0:
                raise ValueError(f"尺寸操作 {operation.id} 的 leader_length 无效。")
            arguments = {"kind": annotation_kind, "points": [_transform_point(point, view) for point in points],
                         "leader_length": _transform_length(leader_length, view), "layer": parameters.pop("layer", None)}
            if annotation_kind == "rotated":
                rotation = parameters.get("rotation", 0)
                if not _finite_point([rotation, 0]):
                    raise ValueError(f"尺寸操作 {operation.id} 的 rotation 无效。")
                arguments["rotation"] = rotation
            calls.append(("dimension_create", arguments))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"text", "view_label", "technical_note", "title_block"}:
            if len(operation.outputs) > 1:
                raise ValueError(f"文字操作 {operation.id} 最多只能声明一个 output。")
            required = {"content", "insertion_point", "height"} - parameters.keys()
            if required:
                raise ValueError(f"文字操作 {operation.id} 缺少：{', '.join(sorted(required))}。")
            parameters["insertion_point"] = _transform_point(parameters["insertion_point"], view)
            parameters["height"] = _transform_length(parameters["height"], view)
            if kind in _ANNOTATION_LAYER_BY_KIND and parameters.get("layer") is None:
                parameters["layer"] = _ANNOTATION_LAYER_BY_KIND[kind]
            calls.append(("text_create", parameters))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"centerline", "center_line"}:
            refs = _reference_list(operation.inputs.get("feature_refs", []))
            generated_outputs = []
            explicit_segments = parameters.get("segments")
            if explicit_segments:
                for index, segment in enumerate(explicit_segments, 1):
                    _require_line({"start": segment[0], "end": segment[1]}, operation.id)
                    calls.append(("draw_line", {"start": _transform_point(segment[0], view),
                                                  "end": _transform_point(segment[1], view),
                                                  "layer": parameters.get("layer", "CENTER")}))
                    generated_outputs.append(f"{operation.id}.segment_{index}")
                if operation.outputs and len(operation.outputs) != len(generated_outputs):
                    raise ValueError(f"中心线操作 {operation.id} 的 outputs 数量必须与生成线段数一致。")
                call_outputs.extend(operation.outputs or generated_outputs)
                continue
            for ref in refs:
                feature = feature_by_id.get(ref)
                if not feature or feature.kind.casefold() not in {"circle", "cylindrical_bore", "hole", "shaft"}:
                    raise ValueError(f"中心线操作 {operation.id} 需要圆形特征引用。")
                center = feature.geometry.get("center")
                radius = feature.geometry.get("radius")
                extension = parameters.get("extension", 1.2)
                if not _finite_point(center) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
                    raise ValueError(f"中心线操作 {operation.id} 引用的圆形特征几何无效。")
                if not isinstance(extension, (int, float)) or not math.isfinite(extension) or extension <= 0:
                    raise ValueError(f"中心线操作 {operation.id} 的 extension 必须是正有限数。")
                center = _transform_point(center, view)
                radius = _transform_length(radius * extension, view)
                layer = parameters.get("layer", "CENTER")
                calls.extend([( "draw_line", {"start": [center[0] - radius, center[1]], "end": [center[0] + radius, center[1]], "layer": layer}),
                              ("draw_line", {"start": [center[0], center[1] - radius], "end": [center[0], center[1] + radius], "layer": layer})])
                generated_outputs.extend([f"{operation.id}.{ref}.x", f"{operation.id}.{ref}.y"])
            if operation.outputs and len(operation.outputs) != len(generated_outputs):
                raise ValueError(f"中心线操作 {operation.id} 的 outputs 数量必须与生成线段数一致。")
            call_outputs.extend(operation.outputs or generated_outputs)
        elif kind in {"hidden_line", "hidden_lines", "section_mark"}:
            lines = parameters.get("lines", [])
            if kind == "section_mark" and not lines:
                start, end = parameters.get("start"), parameters.get("end")
                if _finite_point(start) and _finite_point(end):
                    lines = [{"start": start, "end": end}]
            if operation.inputs.get("feature_refs") and not lines:
                raise ValueError(f"操作 {operation.id} 的 feature_refs 投影尚未实现，请暂用显式 lines。")
            if not lines:
                raise ValueError(f"操作 {operation.id} 必须提供 lines 或 start/end。")
            for line in lines:
                _require_line(line, operation.id)
            layer = parameters.get("layer", "HIDDEN" if kind.startswith("hidden") else "SECTION")
            generated_outputs = []
            for index, line in enumerate(lines):
                calls.append(("draw_line", {"start": _transform_point(line["start"], view),
                                              "end": _transform_point(line["end"], view), "layer": layer}))
                generated_outputs.append(f"{operation.id}.line_{index + 1}")
            if kind == "section_mark" and parameters.get("label"):
                for label_index, point in enumerate((parameters.get("label_start"), parameters.get("label_end")), 1):
                    if _finite_point(point):
                        calls.append(("text_create", {"content": parameters["label"],
                                                       "insertion_point": _transform_point(point, view),
                                                       "height": _transform_length(parameters.get("text_height", 3.5), view), "layer": layer,
                                                       "style": parameters.get("style", "ENGINEER_CN")}))
                        generated_outputs.append(f"{operation.id}.label_{label_index}")
            if operation.outputs and len(operation.outputs) != len(generated_outputs):
                raise ValueError(f"操作 {operation.id} 的 outputs 数量必须与生成实体数一致。")
            call_outputs.extend(operation.outputs or generated_outputs)
        elif kind == "hatch":
            if len(operation.outputs) > 1:
                raise ValueError(f"填充操作 {operation.id} 最多只能声明一个 output。")
            boundaries = _reference_list(operation.inputs.get("boundaries", []))
            if not boundaries:
                raise ValueError(f"填充操作 {operation.id} 必须提供 boundaries。")
            runtime_operations.append({"id": operation.id, "kind": "hatch", "boundary_refs": boundaries,
                                       "view": operation.inputs.get("view"),
                                       "pattern": parameters.get("pattern", "ANSI31"),
                                       "layer": parameters.get("layer", "SECTION"),
                                       "outputs": operation.outputs or [operation.id]})
        elif kind == "feature_group":
            if not operation.inputs.get("features"):
                raise ValueError(f"特征组操作 {operation.id} 必须提供 features。")
        else:
            raise ValueError(f"暂不支持的 v2 操作类型：{operation.kind}。")
    stages = plan.stages
    stage_counts = [int(stage.get("entity_count", 0)) for stage in stages]
    if not stage_counts or sum(stage_counts) != len(calls) or any(
        not 1 <= count <= MAX_STAGE_ENTITIES for count in stage_counts
    ):
        if len(calls) <= MAX_STAGE_ENTITIES:
            stages = [{"title": "绘制计划", "entity_count": len(calls)}]
        else:
            stages = [
                {"title": f"绘制第 {offset + 1}–{min(offset + MAX_STAGE_ENTITIES, len(calls))} 项",
                 "entity_count": min(MAX_STAGE_ENTITIES, len(calls) - offset)}
                for offset in range(0, len(calls), MAX_STAGE_ENTITIES)
            ]
    requirements = []
    for item in [*plan.requirements, *section_requirements]:
        requirement = item.model_dump(mode="json")
        expected = requirement["expected"]
        if requirement["kind"] == "dimension" and "value" not in expected and "diameter" in expected:
            expected["value"] = expected["diameter"]
        requirements.append(requirement)
    operation_views = {}
    for operation in operations:
        view_id = operation.inputs.get("view")
        for output in call_outputs:
            if output == operation.id or output in operation.outputs or output.startswith(f"{operation.id}."):
                operation_views[output] = view_id
    output_views.update(operation_views)
    for operation in operations:
        if operation.kind.casefold() == "hatch":
            for output in operation.outputs or [operation.id]:
                output_views[output] = operation.inputs.get("view")
    for runtime_operation in runtime_operations:
        output_views.update({output: runtime_operation.get("view")
                             for output in runtime_operation["outputs"]})
    if section_requirements:
        compiled_ids = [*call_outputs, *(output for op in runtime_operations for output in op["outputs"])]
        if len(set(compiled_ids)) != len(compiled_ids):
            raise ValueError("板件剖视的输出 ID 与其他绘图图元重名。")
    return {"calls": calls, "call_outputs": call_outputs, "runtime_operations": runtime_operations,
            "call_views": [output_views.get(output) for output in call_outputs],
            "view_outputs": {view.id: [output for output, owner in output_views.items() if owner == view.id]
                             for view in plan.views},
            "requirements": requirements, "stages": stages}


def complete_plate_annotations(plan, include_title_block):
    projection = next((op for op in plan.operations if op.kind.casefold() == "plate_edge_view"), None)
    if projection is None:
        return plan
    views = {view.id: view for view in plan.views}
    top = views[projection.inputs["view"]]
    front = views[top.parent_view]
    presentation = plan.presentation
    if not any((front.name, top.name, presentation.get("title"), presentation.get("drawing_number"),
                presentation.get("technical_notes"))):
        return plan
    omitted = _as_list(presentation.get("omit_annotations"))
    source = next(feature for feature in plan.features if feature.id == projection.inputs["outline"])
    points = _closed_profile_points(source)
    left, right = min(point[0] for point in points), max(point[0] for point in points)
    bottom, upper = min(point[1] for point in points), max(point[1] for point in points)
    midpoint = (left + right) / 2
    offset = max(24, (right - left) * 0.1)
    existing = [*plan.operations, *plan.annotations]
    text_operations = [op for op in existing if op.kind.casefold() in _TEXT_KINDS]
    existing_ids = {item.id for item in [*plan.features, *plan.views, *existing]}
    existing_ids.update(output for op in existing for output in op.outputs)
    added = []

    def add(label, kind, view_id, **parameters):
        item_id = f"default_{label}"
        suffix = 2
        while item_id in existing_ids:
            item_id = f"default_{label}_{suffix}"
            suffix += 1
        existing_ids.add(item_id)
        added.append(PlanAnnotation(id=item_id, kind=kind, inputs={"view": view_id}, parameters=parameters))

    if "dimensions" not in omitted and front.scale == 1:
        def has_span(axis, low, high):
            for op in existing:
                kind = op.kind.casefold()
                if op.inputs.get("view") != front.id or kind not in _DIMENSION_KINDS:
                    continue
                dimension_kind = op.parameters.get("kind", kind.removesuffix("_dimension"))
                endpoints = op.parameters.get("points") or []
                if len(endpoints) < 2:
                    continue
                a, b = endpoints[:2]
                if not _finite_point(a) or not _finite_point(b):
                    continue
                if dimension_kind == "aligned" and a[1 - axis] != b[1 - axis]:
                    continue
                if dimension_kind == "rotated":
                    angle = op.parameters.get("rotation", 0)
                    if not _finite_point([angle, 0]) or not math.isclose(
                        (math.sin if axis == 0 else math.cos)(angle), 0, abs_tol=1e-9
                    ):
                        continue
                if dimension_kind in {"aligned", "rotated"} and sorted((a[axis], b[axis])) == [low, high]:
                    return True
            return False

        if right > left and not has_span(0, left, right):
            ends = [min((point for point in points if point[0] == x), key=lambda point: point[1])
                    for x in (left, right)]
            add("overall_width", "rotated_dimension", front.id, points=[*ends, [midpoint, bottom - offset]],
                rotation=0, layer="DIM")
        if upper > bottom and not has_span(1, bottom, upper):
            ends = [min((point for point in points if point[1] == y), key=lambda point: point[0])
                    for y in (bottom, upper)]
            add("overall_height", "rotated_dimension", front.id,
                points=[*ends, [left - offset, (bottom + upper) / 2]], rotation=math.pi / 2, layer="DIM")

    if "view_labels" not in omitted:
        labeled_views = _labeled_view_ids(text_operations, views)
        for view, y in ((front, bottom - offset - 14), (top, projection.parameters["thickness"] + 10)):
            if view.name and view.id not in labeled_views:
                add("caption", "view_label", view.id, content=view.name, insertion_point=[midpoint, y],
                    height=3.5, style="ENGINEER_CN")

    def has_text_role(kind, layers):
        return any(op.kind.casefold() == kind or str(op.parameters.get("layer", "")).upper() in layers
                   for op in text_operations)

    metadata_x, metadata_y = right + 20, upper
    if include_title_block and "title_block" not in omitted and not has_text_role("title_block", {"TITLE", "TITLE_BLOCK"}):
        title = presentation.get("title") or plan.output_title
        number = presentation.get("drawing_number")
        title_rows = [title, f"图号：{number.strip()}" if isinstance(number, str) and number.strip() else None]
        if any(isinstance(row, str) and row.strip() for row in title_rows):
            title_rows.append(f"单位：{plan.unit}")
            for row in title_rows:
                if isinstance(row, str) and row.strip():
                    add("title", "title_block", front.id, content=row.strip(), insertion_point=[metadata_x, metadata_y],
                        height=3.5, style="ENGINEER_CN")
                    metadata_y -= 9

    if "technical_notes" not in omitted and not has_text_role("technical_note", {"NOTE", "TECHNICAL_NOTE"}):
        for note in _as_list(presentation.get("technical_notes")):
            if isinstance(note, str) and note.strip():
                add("note", "technical_note", front.id, content=note.strip(),
                    insertion_point=[metadata_x, metadata_y - 5], height=3.5, style="ENGINEER_CN")
                metadata_y -= 9

    if not added:
        return plan
    return plan.model_copy(update={"annotations": [*plan.annotations, *added]})
