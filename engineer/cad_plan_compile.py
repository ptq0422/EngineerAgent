"""Compile validated CAD plans into two-dimensional drawing calls."""

import math

from cad_geometry_checks import (
    DECLARED_RELATIONS, anchor_point, compiled_geometry, cut_circular_reliefs, linear_distance, parse_anchor,
    profile_extrema,
)
from cad_resources import add_resource_options
from cad_spatial_relations import SPATIAL_RULES, containment_requirement, segment_angle
from cad_presentation import geometry_bounds, place_view_origins
from cad_plan_contract import (
    MAX_STAGE_ENTITIES, CadPlanV2, PlanAnnotation, PlanFeature, PlanRequirement, _ANNOTATION_LAYER_BY_KIND,
    _CIRCLE_FEATURE_KINDS, _DIMENSION_KINDS, _HOLE_DIMENSION_KINDS,
    _POLYLINE_FEATURE_KINDS, _SECTION_DIRECTIONS, _SECTION_TOLERANCE, _TEXT_KINDS,
    _as_list, _finite_point, _ordered_operations, _reference_list, _require_line,
    primary_geometry_output, pattern_members,
)


def _transform_point(point, view):
    point = list(point)
    if view is None or view.coordinate_space == "sheet":
        return point
    origin = view.origin_point or [0, 0]
    return [origin[0] + view.scale * point[0], origin[1] + view.scale * point[1]]


def _transform_length(value, view):
    if view is None or view.coordinate_space == "sheet":
        return value
    return value * view.scale


def _orthogonal_dimension_axis(first, second):
    same_x, same_y = (math.isclose(a, b, rel_tol=0, abs_tol=1e-9) for a, b in zip(first, second))
    if same_x != same_y:
        return "y" if same_x else "x"
    return None


def _dimension_position(first, second, axis, bounds, side=None):
    left, bottom, right, top = bounds
    middle = [(a + b) / 2 for a, b in zip(first, second)]
    gap = max(right - left, top - bottom) * 0.05
    if axis in {"x", "y"}:
        cross = 1 if axis == "x" else 0
        low, high = bounds[cross], bounds[cross + 2]
        use_low = side in {"bottom", "left"} if side else middle[cross] - low < high - middle[cross]
        middle[cross] = low - gap if use_low else high + gap
        return middle
    dx, dy = (b - a for a, b in zip(first, second))
    length = math.hypot(dx, dy)
    nx, ny = -dy / length, dx / length
    distance = max(nx * (x - middle[0]) + ny * (y - middle[1])
                   for x in (left, right) for y in (bottom, top)) + gap
    return [middle[0] + nx * distance, middle[1] + ny * distance]


def _labeled_view_ids(operations, views):
    labeled = set()
    for operation in operations:
        view = views.get(operation.view_id)
        kind = operation.kind.casefold()
        if view is None or kind not in _TEXT_KINDS:
            continue
        layer = str(operation.parameters.get("layer", "")).strip().upper()
        if (kind == "view_label" or layer == "VIEW_LABEL"
                or (view.name and operation.parameters.get("content") == view.name)):
            labeled.add(view.id)
    return labeled


def _matches_section_mark(operation, views):
    target = operation.inputs.get("section_view")
    if target is None:
        return False
    view = views.get(target) if isinstance(target, str) else None
    if (not view or view.kind.casefold() not in {"section", "partial_section"}
            or not view.section or view.parent_view_id != operation.view_id):
        raise ValueError(f"操作 {operation.id} 的 section_view 与父视图不一致。")
    section = view.section
    first, last = section.cutting_line
    label = section.label.split("-", 1)[0]
    expected = {"start": first, "end": last, "lines": [{"start": first, "end": last}],
                "label": section.label, "viewing_direction": section.viewing_direction,
                "layer": section.layer, "text_height": section.text_height}
    for key, value in operation.parameters.items():
        if key == "label" and value in (label, f"{label}-{label}"):
            continue
        if key not in expected or value != expected[key]:
            raise ValueError(f"操作 {operation.id} 的 {key} 与剖视图 {target} 的自动剖切符号不一致，请统一在 section 定义。")
    if operation.outputs:
        raise ValueError(f"操作 {operation.id} 重复声明剖切符号输出，请使用视图 {target} 的自动输出。")
    return True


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
        # Both ends need clearance from the profile, including reversed cuts.
        other = second if index == 1 else first
        outward = [(a-b)/math.dist(first,second) for a,b in zip(endpoint,other)]
        reach = section.text_height * (1 + len(label)/2)
        label_point = [endpoint[i] + outward[i]*reach + direction[i]*section.text_height*0.6
                       for i in (0, 1)]
        calls.append(("text_create", {"content": label,
                                      "insertion_point": _transform_point(label_point, parent_view),
                                      "height": _transform_length(section.text_height, parent_view), "alignment": "center",
                                      "layer": section.layer, "style": "ENGINEER_CN"}))
        outputs.append(f"{view.id}.label_{index}")
    return calls, outputs


def _feature_call(feature: PlanFeature, view=None, features=None):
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
        bulges = geometry.get("bulges")
        if geometry.get("circular_reliefs"):
            reliefs = []
            for item in geometry["circular_reliefs"]:
                circle = (features or {}).get(item["circle"])
                if circle is None or circle.kind.casefold() not in _CIRCLE_FEATURE_KINDS or circle.view != feature.view:
                    raise ValueError(f"特征 {feature.id} 的圆形避让必须引用同一视图的圆：{item['circle']}。")
                center = circle.geometry.get("center") or circle.geometry["points"][0]
                reliefs.append((item.get("segment"), center, circle.geometry["radius"] + item.get("clearance", 0),
                                item.get("side", "inside")))
            try:
                points, bulges = cut_circular_reliefs(points, closed, bulges, reliefs)
            except ValueError as exc:
                raise ValueError(f"特征 {feature.id}：{exc}") from exc
        arguments = {"vertices": [_transform_point(point, view) for point in points], "closed": closed, "layer": layer}
        if bulges is not None:
            arguments["bulges"] = bulges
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
    groups = pattern_members(feature_by_id.values())
    for ref in _reference_list(operation.inputs.get("feature_refs")):
        for key in groups.get(ref, [ref]):
            member = feature_by_id[key]
            if member.kind.casefold() == "feature_group":
                raise ValueError(f"板件操作 {operation.id} 引用的阵列 {ref} 没有二维实体。")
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
    axis = view.edge_span_axis
    def frame(point):
        return [point[axis], point[1 - axis]]

    edges = [(frame(a), frame(b)) for a, b in _orthogonal_profile_edges(outline)]

    xs = sorted({a[0] for a, _ in edges})
    horizontal_edges = [(min(a[0], b[0]), max(a[0], b[0]), a[1])
                        for a, b in edges if a[1] == b[1]]
    exposed_edges = []
    for left, right in zip(xs, xs[1:]):
        midpoint = (left + right) / 2
        exposed = max if view.edge_direction in {"top", "right"} else min
        visible_y = exposed((y for start, end, y in horizontal_edges if start < midpoint < end), default=None)
        if visible_y is None:
            raise ValueError(f"板件边视操作 {operation.id} 的轮廓在 {'XY'[axis]} 方向不连续。")
        exposed_edges.append(visible_y)
    left, right = xs[0], xs[-1]
    steps = [x for x, a, b in zip(xs[1:-1], exposed_edges, exposed_edges[1:]) if a != b]
    visible_xs = {left, right, *steps}
    hidden_xs = set()
    for member in _plate_openings(operation, outline, feature_by_id):
        if member.kind.casefold() in _CIRCLE_FEATURE_KINDS:
            center = member.geometry.get("center") or member.geometry["points"][0]
            radius = member.geometry["radius"]
            limits = [center[axis] - radius, center[axis] + radius]
        else:
            _closed_profile_points(member)
            _, profile, _ = _feature_call(member, features=feature_by_id)
            xs_opening = [point[axis] for point in profile_extrema(profile)]
            limits = [min(xs_opening), max(xs_opening)]
        if not left < limits[0] < limits[1] < right:
            raise ValueError(f"板件边视操作 {operation.id} 的开孔 {member.id} 超出板轮廓。")
        hidden_xs.update(limits)

    corners = [[left, 0], [right, 0], [right, thickness], [left, thickness]]
    calls = [("draw_polyline", {"vertices": [_transform_point(frame(point), view) for point in corners],
                                "closed": True, "layer": layer})]
    outputs = [primary_geometry_output(operation)]
    for label, positions, line_layer in (("step", steps, layer), ("hidden", sorted(hidden_xs - visible_xs), hidden_layer)):
        for index, x in enumerate(positions, 1):
            calls.append(("draw_line", {"start": _transform_point(frame([x, 0]), view),
                                        "end": _transform_point(frame([x, thickness]), view), "layer": line_layer}))
            outputs.append(f"{operation.id}.{label}_{index}")
    if operation.outputs and len(operation.outputs) != len(outputs):
        raise ValueError(f"板件边视操作 {operation.id} 的 outputs 数量必须与生成实体数一致。")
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


def _hole_dimension_call(operation, view, feature_by_id, cuts=()):
    if len(operation.outputs) > 1:
        raise ValueError(f"关联尺寸操作 {operation.id} 最多声明一个 output。")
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
        # AutoCAD projects diametric text onto the chord. Align it with the
        # requested anchor in local view coordinates before applying the view transform.
        anchor = parameters.get("text_position")
        if anchor is not None and not _finite_point(anchor):
            raise ValueError(f"尺寸操作 {operation.id} 的 text_position 需要有限坐标点。")
        distance = math.dist(center, anchor) if anchor is not None else 0
        if distance > 1e-7:
            dx, dy = ((a - c) / distance * radius for a, c in zip(anchor, center))
            points = [[x + dx, y + dy], [x - dx, y - dy]]
        elif any(
                abs(a[1] - y) < 1e-7 and abs(b[1] - y) < 1e-7
                and min(a[0], b[0]) <= x <= max(a[0], b[0]) for a, b in cuts):
            offset = radius / math.sqrt(2)
            points = [[x - offset, y + offset], [x + offset, y - offset]]
        else:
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
    if view and view.scale != 1:
        arguments["measurement_scale"] = 1 / view.scale
    if "text_position" in parameters:
        arguments["text_position"] = _transform_point(parameters["text_position"], view)
    return "dimension_create", arguments


def _execution_features(plan):
    # Preserve symbolic references in the plan and resolve from the latest parent on each compile.
    features = {f.id: f for f in plan.features}
    for feature in plan.features:
        if feature.kind.casefold() in _CIRCLE_FEATURE_KINDS and "radius_from" in feature.geometry:
            geometry = dict(feature.geometry)
            geometry["radius"] = features[geometry.pop("radius_from")].geometry["radius"]
            features[feature.id] = feature.model_copy(update={"geometry": geometry})
    return features


def resolve_view_layout(plan: CadPlanV2, sheet_area=None, *, footprints=None, clearance=None, section_below=False):
    views = {view.id: view for view in plan.views if view.coordinate_space == "view"}
    if not views or (len(views) < 2 and not sheet_area):
        return plan
    if footprints is None and all(view.origin is not None or (not sheet_area and view.origin_point is not None)
                                  for view in views.values()):
        return plan
    features = _execution_features(plan)
    local_views = {key: view.model_copy(update={"origin": [0, 0]}) for key, view in views.items()}
    geometry = {key: [] for key in views}
    for feature in features.values():
        if feature.view in views and feature.kind.casefold() not in {"reference", "hole_projection", "feature_group", "region"}:
            name, args, _ = _feature_call(feature, local_views[feature.view], features)
            geometry[feature.view].append((name, args))
    operations = {operation.id: operation for operation in [*plan.operations, *plan.annotations]}
    projections = {}
    for op in operations.values():
        target = local_views.get(op.view_id)
        if target is None:
            continue
        kind = op.kind.casefold()
        if kind == "plate_edge_view":
            calls, _ = _plate_edge_calls(op, target, features)
            geometry[target.id].extend(calls)
            projections[target.id] = target.parent_view_id
        elif kind == "plate_section_view":
            calls, _, _ = _plate_section_calls(op, target, operations[op.inputs["source"]], features, False)
            geometry[target.id].extend(calls)
    bounds = {key: geometry_bounds(calls) for key, calls in geometry.items()}
    unsupported = [key for key, box in bounds.items()
                   if box is None or any(name == "component_insert" for name, _ in geometry[key])]
    if unsupported:
        raise ValueError(f"视图自动布局缺少可计算的边界：{', '.join(unsupported)}。请指定视图 origin。")
    origins = place_view_origins(views, footprints or bounds, projections,
                                 sheet_area=sheet_area, clearance=clearance, section_below=section_below)
    for child, parent in projections.items():
        axis = views[child].edge_span_axis
        if origins[child][axis] != origins[parent][axis]:
            raise ValueError(f"板件边视 {child} 无法与父视图 {parent} 共用 {'XY'[axis]} 原点。")
    resolved = []
    for view in plan.views:
        if view.id in origins and view.origin is None:
            point = origins[view.id]
            if not _finite_point(point):
                raise ValueError(f"自动布局的视图 {view.id} 超出图纸坐标范围。")
            view = view.model_copy()
            view._layout_origin = point
        resolved.append(view)
    return plan.model_copy(update={"views": resolved})


def compile_plan(plan: CadPlanV2, *, auto_leaders=False):
    """Compile the first operation slice while preserving logical references."""
    coordinates = plan.coordinate_system
    if (coordinates.model_origin != [0, 0] or coordinates.view_origin != [0, 0]
            or coordinates.sheet_origin != [0, 0]
            or coordinates.model_axes or coordinates.view_axes or coordinates.sheet_axes):
        raise ValueError("当前执行器只支持默认 WCS/图纸坐标，非默认 coordinate_system 尚未接入变换编译。")
    plan = resolve_view_layout(plan)
    calls = []
    call_outputs = []
    runtime_operations = []
    leader_outputs = []
    section_requirements = []
    section_hatches = []
    placement_requirements = []
    component_outputs = {}
    region_facts = {}
    feature_by_id = _execution_features(plan)
    patterns = pattern_members(plan.features)
    projected_outputs = {}

    views = {view.id: view for view in plan.views}
    for feature in feature_by_id.values():
        if feature.kind.casefold() == "region":
            region_facts[feature.id] = {"vertices": [
                _transform_point(point, views.get(feature.view)) for point in feature.geometry["points"]], "closed": True}
            continue
        if feature.kind.casefold() in {"reference", "hole_projection", "feature_group"}:
            continue
        name, arguments, output = _feature_call(feature, views.get(feature.view), feature_by_id)
        add_resource_options(name, arguments, hatch=feature.geometry.get("hatch_pattern"),
                             style=feature.geometry.get("line_style"))
        calls.append((name, arguments))
        call_outputs.append(output)

    feature_geometry = {**compiled_geometry(calls, call_outputs), **region_facts}
    output_views = {feature.id: feature.view for feature in plan.features}
    for view in plan.views:
        if view.kind.casefold() not in {"section", "partial_section"}:
            continue
        parent_view = views[view.parent_view_id]
        section_calls, section_outputs = _section_mark_calls(view, parent_view)
        calls.extend(section_calls)
        call_outputs.extend(section_outputs)
        output_views.update({output: parent_view.id for output in section_outputs})
        projected_outputs[f"section_mark:{view.id}"] = (
            parent_view.id, [key for key, (name, _) in zip(section_outputs, section_calls) if name == "draw_line"])

    operations = _ordered_operations([*plan.operations, *plan.annotations])
    dimension_placements = {}
    operation_by_id = {operation.id: operation for operation in operations}
    labeled_views = _labeled_view_ids(operations, views)
    include_labels = "view_labels" not in _as_list(plan.presentation.get("omit_annotations"))
    for operation in operations:
        kind = operation.kind.casefold()
        parameters = dict(operation.parameters)
        view = views.get(operation.view_id)
        first_output = len(call_outputs)
        if kind == "plate_edge_view":
            edge_calls, edge_outputs = _plate_edge_calls(operation, view, feature_by_id)
            calls.extend(edge_calls)
            call_outputs.extend(edge_outputs)
            feature_geometry.update(compiled_geometry(edge_calls, edge_outputs))
            projected_outputs[f"projection:{operation.id}"] = (operation.view_id, edge_outputs)
        elif kind == "plate_section_view":
            source = operation_by_id[operation.inputs["source"]]
            section_calls, section_outputs, hatches = _plate_section_calls(
                operation, view, source, feature_by_id, include_labels and view.id not in labeled_views,
            )
            calls.extend(section_calls)
            call_outputs.extend(section_outputs)
            runtime_operations.extend(hatches)
            projected_outputs[f"section_profile:{operation.id}"] = (
                view.id, [key for key, (name, _) in zip(section_outputs, section_calls) if name == "draw_polyline"])
            section_hatches.append({
                "id": f"{operation.id}:hatches", "kind": "section_hatch_relation", "view": view.id,
                "expected": {"hatches": [{"target": item["outputs"][0], "boundary": item["boundary_refs"][0],
                                          "pattern": item["pattern"]} for item in hatches]},
                "severity": "error",
            })
            section_requirements.append(PlanRequirement(
                id=operation.id, kind="entity_exists", view=view.id,
                expected={"entity_type": "HATCH", "layer": view.section.layer, "minimum": len(hatches)},
            ))
        elif kind in _HOLE_DIMENSION_KINDS:
            cuts = (v.section.cutting_line for v in plan.views
                    if auto_leaders and v.section and v.parent_view_id == operation.view_id)
            calls.append(_hole_dimension_call(operation, view, feature_by_id, cuts))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
            if auto_leaders and kind == "hole_diameter_dimension":
                leader_outputs.append(call_outputs[-1])
        elif kind == "component_insert":
            point = parameters.get("position")
            positions = [_transform_point(point, view)] if point is not None else []
            for anchor in operation.inputs.get("anchors") or []:
                feature, _ = parse_anchor(anchor)
                if feature not in feature_geometry or output_views.get(feature) != operation.view_id:
                    raise ValueError(f"组件操作 {operation.id} 的锚点 {anchor} 须引用同一视图中已有的几何。")
                positions.append(anchor_point(anchor, feature_geometry))
            if operation.outputs and len(operation.outputs) != len(positions):
                raise ValueError(f"组件操作 {operation.id} 的 outputs 数量须与插入位置一致。")
            for position in positions:
                calls.append(("component_insert", {"component_id": parameters["component_id"],
                    "position": position, "layer": parameters.get("layer", "COMPONENTS"),
                    "scale": _transform_length(parameters.get("scale", 1), view), "angle": parameters.get("angle", 0)}))
            outputs = operation.outputs or ([operation.id] if point is not None else
                                             [f"{operation.id}.{i}" for i in range(1, len(positions) + 1)])
            call_outputs.extend(outputs)
            component_outputs[operation.id] = outputs
            if region := operation.inputs.get("region"):
                boundary = feature_geometry.get(region, {})
                if (output_views.get(region) != operation.view_id
                        or not ("radius" in boundary or boundary.get("closed"))):
                    raise ValueError(f"组件操作 {operation.id} 的区域 {region} 须引用同一视图的设计区域或闭合轮廓。")
                placement_requirements.extend(containment_requirement(output, "insertion_point", region, operation.view_id)
                                              for output in outputs)
        elif kind == "anchored_dimension":
            if len(operation.outputs) > 1:
                raise ValueError(f"关联尺寸操作 {operation.id} 最多只能声明一个 output。")
            anchors = operation.inputs["anchors"]
            for anchor in anchors:
                feature, _ = parse_anchor(anchor)
                if feature not in feature_geometry or output_views.get(feature) != operation.view_id:
                    raise ValueError(f"操作 {operation.id} 的测量点 {anchor} 必须引用同一视图中已有的几何。")
            first, second = (anchor_point(anchor, feature_geometry) for anchor in anchors)
            axis = parameters.get("axis") or _orthogonal_dimension_axis(first, second)
            if axis is None:
                raise ValueError(f"尺寸操作 {operation.id} 的测量点不能唯一确定方向，请指定 axis（x、y 或 aligned）。")
            if not linear_distance(first, second, axis):
                raise ValueError(f"尺寸操作 {operation.id} 的两个测量点在标注方向上重合。")
            placement = parameters.get("position")
            if placement and placement != "auto":
                dimension_placements[len(calls)] = "fixed" if _finite_point(placement) else placement
            if _finite_point(placement):
                position = _transform_point(placement, view)
            else:
                side = placement if placement != "auto" else None
                layout_axis = axis
                if side:
                    if axis == "aligned":
                        layout_axis = _orthogonal_dimension_axis(first, second)
                    sides = {"x": ("top", "bottom"), "y": ("left", "right")}
                    if side not in sides.get(layout_axis, ()):
                        raise ValueError(f"尺寸操作 {operation.id} 的 position={side} 与测量方向 {axis} 不匹配，"
                                         "请使用该方向的侧边、auto 或二维坐标。")
                bounds = geometry_bounds(call for call, output in zip(calls, call_outputs)
                                         if output_views.get(output) == operation.view_id)
                position = _dimension_position(first, second, layout_axis, bounds, side)
            arguments = {"kind": "aligned" if axis == "aligned" else "rotated",
                         "points": [first, second, position],
                         "layer": parameters.get("layer", "DIM")}
            if "diameter_source" in operation.inputs:
                arguments["diameter_prefix"] = True
            if axis != "aligned":
                arguments["rotation"] = 0 if axis == "x" else math.pi / 2
            if view and view.scale != 1:
                arguments["measurement_scale"] = 1 / view.scale
            if "text_position" in parameters:
                arguments["text_position"] = _transform_point(parameters["text_position"], view)
            calls.append(("dimension_create", arguments))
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
            if "text_position" in parameters:
                arguments["text_position"] = _transform_point(parameters["text_position"], view)
            if annotation_kind == "rotated":
                rotation = parameters.get("rotation", 0)
                if not _finite_point([rotation, 0]):
                    raise ValueError(f"尺寸操作 {operation.id} 的 rotation 无效。")
                arguments["rotation"] = rotation
            if annotation_kind != "angular" and view and view.scale != 1:
                arguments["measurement_scale"] = 1 / view.scale
            calls.append(("dimension_create", arguments))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"text", "view_label", "technical_note", "title_block"}:
            if len(operation.outputs) > 1:
                raise ValueError(f"文字操作 {operation.id} 最多只能声明一个 output。")
            if kind == "view_label" and view is not None:
                height = parameters.setdefault("height", 3.5)
                if "insertion_point" not in parameters:
                    scoped = [call for call, output in zip(calls, call_outputs) if output_views.get(output) == view.id]
                    origin = view.origin_point or [0, 0]
                    bounds = geometry_bounds(scoped) or [origin[0], origin[1], origin[0], origin[1]]
                    parameters["insertion_point"] = [(bounds[0] / 2 + bounds[2] / 2 - origin[0]) / view.scale,
                                                     (bounds[1] - origin[1]) / view.scale - 3 * height]
            required = {"content", "insertion_point", "height"} - parameters.keys()
            if required:
                raise ValueError(f"文字操作 {operation.id} 缺少：{', '.join(sorted(required))}。")
            if anchors := operation.inputs.get("angle_anchors"):
                refs = [parse_anchor(anchor)[0] for anchor in anchors]
                if any(ref not in feature_geometry for ref in refs) or output_views.get(refs[0]) != output_views.get(refs[1]):
                    raise ValueError(f"文字操作 {operation.id} 的测角点须引用同一视图内已编译的几何。")
                angle = segment_angle(anchors, feature_geometry)
                parameters["content"] = parameters["content"].replace("{angle}", f"{angle:.2f}°")
            parameters["insertion_point"] = _transform_point(parameters["insertion_point"], view)
            parameters["height"] = _transform_length(parameters["height"], view)
            if kind in _ANNOTATION_LAYER_BY_KIND and parameters.get("layer") is None:
                parameters["layer"] = _ANNOTATION_LAYER_BY_KIND[kind]
            calls.append(("text_create", parameters))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"centerline", "center_line"}:
            refs = _reference_list(operation.inputs.get("feature_refs", []))
            refs = list(dict.fromkeys(key for ref in refs for key in patterns.get(ref, [ref])))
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
                    raise ValueError(f"中心线操作 {operation.id} 生成 {len(generated_outputs)} 条线段，收到 {len(operation.outputs)} 个 outputs。请省略 outputs 或为每条线段提供一个 ID。")
                call_outputs.extend(operation.outputs or generated_outputs)
                output_views.update(dict.fromkeys(call_outputs[first_output:], operation.view_id))
                continue
            overhang = parameters.get("overhang")
            if "overhang" in parameters and ("extension" in parameters or type(overhang) not in (int, float)
                                              or not math.isfinite(overhang) or overhang < 0):
                raise ValueError("中心线 overhang 是单端伸出长度，须非负且不能与倍率 extension 同用。")
            extension = parameters.get("extension", 1.2) if overhang is None else 1
            if refs and (not isinstance(extension, (int, float)) or not math.isfinite(extension) or extension <= 0):
                raise ValueError(f"中心线操作 {operation.id} 的 extension 必须是正有限数。")
            layer = parameters.get("layer", "CENTER")
            for ref in refs:
                feature = feature_by_id.get(ref)
                if feature and feature.properties.get("role") == "obround_slot":
                    _closed_profile_points(feature)
                    _, profile, _ = _feature_call(feature, features=feature_by_id)
                    extents = [(min(values), max(values)) for values in zip(*profile_extrema(profile))]
                    axis = max(range(2), key=lambda i: extents[i][1] - extents[i][0])
                    center = [(low + high) / 2 for low, high in extents]
                    half = (extents[axis][1] - extents[axis][0]) * extension / 2 + (overhang or 0)
                    start, end = center.copy(), center.copy()
                    start[axis] -= half
                    end[axis] += half
                    calls.append(("draw_line", {"start": _transform_point(start, view), "end": _transform_point(end, view), "layer": layer}))
                    generated_outputs.append(f"{operation.id}.{ref}.{'xy'[axis]}")
                    continue
                if not feature or feature.kind.casefold() not in {"circle", "cylindrical_bore", "hole", "shaft"}:
                    raise ValueError(f"中心线操作 {operation.id} 需要圆孔或圆头槽，无法解析成员 {ref}。")
                center = feature.geometry.get("center")
                radius = feature.geometry.get("radius")
                if not _finite_point(center) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
                    raise ValueError(f"中心线操作 {operation.id} 引用的圆形特征几何无效。")
                center = _transform_point(center, view)
                radius = _transform_length(radius * extension + (overhang or 0), view)
                calls.extend([( "draw_line", {"start": [center[0] - radius, center[1]], "end": [center[0] + radius, center[1]], "layer": layer}),
                              ("draw_line", {"start": [center[0], center[1] - radius], "end": [center[0], center[1] + radius], "layer": layer})])
                generated_outputs.extend([f"{operation.id}.{ref}.x", f"{operation.id}.{ref}.y"])
            if operation.outputs and len(operation.outputs) != len(generated_outputs):
                raise ValueError(f"中心线操作 {operation.id} 生成 {len(generated_outputs)} 条轴线，收到 {len(operation.outputs)} 个 outputs。请省略 outputs 或为每条轴线提供一个 ID。")
            call_outputs.extend(operation.outputs or generated_outputs)
        elif kind in {"hidden_line", "hidden_lines", "section_mark"}:
            if kind == "section_mark" and _matches_section_mark(operation, views):
                continue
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
            shapes = [feature_geometry.get(boundary, {}) for boundary in boundaries]
            closed = all(shape.get("closed") or "radius" in shape for shape in shapes)
            separate = parameters.get("separate_outer_loops", closed)
            if separate and not closed:
                raise ValueError(f"填充操作 {operation.id} 的每个独立外环必须是闭合轮廓。")
            groups = [[boundary] for boundary in boundaries] if separate else [boundaries]
            primary = (operation.outputs or [operation.id])[0]
            pattern = parameters.get("pattern", "ANSI31")
            hatches = []
            for index, group in enumerate(groups):
                output = primary if index == 0 else f"{primary}.loop_{index + 1}"
                runtime_operations.append({
                    "id": operation.id if index == 0 else output, "kind": "hatch",
                    "boundary_refs": group, "view": operation.view_id, "pattern": pattern,
                    "layer": parameters.get("layer", "SECTION"), "outputs": [output],
                })
                shape = feature_geometry.get(group[0], {})
                if len(group) == 1 and shape.get("closed") and not any(shape.get("bulges", [])):
                    hatches.append({"target": output, "boundary": group[0], "pattern": pattern})
            if hatches:
                section_hatches.append({
                    "id": f"{operation.id}:hatches", "kind": "section_hatch_relation", "view": operation.view_id,
                    "expected": {"hatches": hatches}, "severity": "error",
                })
        elif kind == "feature_group":
            if not operation.inputs.get("features"):
                raise ValueError(f"特征组操作 {operation.id} 必须提供 features。")
        else:
            raise ValueError(f"暂不支持的 v2 操作类型：{operation.kind}。")
        output_views.update(dict.fromkeys(call_outputs[first_output:], operation.view_id))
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
        if item.kind in DECLARED_RELATIONS or item.kind in SPATIAL_RULES:
            continue
        requirement = item.model_dump(mode="json")
        expected = requirement["expected"]
        if requirement["kind"] == "dimension" and "value" not in expected and "diameter" in expected:
            expected["value"] = expected["diameter"]
        requirements.append(requirement)
    requirements.extend(section_hatches)
    for runtime_operation in runtime_operations:
        output_views.update({output: runtime_operation.get("view")
                             for output in runtime_operation["outputs"]})
    compiled_ids = [*call_outputs, *(output for op in runtime_operations for output in op["outputs"])]
    drawn = set(compiled_ids)
    if len(drawn) != len(compiled_ids):
        raise ValueError("绘图输出 ID 重复，请检查操作与图元的命名。")
    for rule in requirements:
        if rule["kind"] in {"entity_exists", "dimension", "text"} and rule.get("target"):
            target = rule["target"]
            if target not in drawn:
                raise ValueError(f"验收规则 {rule['id']} 的 target {target} 必须指向实际绘图输出。")
            if rule.get("view") and output_views.get(target) != rule["view"]:
                raise ValueError(f"验收规则 {rule['id']} 的 {target} 不属于视图 {rule['view']}。")
    return {"calls": calls, "call_outputs": call_outputs, "runtime_operations": runtime_operations,
            "dimension_placements": dimension_placements,
            "leader_outputs": leader_outputs,
            "call_views": [output_views.get(output) for output in call_outputs],
            "view_outputs": {view.id: [output for output, owner in output_views.items()
                                       if owner == view.id and output in drawn]
                             for view in plan.views},
            "requirements": requirements, "stages": stages,
            "region_facts": region_facts, "placement_requirements": placement_requirements,
            "component_outputs": component_outputs, "pattern_members": patterns, "projected_outputs": projected_outputs}


def complete_plate_annotations(plan, include_title_block):
    projection = next((op for op in plan.operations if op.kind.casefold() == "plate_edge_view"), None)
    if projection is None:
        return plan
    views = {view.id: view for view in plan.views}
    top = views[projection.inputs["view"]]
    front = views[top.parent_view_id]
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
    span = top.edge_span_axis
    start, end = (bottom, upper) if span else (left, right)
    existing = [*plan.operations, *plan.annotations]
    text_operations = [op for op in existing if op.kind.casefold() in _TEXT_KINDS]
    existing_ids = {item.id for item in [*plan.features, *plan.views, *existing]}
    existing_ids.update(output for op in existing for output in op.outputs)
    added = []

    def add(label, kind, view_id, *, inputs=None, depends_on=None, **parameters):
        item_id = f"default_{label}"
        suffix = 2
        while item_id in existing_ids:
            item_id = f"default_{label}_{suffix}"
            suffix += 1
        existing_ids.add(item_id)
        added.append(PlanAnnotation(id=item_id, kind=kind, inputs={"view": view_id, **(inputs or {})},
                                    depends_on=depends_on or [], parameters=parameters))

    if "dimensions" not in omitted and front.scale == 1:
        by_feature = {feature.id: feature for feature in plan.features}
        _, source_profile, _ = _feature_call(source, features=by_feature)
        thickness = projection.parameters["thickness"]
        edge_id = primary_geometry_output(projection)
        corners = [[start, 0], [end, 0], [end, thickness], [start, thickness]]
        if span:
            corners = [[y, x] for x, y in corners]
        local_outline = {source.id: source_profile, edge_id: {"vertices": corners, "closed": True}}

        def has_span(view_id, outline_id, axis, low, high):
            for op in existing:
                kind = op.kind.casefold()
                if op.view_id != view_id:
                    continue
                if kind == "anchored_dimension":
                    anchors = op.inputs["anchors"]
                    if all(parse_anchor(ref)[0] == outline_id for ref in anchors):
                        a, b = (anchor_point(ref, local_outline) for ref in anchors)
                        measured_axis = op.parameters.get("axis") or _orthogonal_dimension_axis(a, b)
                        if measured_axis == "xy"[axis] and sorted((a[axis], b[axis])) == [low, high]:
                            return True
                    continue
                if kind not in _DIMENSION_KINDS:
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

        if right > left and not has_span(front.id, source.id, 0, left, right):
            ends = [min((point for point in points if point[0] == x), key=lambda point: point[1])
                    for x in (left, right)]
            add("overall_width", "rotated_dimension", front.id, points=[*ends, [midpoint, bottom - offset]],
                rotation=0, layer="DIM")
        if upper > bottom and not has_span(front.id, source.id, 1, bottom, upper):
            ends = [min((point for point in points if point[1] == y), key=lambda point: point[0])
                    for y in (bottom, upper)]
            add("overall_height", "rotated_dimension", front.id,
                points=[*ends, [left - offset, (bottom + upper) / 2]], rotation=math.pi / 2, layer="DIM")
        if top.scale == 1 and not has_span(top.id, edge_id, 1 - span, 0, thickness):
            add("thickness", "anchored_dimension", top.id,
                inputs={"anchors": [f"{edge_id}:vertex.1", f"{edge_id}:vertex.2"]},
                axis="xy"[1 - span], position=[thickness / 2, end + offset] if span else [end + offset, thickness / 2], layer="DIM")

    if "view_labels" not in omitted:
        labeled_views = _labeled_view_ids(text_operations, views)
        edge_caption = ([projection.parameters["thickness"] / 2, start - 10] if span
                        else [midpoint, projection.parameters["thickness"] + 10])
        for view, point in ((front, [midpoint, bottom - offset - 14]), (top, edge_caption)):
            if view.name and view.id not in labeled_views:
                add("caption", "view_label", view.id, content=view.name, insertion_point=point,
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
