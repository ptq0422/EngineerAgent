"""Evaluate the same geometric acceptance rule on compiled calls and saved DWG entities."""

import math


def rounded_rectangle_geometry(origin, width, height, radius):
    if not 0 < 2 * radius < min(width, height):
        raise ValueError("圆角半径必须为正，并小于宽和高各自的一半。")
    x, y = origin
    right, top = x + width, y + height
    vertices = [[x + radius, y], [right - radius, y], [right, y + radius], [right, top - radius],
                [right - radius, top], [x + radius, top], [x, top - radius], [x, y + radius]]
    return vertices, [0, math.tan(math.pi / 8)] * 4


def rectangular_vertices(points):
    if len(points) == 5 and points[0] == points[-1]:
        points = points[:-1]
    if len(points) != 4 or any(len(point) != 2 for point in points):
        return False
    return (len({tuple(point) for point in points}) == 4
            and len({point[0] for point in points}) == len({point[1] for point in points}) == 2
            and all((a[0] == b[0]) != (a[1] == b[1]) for a, b in zip(points, points[1:] + points[:1])))


def _bounds(item):
    points = item.get("vertices", [])
    if not any(item.get("bulges", [])) and rectangular_vertices(points):
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)
    return None


def _rounded_dimensions(item, frame):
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


def _frame(view):
    return {"origin": view.origin or [0, 0], "scale": view.scale}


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
            return [size[1]]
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
        elif kind == "draw_polyline" and args.get("closed"):
            facts[output] = {"vertices": args["vertices"], "bulges": args.get("bulges", [])}
        elif kind == "draw_line":
            facts[output] = {"start": args["start"], "end": args["end"], "layer": args.get("layer")}
        elif kind == "dimension_create" and args["kind"] != "angular":
            first, second = args["points"][:2]
            if args["kind"] == "rotated":
                angle = args["rotation"]
                value = abs((second[0] - first[0]) * math.cos(angle) + (second[1] - first[1]) * math.sin(angle))
            else:
                value = math.dist(first, second)
            facts[output] = {"measurement": value}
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


def _edge_order(item):
    return sorted((item["start"], item["end"]), key=lambda point: point[1])


def bind_geometry(criterion, view, plan, evidence, facts):
    kind = criterion.kind
    frame = _frame(view)
    values = list(criterion.values)
    if criterion.millimeters:
        factor = {"mm": 1, "cm": 10, "m": 1000, "in": 25.4, "ft": 304.8}[plan.unit]
        first_size = 2 if kind in {"hole_geometry", "slot_geometry", "rounded_profile"} else 0
        values[first_size:] = [value / factor for value in values[first_size:]]
    specification = {"kind": kind, "values": values, "frame": frame, "outputs": {}, "unit": plan.unit}
    outputs = specification["outputs"]
    if kind in {"plate_thickness", "slot_projection"}:
        # A derived top view's first output is its outline.
        edge = next((op for op in plan.operations if op.kind.casefold() == "plate_edge_view"
                     and op.inputs.get("view") == view.id), None)
        if edge:
            outputs["outline"] = edge.outputs[0] if edge.outputs else f"{edge.id}.outline"
        if kind == "plate_thickness":
            outputs["target"] = outputs.get("outline")
            return specification

        front = next((item for item in plan.views if item.id == view.parent_view), None)
        if not front or not edge:
            return specification
        specification["hidden_layer"] = edge.parameters.get("hidden_layer", "HIDDEN")
        front_frame = _frame(front)
        specification["frame"] = front_frame
        slots = [proof["output"] for owner, roles, proof in evidence if owner == front.id and "rectangular_slot" in roles]
        outputs["target"] = _closest_target(slots, facts, kind, front_frame, values)
        slot = _bounds(facts.get(outputs["target"], {}))
        top = _bounds(facts.get(outputs["outline"], {}))
        if not slot or not top:
            return specification
        hidden = {proof["output"] for owner, roles, proof in evidence if owner == view.id and "hidden_line" in roles}
        for key, x in (("left_edge", slot[0]), ("right_edge", slot[2])):
            ranked = []
            for identifier in hidden:
                start, end = _edge_order(facts[identifier])
                distance = math.dist(start, [x, top[1]]) + math.dist(end, [x, top[3]])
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
    expected = specification["values"]
    outputs = specification["outputs"]
    frame = specification["frame"]
    expected_text = _describe(kind, expected)
    unit = specification["unit"]
    target = facts.get(outputs.get("target"), {})
    actual = _target_values(kind, target, frame)
    if not actual:
        return False, expected_text, "缺少可核对的对应图元"
    if kind != "slot_projection":
        return _matches(actual, expected), f"{expected_text}（{unit}）", f"{_describe(kind, actual)}（{unit}）"

    slot = _bounds(target)
    top = _bounds(facts.get(outputs.get("outline"), {}))
    edges = [facts.get(outputs.get(key), {}) for key in ("left_edge", "right_edge")]
    if not top or any("start" not in edge or "end" not in edge for edge in edges):
        return False, expected_text, "缺少俯视外轮廓或两条对应隐藏边"
    points = [_edge_order(edge) for edge in edges]
    aligned = all(_matches(start, [x, top[1]]) and _matches(end, [x, top[3]])
                  for (start, end), x in zip(points, (slot[0], slot[2])))
    hidden = all(str(edge.get("layer", "")).casefold() == str(specification["hidden_layer"]).casefold() for edge in edges)
    actual_text = (f"槽左下角 {_point_text(actual[:2])}，图纸 X 槽边 [{_values_text((slot[0], slot[2]))}]，"
                   f"俯视隐藏边 {_point_text(points[0][0])}–{_point_text(points[0][1])}、"
                   f"{_point_text(points[1][0])}–{_point_text(points[1][1])}")
    if not hidden:
        actual_text += "，对应线段的图层与俯视隐藏边图层不符"
    return _matches(actual[:2], expected) and aligned and hidden, expected_text, actual_text
