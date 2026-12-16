"""Evaluate the same geometric acceptance rule on compiled calls and saved DWG entities."""

import math
import re


DRAWING_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,99}")
LINEAR_AXES = ("aligned", "x", "y")
EXTREMA = {"min_x": (0, -1), "max_x": (0, 1), "min_y": (1, -1), "max_y": (1, 1)}
DECLARED_RELATIONS = frozenset({"linear_dimension_relation", "feature_presence_relation", "feature_count",
                               "feature_geometry", "feature_diameter", "feature_dimension"})
FEATURE_ENTITY_TYPES = ("line", "polyline", "circle")


def parse_anchor(reference):
    feature, _, point = reference.partition(":") if isinstance(reference, str) else ("", "", "")
    if not DRAWING_ID.fullmatch(feature) or not re.fullmatch(r"center|bounds_center|insertion_point|start|end|vertex\.[0-9]{1,6}|(?:min|max)_[xy]", point):
        raise ValueError(f"测量点 {reference} 应引用圆心、线端、顶点、包络中点、轮廓极值或图块插入点，例如 fitting:insertion_point。")
    return feature, point


def anchor_point(reference, facts):
    feature, point = parse_anchor(reference)
    item = facts.get(feature, {})
    if point.startswith("vertex."):
        vertices = item.get("vertices", [])
        index = int(point[7:])
        value = vertices[index] if index < len(vertices) else None
    elif point == "bounds_center":
        if "radius" in item and "center" in item:
            value = item["center"]
        else:
            points = [item["start"], item["end"]] if "start" in item and "end" in item else profile_extrema(item)
            value = [(min(axis) + max(axis)) / 2 for axis in zip(*points)] if points else None
    elif point in EXTREMA:
        axis, direction = EXTREMA[point]
        if "center" in item and "radius" in item:
            value = list(item["center"])
            value[axis] += direction * item["radius"]
        else:
            candidates = profile_extrema(item)
            if "start" in item and "end" in item:
                candidates = [item["start"], item["end"]]
            # For a flat extreme, choose the positive end along the other axis.
            value = max(candidates, key=lambda p: (direction * p[axis], p[1 - axis]), default=None)
    elif point in {"start", "end"} and item.get("vertices") and not item.get("closed"):
        value = item["vertices"][0 if point == "start" else -1]
    else:
        value = item.get(point)
    if value is None:
        raise ValueError(f"找不到测量点 {reference}，请核对实体类型及顶点序号。")
    return value


def linear_distance(first, second, axis):
    if axis == "aligned":
        return math.dist(first, second)
    index = LINEAR_AXES.index(axis) - 1
    return abs(second[index] - first[index])


def linear_axis(rotation):
    if math.isclose(math.sin(rotation), 0, abs_tol=1e-7):
        return "x"
    if math.isclose(math.cos(rotation), 0, abs_tol=1e-7):
        return "y"
    return None


def arc_parameters(first, second, bulge):
    ax, ay = first
    bx, by = second
    offset = (1 - bulge * bulge) / (4 * bulge)
    cx, cy = (ax + bx) / 2 - (by - ay) * offset, (ay + by) / 2 + (bx - ax) * offset
    return cx, cy, math.hypot(ax - cx, ay - cy), math.atan2(ay - cy, ax - cx), 4 * math.atan(bulge)


def profile_segments(vertices, closed, bulges):
    ends = vertices[1:] + (vertices[:1] if closed else [])
    return zip(vertices, ends, bulges or [0] * len(ends))


def arc_candidates(first, second, bulge, angles, toward=None):
    cx, cy, radius, start, sweep = arc_parameters(first, second, bulge)
    if toward is not None:
        angles = (math.atan2(toward[1] - cy, toward[0] - cx),)
    sign = 1 if sweep > 0 else -1
    return [(cx + radius * math.cos(angle), cy + radius * math.sin(angle)) for angle in angles
            if (sign * (angle - start)) % math.tau <= abs(sweep) + 1e-12]


def profile_extrema(item):
    vertices = item.get("vertices", [])
    points = list(vertices)
    for first, second, bulge in profile_segments(vertices, item.get("closed", True), item.get("bulges")):
        if bulge:
            points.extend(arc_candidates(first, second, bulge, (0, math.pi / 2, math.pi, -math.pi / 2)))
    return points


def _relief_chord(segment, center, radius):
    """A valid cut needs two distinct intersections strictly inside one straight edge."""
    a, b, bulge = segment
    length = math.dist(a, b)
    if bulge or not length:
        return None
    dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    cx, cy = center[0] - a[0], center[1] - a[1]
    along = cx * dx + cy * dy
    offset = abs(dx * cy - dy * cx)
    if offset >= radius:
        return None
    half = math.sqrt((radius - offset) * (radius + offset))
    enter, leave = along - half, along + half
    if not 0 < enter < leave < length:
        return None
    first = [a[0] + enter * dx, a[1] + enter * dy]
    second = [a[0] + leave * dx, a[1] + leave * dy]
    return enter, leave, first, second


def cut_circular_reliefs(vertices, closed, bulges, reliefs):
    """Replace chord intervals by the selected side of each intersecting circle."""
    segments = list(profile_segments(vertices, closed, bulges))
    orientation = math.fsum(a[0] * b[1] - a[1] * b[0] for a, b, _ in segments) if closed else 0
    cuts = {}
    for index, center, radius, side in reliefs:
        candidates = {i: chord for i, segment in enumerate(segments)
                      if (chord := _relief_chord(segment, center, radius)) is not None}
        label = f"避让圆（圆心 {center}，半径 {radius:g}）"
        if not candidates:
            raise ValueError(f"{label} 找不到两个交点均在线段内部的直边。请核对原轮廓、圆心和间隙。")
        if index is None and len(candidates) == 1:
            index = next(iter(candidates))
        if index not in candidates:
            issue = "有多条可用直边" if index is None else f"第 {index} 段不可用"
            raise ValueError(f"{label} {issue}，请给出原轮廓的 segment，候选为 {list(candidates)}。")
        enter, leave, first, second = candidates[index]
        if side == "inside":
            if not orientation:
                raise ValueError("inside 需要有明确环绕方向的闭合轮廓。")
            side = "left" if orientation > 0 else "right"
        sign = 1 if side == "right" else -1
        start, end = (math.atan2(y - center[1], x - center[0]) for x, y in (first, second))
        sweep = (sign * (end - start)) % math.tau
        cuts.setdefault(index, []).append((enter, leave, first, second, sign * math.tan(sweep / 4)))
    points, curves = [vertices[0]], []
    for index, (_, endpoint, bulge) in enumerate(segments):
        previous = 0
        for enter, leave, first, second, curve in sorted(cuts.get(index, [])):
            if enter <= previous:
                raise ValueError(f"第 {index} 段上的避让范围相交或相接。")
            points.extend((first, second))
            curves.extend((0, curve))
            previous = leave
        points.append(endpoint)
        curves.append(bulge)
    return (points[:-1] if closed else points), curves


def rounded_rectangle_geometry(origin, width, height, radius):
    diameter = 2 * radius
    if not 0 < diameter <= min(width, height):
        raise ValueError("圆角半径必须为正，且不能大于短边的一半。")
    x, y = origin
    right, top = x + width, y + height
    quarter_arc = math.tan(math.pi / 8)
    if diameter == width == height:
        return [[x + radius, y], [right, y + radius], [x + radius, top], [x, y + radius]], [quarter_arc] * 4
    if diameter == height:
        return [[x + radius, y], [right - radius, y], [right - radius, top], [x + radius, top]], [0, 1, 0, 1]
    if diameter == width:
        return [[right, y + radius], [right, top - radius], [x, top - radius], [x, y + radius]], [0, 1, 0, 1]
    vertices = [[x + radius, y], [right - radius, y], [right, y + radius], [right, top - radius],
                [right - radius, top], [x + radius, top], [x, top - radius], [x, y + radius]]
    return vertices, [0, quarter_arc] * 4


def rectangular_vertices(points):
    if len(points) == 5 and points[0] == points[-1]:
        points = points[:-1]
    if len(points) != 4 or any(len(point) != 2 for point in points):
        return False
    return (len({tuple(point) for point in points}) == 4
            and len({point[0] for point in points}) == len({point[1] for point in points}) == 2
            and all((a[0] == b[0]) != (a[1] == b[1]) for a, b in zip(points, points[1:] + points[:1])))


def obround_profile(item):
    points = item.get("vertices", [])
    bulges = item.get("bulges") or []
    if not item.get("closed") or len(points) != 4 or len(bulges) != 4 or not rectangular_vertices(points):
        return None
    edges = list(profile_segments(points, True, bulges))
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b, _ in edges)
    caps = [i for i, (_, _, bulge) in enumerate(edges) if abs(bulge) > 1e-9]
    if len(caps) != 2 or caps[1] - caps[0] != 2 or not all(_same(bulges[i], math.copysign(1, area)) for i in caps):
        return None
    a, b, _ = edges[caps[0]]
    axis = 0 if _same(a[0], b[0]) else 1
    low, high = zip(*[(min(values), max(values)) for values in zip(*points)])
    width = high[1 - axis] - low[1 - axis]
    return {"axis": axis, "center": [(lo + hi) / 2 for lo, hi in zip(low, high)],
            "length": high[axis] - low[axis] + width, "width": width}


def _bounds(item):
    points = item.get("vertices", [])
    if item.get("closed", True) and not any(item.get("bulges", [])) and rectangular_vertices(points):
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)
    return None


def _rounded_dimensions(item, frame):
    if not item.get("closed", True):
        return []
    points = [_local(point, frame) for point in item.get("vertices", [])]
    if not points:
        return []
    xs, ys = zip(*points)
    left, bottom = min(xs), min(ys)
    width, height = max(xs) - left, max(ys) - bottom
    values = [left, bottom, width, height, 0]
    bulges = item.get("bulges", [])
    if len(points) != 8 or len(bulges) != len(points):
        return values
    for index, bulge in enumerate(bulges):
        if not bulge:
            continue
        chord = math.dist(points[index], points[(index + 1) % len(points)])
        radius = chord * (1 + bulge * bulge) / (4 * abs(bulge))
        if not 0 < 2 * radius < min(width, height):
            return values
        expected_points, expected_bulges = rounded_rectangle_geometry([left, bottom], width, height, radius)
        # Match native polyline segments regardless of starting vertex or winding.
        remaining = list(zip(points, points[1:] + points[:1], bulges))
        for start, end, expected in zip(expected_points, expected_points[1:] + expected_points[:1], expected_bulges):
            found = next((i for i, (a, b, actual) in enumerate(remaining)
                          if (_matches(start, a) and _matches(end, b) and _same(expected, actual))
                          or (_matches(start, b) and _matches(end, a) and _same(expected, -actual))), None)
            if found is None:
                return values
            remaining.pop(found)
        values[-1] = radius
        break
    return values


def rectangular_plate(points, bulges):
    """Recognize an exact rectangular envelope including tangent corner arcs."""
    dims = _rounded_dimensions({"vertices": points, "bulges": bulges or []}, _frame(None))
    if dims and (dims[-1] or (not any(bulges or []) and rectangular_vertices(points))):
        return dims


def _frame(view):
    if view is None or view.coordinate_space == "sheet":
        return {"origin": [0, 0], "scale": 1}
    return {"origin": view.origin_point or [0, 0], "scale": view.scale}


def _local(point, frame):
    return [(value - origin) / frame["scale"] for value, origin in zip(point, frame["origin"])]


def _same(left, right):
    return math.isclose(left, right, rel_tol=0, abs_tol=1e-6)


def _values_text(values):
    return ", ".join(f"{value:.9g}" for value in values)


def _point_text(point):
    return f"[{_values_text(point)}]"


def _matches(values, expected):
    return len(values) == len(expected) and all(_same(a, b) for a, b in zip(values, expected))


def _target_values(kind, item, frame):
    if kind == "rounded_profile":
        return _rounded_dimensions(item, frame)
    if kind == "hole_geometry" and "center" in item:
        return [*_local(item["center"], frame), 2 * item["radius"] / frame["scale"]]
    if kind in {"slot_geometry", "slot_projection", "plate_thickness"} and (bounds := _bounds(item)):
        left, bottom, right, top = bounds
        size = [(right - left) / frame["scale"], (top - bottom) / frame["scale"]]
        if kind == "plate_thickness":
            return [size[frame.get("thickness_axis", 1)]]
        return [*_local([left, bottom], frame), *size]
    if kind == "dimension_value" and "measurement" in item:
        return [item["measurement"]]
    return []


def _describe(kind, values):
    if kind == "hole_geometry":
        return f"圆心 {_point_text(values[:2])}，孔径 Ø{values[2]:.9g}"
    if kind == "slot_geometry":
        return f"左下角 {_point_text(values[:2])}，槽长宽 {values[2]:.9g}×{values[3]:.9g}"
    if kind == "rounded_profile":
        corners = f"四角 R{values[4]:.9g}" if values[4] else "未检出四个等半径相切圆角"
        return f"包络左下角 {_point_text(values[:2])}，外形 {values[2]:.9g}×{values[3]:.9g}，{corners}"
    if kind == "plate_thickness":
        return f"板厚 {values[0]:.9g}"
    if kind == "dimension_value":
        return f"尺寸测量值 {values[0]:.9g}"
    return f"左下角 {_point_text(values[:2])} 的槽与两条俯视隐藏边对齐"


def compiled_geometry(calls, outputs):
    facts = {}
    for (kind, args), output in zip(calls, outputs):
        if kind == "draw_circle":
            facts[output] = {"center": args["center"], "radius": args["radius"]}
        elif kind == "draw_polyline":
            facts[output] = {"vertices": args["vertices"], "bulges": args.get("bulges", []),
                             "closed": bool(args.get("closed")), "layer": args.get("layer")}
        elif kind == "draw_line":
            facts[output] = {"start": args["start"], "end": args["end"], "layer": args.get("layer")}
        elif kind == "component_insert":
            facts[output] = {"insertion_point": args["position"], "layer": args.get("layer")}
        elif kind == "dimension_create" and args["kind"] != "angular":
            first, second = args["points"][:2]
            if args["kind"] == "rotated":
                angle = args["rotation"]
                value = abs((second[0] - first[0]) * math.cos(angle) + (second[1] - first[1]) * math.sin(angle))
            else:
                value = math.dist(first, second)
            facts[output] = {"measurement": value * args.get("measurement_scale", 1)}
            if args.get("diameter_prefix"):
                facts[output]["diameter_prefix"] = True
            if args["kind"] == "diametric":
                facts[output]["axis"] = "diametric"
            if args["kind"] in {"diametric", "aligned", "rotated"}:
                facts[output]["witnesses"] = [first, second]
            if args["kind"] in {"aligned", "rotated"}:
                facts[output]["axis"] = "aligned" if args["kind"] == "aligned" else linear_axis(args["rotation"])
    return facts


def _closest_target(outputs, facts, kind, frame, expected):
    candidates = []
    split = 2 if kind in {"hole_geometry", "slot_geometry", "slot_projection", "rounded_profile"} else 1
    for output in outputs:
        actual = _target_values(kind, facts.get(output, {}), frame)
        if actual:
            deltas = [(a - b) ** 2 for a, b in zip(actual, expected)]
            candidates.append((sum(deltas[:split]), sum(deltas[split:]), output))
    return min(candidates, default=(0, 0, None))[2]


def _edge_order(item, span):
    return sorted((item["start"], item["end"]), key=lambda point: point[1 - span])


def _projected_edge_points(position, bounds, span):
    return [[bounds[index], position] if span else [position, bounds[index]]
            for index in (1 - span, 3 - span)]


def _span_matches(item, endpoints, frame):
    points = item.get("witnesses", [])
    if item.get("axis") not in LINEAR_AXES or len(points) != 2:
        return False
    local = [_local(point, frame) for point in points]
    return any(_matches(a, endpoints[:2]) and _matches(b, endpoints[2:4])
               for a, b in (local, local[::-1]))


def bind_span(criterion, view, plan, compiled, facts):
    frame = _frame(view)
    values = list(criterion.values)
    if criterion.millimeters:
        values[-1] /= _MM_PER_UNIT[plan.unit]
    candidates = [key for key, owner in zip(compiled["call_outputs"], compiled["call_views"])
                  if (owner is None or view and owner == view.id)
                  and _span_matches(facts.get(key, {}), values, frame)]
    candidates.sort(key=lambda key: abs(facts[key]["measurement"] - values[-1]))
    return {"kind": "dimension_span", "values": values, "frame": frame, "unit": plan.unit,
            "outputs": {"target": candidates[0]} if candidates else {}}


_MM_PER_UNIT = {"mm": 1, "cm": 10, "m": 1000, "in": 25.4, "ft": 304.8}


def bind_circle_set(criterion, view, plan, compiled, facts):
    """Bind the user's diameter list to distinct design outputs in the requested local frame."""
    frame = _frame(view)
    factor = _MM_PER_UNIT[plan.unit]
    center = list(criterion.values[:2])
    sizes = [v / factor if criterion.millimeters else v for v in criterion.values[2:]]
    tolerance = criterion.tolerance if criterion.tolerance is not None else 1e-6
    if criterion.tolerance_mm:
        tolerance /= factor
    labels = {r["expected"]["circle"]: r["target"] for r in compiled["requirements"]
              if r["kind"] == "diameter_relation"}
    candidates = [key for key, owner in zip(compiled["call_outputs"], compiled["call_views"])
                  if "radius" in facts.get(key, {}) and (not owner or view and owner == view.id)]
    outputs = {}
    for i, diameter in enumerate(sizes):
        options = [key for key in candidates if _same(2 * facts[key]["radius"] / frame["scale"], diameter)]
        if not options:
            continue
        key = min(options, key=lambda k: math.dist(_local(facts[k]["center"], frame), center))
        candidates.remove(key)
        outputs[f"circle{i}"] = key
        if criterion.dimensioned and key in labels:
            outputs[f"dimension{i}"] = labels[key]
    return {"kind": "circle_set", "values": [*center, *sizes], "unit": plan.unit, "frame": frame,
            "outputs": outputs, "dimensioned": criterion.dimensioned, "tolerance": tolerance}


def diameter_witnesses_match(circle, dimension):
    points = dimension.get("witnesses", [])
    return (len(points) == 2 and _same(math.dist(*points), 2 * circle["radius"])
            and all(_same(math.dist(point, circle["center"]), circle["radius"]) for point in points))


def _check_circle_set(spec, facts):
    x, y, *sizes = spec["values"]
    frame, outputs = spec["frame"], spec["outputs"]
    limit = spec["tolerance"]
    description = (f"圆心 [{x:g}, {y:g}]，直径 {_values_text(sizes)}，最大圆心距 ≤ {limit:g} {spec['unit']}"
                   + ("，逐圆原生直径标注" if spec["dimensioned"] else ""))
    errors, centers = [], []
    for i, size in enumerate(sizes):
        circle = facts.get(outputs.get(f"circle{i}"), {})
        if "center" not in circle or "radius" not in circle:
            errors.append(f"缺少 Ø{size:g} 圆")
            continue
        center = _local(circle["center"], frame)
        centers.append(center)
        actual = 2 * circle["radius"] / frame["scale"]
        if not _same(actual, size) or not _matches(center, [x, y]):
            errors.append(f"要求 Ø{size:g}，实测 Ø{actual:g}，圆心 {_point_text(center)}")
        if spec["dimensioned"]:
            dim = facts.get(outputs.get(f"dimension{i}"), {})
            if (dim.get("axis") != "diametric" or not _same(dim.get("measurement", -1), size)
                    or not diameter_witnesses_match(circle, dim)):
                errors.append(f"Ø{size:g} 缺少匹配的原生直径标注")
    deviation = max((math.dist(a, b) for i, a in enumerate(centers) for b in centers[i+1:]), default=0)
    if deviation > limit + 1e-9:
        errors.append(f"最大圆心距 {deviation:g} 超过 {limit:g}")
    return not errors, description, "；".join(errors) if errors else f"已逐项核对 {len(sizes)} 个圆，最大圆心距 {deviation:g}"


def bind_geometry(criterion, view, plan, evidence, facts):
    kind = criterion.kind
    frame = _frame(view)
    values = list(criterion.values)
    if criterion.millimeters:
        factor = _MM_PER_UNIT[plan.unit]
        first_size = 2 if kind in {"hole_geometry", "slot_geometry", "rounded_profile"} else 0
        values[first_size:] = [value / factor for value in values[first_size:]]
    specification = {"kind": kind, "values": values, "frame": frame, "outputs": {}, "unit": plan.unit}
    outputs = specification["outputs"]
    if kind in {"plate_thickness", "slot_projection"}:
        # A derived edge view's first output is its outline.
        edge = next((op for op in plan.operations if op.kind.casefold() == "plate_edge_view"
                     and op.inputs.get("view") == view.id), None)
        if edge:
            outputs["outline"] = edge.outputs[0] if edge.outputs else f"{edge.id}.outline"
        span = view.edge_span_axis if edge else 0
        if kind == "plate_thickness":
            frame["thickness_axis"] = 1 - span
            outputs["target"] = outputs.get("outline")
            return specification

        front = next((item for item in plan.views if item.id == view.parent_view_id), None)
        if not front or not edge:
            return specification
        specification["hidden_layer"] = edge.parameters.get("hidden_layer", "HIDDEN")
        specification["projection_axis"] = span
        front_frame = _frame(front)
        specification["frame"] = front_frame
        slots = [proof["output"] for owner, roles, proof in evidence if owner == front.id and "rectangular_slot" in roles]
        outputs["target"] = _closest_target(slots, facts, kind, front_frame, values)
        slot = _bounds(facts.get(outputs["target"], {}))
        top = _bounds(facts.get(outputs["outline"], {}))
        if not slot or not top:
            return specification
        hidden = {proof["output"] for owner, roles, proof in evidence if owner == view.id and "hidden_line" in roles}
        for key, position in (("left_edge", slot[span]), ("right_edge", slot[span + 2])):
            ranked = []
            expected_points = _projected_edge_points(position, top, span)
            for identifier in hidden:
                points = _edge_order(facts[identifier], span)
                distance = sum(math.dist(a, b) for a, b in zip(points, expected_points))
                ranked.append((distance, identifier))
            if ranked:
                outputs[key] = min(ranked)[1]
                hidden.remove(outputs[key])
        return specification

    role = {"hole_geometry": "hole", "slot_geometry": "rectangular_slot", "dimension_value": "dimension",
            "rounded_profile": "closed_profile"}[kind]
    candidates = [proof["output"] for owner, roles, proof in evidence if owner == view.id and role in roles]
    outputs["target"] = _closest_target(candidates, facts, kind, frame, values)
    return specification


def check_geometry(specification, facts):
    kind = specification["kind"]
    if kind == "circle_set":
        return _check_circle_set(specification, facts)
    expected = specification["values"]
    outputs = specification["outputs"]
    frame = specification["frame"]
    unit = specification["unit"]
    target = facts.get(outputs.get("target"), {})
    if kind == "dimension_span":
        text = f"尺寸 {_point_text(expected[:2])} 至 {_point_text(expected[2:4])} 为 {expected[-1]:g} {unit}"
        if not _span_matches(target, expected, frame) or "measurement" not in target:
            return False, text, "缺少两端测量点匹配的原生线性尺寸"
        value = target["measurement"]
        return _same(value, expected[-1]), text, f"测量点匹配，实测 {value:g} {unit}"
    expected_text = _describe(kind, expected)
    actual = _target_values(kind, target, frame)
    if not actual:
        return False, expected_text, "缺少可核对的对应图元"
    if kind != "slot_projection":
        return _matches(actual, expected), f"{expected_text}（{unit}）", f"{_describe(kind, actual)}（{unit}）"

    slot = _bounds(target)
    top = _bounds(facts.get(outputs.get("outline"), {}))
    edges = [facts.get(outputs.get(key), {}) for key in ("left_edge", "right_edge")]
    if not top or any("start" not in edge or "end" not in edge for edge in edges):
        return False, expected_text, "缺少边视外轮廓或两条对应隐藏边"
    span = specification.get("projection_axis", 0)
    points = [_edge_order(edge, span) for edge in edges]
    aligned = all(_matches(a, b) for pair, position in zip(points, (slot[span], slot[span + 2]))
                  for a, b in zip(pair, _projected_edge_points(position, top, span)))
    hidden = all(str(edge.get("layer", "")).casefold() == str(specification["hidden_layer"]).casefold() for edge in edges)
    actual_text = (f"槽左下角 {_point_text(actual[:2])}，图纸 {'XY'[span]} 槽边 [{_values_text((slot[span], slot[span + 2]))}]，"
                   f"边视隐藏边 {_point_text(points[0][0])}–{_point_text(points[0][1])}、"
                   f"{_point_text(points[1][0])}–{_point_text(points[1][1])}")
    if not hidden:
        actual_text += "，对应线段的图层与边视隐藏边图层不符"
    return _matches(actual[:2], expected) and aligned and hidden, expected_text, actual_text
