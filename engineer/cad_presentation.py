"""Placement and preflight checks for generated two-dimensional views."""

import math
from textwrap import wrap
from unicodedata import east_asian_width

from cad_geometry_checks import arc_candidates, profile_extrema, profile_segments

LAYOUT_TEXT_LAYERS = {"VIEW_LABEL", "TITLE_BLOCK", "TECHNICAL_NOTE"}


def polyline_segments(args):
    return profile_segments(args["vertices"], args["closed"], args.get("bulges"))


def geometry_bounds(calls):
    points = []
    for name, args in calls:
        if name == "draw_polyline":
            points.extend(profile_extrema(args))
        elif name == "draw_line":
            points.extend((args["start"], args["end"]))
        elif name == "draw_circle":
            x, y = args["center"][:2]
            r = args["radius"]
            points.extend(((x - r, y - r), (x + r, y + r)))
    if not points:
        return None
    xs, ys = zip(*(point[:2] for point in points))
    return min(xs), min(ys), max(xs), max(ys)


def place_view_origins(views, bounds, projections, *, sheet_area=None, clearance=None, section_below=False):
    """Lay out view footprints while retaining explicit anchors and projected axes."""
    def translated(box, origin):
        return tuple(value + origin[index % 2] for index, value in enumerate(box))

    def direction(view):
        return view.direction if isinstance(view.direction, str) else view.kind.casefold()

    positions = {key: list(view.origin) for key, view in views.items() if view.origin is not None}
    occupied = {key: translated(bounds[key], origin) for key, origin in positions.items()}
    pinned = bool(positions)
    if clearance is None:
        # Geometry-only placement needs room for the annotations compiled later.
        clearance = max(max(box[2] - box[0], box[3] - box[1]) for box in bounds.values()) * 0.22
    fronts = [key for key, view in views.items() if direction(view) == "front" and not view.parent_view_id]
    front = fronts[0] if len(fronts) == 1 else None
    pinned_children = {}
    for child, parent in projections.items():
        if child in positions and parent not in positions:
            axis = views[child].edge_span_axis
            pinned_axis = pinned_children.setdefault(parent, {})
            first = pinned_axis.setdefault(axis, child)
            if positions[first][axis] != positions[child][axis]:
                raise ValueError(f"视图 {parent} 的多个已定位边视指定了不同的 {'XY'[axis]} 原点。")

    def overlaps(box, other):
        return all(box[i] < other[i + 2] + clearance - 1e-8
                   and other[i] < box[i + 2] + clearance - 1e-8 for i in (0, 1))

    def place(key):
        if key in positions:
            return
        view = views[key]
        constraints = pinned_children.get(key, {})
        box = bounds[key]
        if len(constraints) == 2:
            origin = [positions[constraints[axis]][axis] for axis in (0, 1)]
            candidate = translated(box, origin)
            if any(overlaps(candidate, other) for other in occupied.values()):
                raise ValueError(f"视图 {key} 同时受两个已定位边视限制，当前留白不足。")
            positions[key], occupied[key] = origin, candidate
            return
        reference = next(iter(constraints.values()), view.parent_view_id)
        role = view.edge_direction if key in projections else direction(view)
        if section_below and view.kind.casefold() in {"section", "partial_section"} and role in {"section", "partial_section"}:
            role = "bottom"
        if constraints:
            opposite = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}
            role = opposite[views[reference].edge_direction]
        if reference not in views:
            reference = front if front != key and role in {"top", "bottom", "left", "right"} else None
        if reference:
            place(reference)
        axis = 1 if role in {"top", "bottom"} else 0
        sign = -1 if role in {"bottom", "left"} else 1
        near, far = (axis, axis + 2) if sign == 1 else (axis + 2, axis)
        origin = list(positions[reference]) if reference else [0, 0]
        if reference:
            origin[axis] = occupied[reference][far] + sign * clearance - box[near]
        elif occupied:
            edge = (max if sign == 1 else min)(item[far] for item in occupied.values())
            origin[axis] = edge + sign * clearance - box[near]

        for item in sorted(occupied.values(), key=lambda obstacle: sign * obstacle[near]):
            candidate = translated(box, origin)
            if overlaps(candidate, item):
                origin[axis] = item[far] + sign * clearance - box[near]
        positions[key] = origin
        occupied[key] = translated(box, origin)

    for key in ([front] if front else []) + list(views):
        place(key)
    if sheet_area and not pinned:
        left, bottom = (min(box[i] for box in occupied.values()) for i in (0, 1))
        right, top = (max(box[i] for box in occupied.values()) for i in (2, 3))
        if right - left > sheet_area[2] - sheet_area[0] or top - bottom > sheet_area[3] - sheet_area[1]:
            raise ValueError("自动布局的视图超出模板绘图区，请调整图幅、比例或视图位置。")
        dx = (sheet_area[0] + sheet_area[2] - left - right) / 2
        dy = (sheet_area[1] + sheet_area[3] - bottom - top) / 2
        positions = {key: [x + dx, y + dy] for key, (x, y) in positions.items()}
    return positions


def validate_geometry_relationships(plan, compiled):
    output_calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
    envelope = plan.presentation.get("nominal_envelope")
    if envelope not in (None, "auto"):
        if (not isinstance(envelope, dict) or not envelope.keys() & {"width", "height"}
                or envelope.keys() - {"width", "height", "view"}):
            raise ValueError("显式外包络需要 width 或 height，可用 view 限定视图。"
                             "采用实际图元范围排版时，省略 nominal_envelope 或填写 auto。")
        view = envelope.get("view")
        if view is not None and not any(item.id == view for item in plan.views):
            raise ValueError(f"外包络引用了不存在的视图 {view}。")
        scoped_calls = [call for call, owner in zip(compiled["calls"], compiled["call_views"])
                        if view is None or owner == view]
        bounds = geometry_bounds(scoped_calls)
        if not bounds or any(name not in {"draw_polyline", "draw_line", "draw_circle", "dimension_create", "text_create"}
                             for name, _ in scoped_calls):
            raise ValueError("显式外包络所在范围的全部几何边界须可计算。")
        extents = dict(zip(("width", "height"), (bounds[2] - bounds[0], bounds[3] - bounds[1])))
        for axis in envelope.keys() & extents.keys():
            expected = envelope[axis]
            if type(expected) not in {int, float} or not math.isfinite(expected) or expected <= 0:
                raise ValueError(f"外包络 {axis} 必须是图纸单位下的正数。")
            actual = extents[axis]
            if not math.isclose(actual, expected, rel_tol=1e-7, abs_tol=1e-7):
                raise ValueError(f"外包络 {axis} 声明为 {expected:g} {plan.unit}，计划几何实际为 {actual:g} {plan.unit}。")
    obstacles = [feature for feature in plan.features if feature.properties.get("role") == "visible_boundary"]
    for clearance in plan.features:
        if clearance.properties.get("role") != "clearance_circle":
            continue
        kind, circle = output_calls.get(clearance.id, (None, None))
        if kind != "draw_circle":
            raise ValueError(f"{clearance.id} 的 clearance_circle 必须是圆。")
        x, y = circle["center"]
        radius = circle["radius"]
        for boundary in obstacles:
            if boundary.view != clearance.view:
                continue
            kind, line = output_calls.get(boundary.id, (None, None))
            if kind == "draw_line":
                segments = [(line["start"], line["end"], 0)]
            elif kind == "draw_polyline":
                segments = polyline_segments(line)
            else:
                raise ValueError(f"{boundary.id} 的 visible_boundary 必须是直线或多段线。")
            for first, second, bulge in segments:
                if bulge:
                    closest = min(math.dist((x, y), point) for point in
                                  [first, second, *arc_candidates(first, second, bulge, (), toward=(x, y))])
                else:
                    ax, ay = first
                    dx, dy = second[0] - ax, second[1] - ay
                    length_squared = dx * dx + dy * dy
                    t = min(1, max(0, ((x - ax) * dx + (y - ay) * dy) / length_squared)) if length_squared else 0
                    closest = math.hypot(x - ax - t * dx, y - ay - t * dy)
                if closest < radius - max(radius * 1e-8, 1e-8):
                    raise ValueError(f"可见边界 {boundary.id} 穿入圆 {clearance.id}。请修剪可见段或调整轮廓后再提交。")


def _label_size(text, height):
    lines = text.splitlines() or [""]
    width = max(sum(1 if east_asian_width(char) in {"W", "F"} else 0.7 for char in line) for line in lines)
    return max(width, 0.7) * height, len(lines) * height


def _text_box(args):
    x, y = args["insertion_point"][:2]
    height = args["height"]
    width, text_height = _label_size(args["content"], height)
    if "width" in args:
        width = args["width"]
        return x, y - 1.95 * text_height, x + width, y
    if args.get("alignment") == "center":
        x -= width / 2
    return x, y - height * 0.25, x + width, y + height


def _boxes_intersect(first, second, clearance=0):
    return all(first[i] < second[i + 2] + clearance - 1e-7 and second[i] < first[i + 2] + clearance - 1e-7
               for i in (0, 1))


def _extend_levels(levels, box):
    for index, side in enumerate(("left", "bottom", "right", "top")):
        levels[side] = (min if index < 2 else max)(levels[side], box[index])


def _extension_boxes(first, second, axis, level):
    for point in (first, second):
        endpoint = list(point[:2])
        endpoint[axis] = level
        yield (*[min(a, b) for a, b in zip(point, endpoint)], *[max(a, b) for a, b in zip(point, endpoint)])


def _dimension_footprint(args, axis, size):
    first, second, point = args["points"]
    start, end = sorted((first[1 - axis], second[1 - axis]))
    prefix = "Ø" if args.get("diameter_prefix") else ""
    width, height = _label_size(f"{prefix}{(end - start) * args.get('measurement_scale', 1):.8g}", size)
    width *= 1.2
    level = point[axis]
    if anchor := args.get("text_position"):
        center, baseline = anchor[1 - axis], anchor[axis]
    else:
        center, baseline = (start + end) / 2, level + (0.75 if axis else -0.75) * size
        if end - start < width + 2 * size:
            center = end + 2.25 * size + width / 2
    limits = (center - width / 2, baseline - height / 2, center + width / 2, baseline + height / 2)
    label = limits if axis else (limits[1], limits[0], limits[3], limits[2])
    # Dimension arrows may extend out of a short span, leaving room for the displaced label.
    arrows = (start - size, end + size) if end - start < width + 2 * size else (start, end)
    return label, arrows


def _near_circle(box, circle, gap):
    """The radial interval of a box must clear the circumference on either side."""
    center, radius = circle["center"], circle["radius"]
    nearest = [max(box[i], min(center[i], box[i + 2])) for i in (0, 1)]
    if math.dist(center, nearest) > radius + gap:
        return False
    return any(math.dist(center, (x, y)) >= radius - gap for x in box[::2] for y in box[1::2])


def _diameter_axis(points):
    a, b = points
    center = [(x + y) / 2 for x, y in zip(a, b)]
    return center, math.dist(a, b) / 2, math.atan2(a[1] - b[1], a[0] - b[0])


def _crowded_axes(first, second, size):
    center, radius, angle = first
    other, r, direction = second
    # Compare unoriented lines at the smaller circle. Cap the angle for tiny holes.
    return (math.dist(center, other) < 1e-6
            and abs(math.sin(angle - direction)) < min(0.26, 2 * size / max(min(radius, r), 1e-7)))


def _diameter_placement(args, center, radius, angle, reach, size):
    dx, dy = math.cos(angle), math.sin(angle)
    x, y = center

    def point(distance):
        return [x + dx * distance, y + dy * distance]

    anchor = point(reach)
    width, height = _label_size(f"Ø{2 * radius * args.get('measurement_scale', 1):.8g}", size)
    # Include the vertical offset between AutoCAD's dimension line and text.
    half_x = abs(dx) * width / 2 + abs(dy) * height * 1.5
    half_y = abs(dy) * width / 2 + abs(dx) * height * 1.5
    box = (anchor[0]-half_x, anchor[1]-half_y, anchor[0]+half_x, anchor[1]+half_y)
    return (center, radius, angle), box, (point(-radius), point(max(radius, reach))), anchor


def _spread_diameters(compiled, size):
    """Adjust only circle references in auto layout, before linear lanes and view extents."""
    movable = set(compiled.get("leader_outputs", ()))
    if not movable:
        return
    calls = compiled["calls"]
    groups = {}
    for index, view in enumerate(compiled["call_views"]):
        groups.setdefault(view, []).append(index)
    for indexes in groups.values():
        circles, lines, labels, placements = [], [], [], {}
        for i in indexes:
            name, args = calls[i]
            if name == "draw_circle":
                circles.append(args)
            elif name == "draw_line":
                lines.append((args["start"], args["end"]))
            elif name == "draw_polyline":
                lines.extend((a, b) for a, b, bulge in polyline_segments(args) if not bulge)
            elif name == "text_create" and _text_layer(calls[i]) not in LAYOUT_TEXT_LAYERS:
                labels.append(_text_box(args))
            elif name == "dimension_create" and args["kind"] == "diametric":
                center, radius, angle = _diameter_axis(args["points"])
                if radius < 1e-7:
                    continue
                anchor = args.get("text_position")
                reach = math.dist(center, anchor) if anchor else radius + 4 * size + args.get("leader_length", 0)
                if anchor and math.dist(anchor, args["points"][1]) < math.dist(anchor, args["points"][0]):
                    angle += math.pi
                placements[i] = _diameter_placement(args, center, radius, angle, reach, size)

        def conflicts(index, candidate):
            axis, box, segment, _ = candidate
            if (any(_near_circle(box, circle, size * 0.4) for circle in circles)
                    or any(_line_crosses_label(line, box) for line in lines)
                    or any(_boxes_intersect(box, label) or _line_crosses_label(segment, label) for label in labels)):
                return True
            return any(_crowded_axes(axis, other, size) or _boxes_intersect(box, area, size * 0.4)
                       or _line_crosses_label(segment, area) or _line_crosses_label(line, box)
                       for j, (other, area, line, _) in placements.items() if j != index)

        for i in sorted(placements, key=lambda k: placements[k][0][1]):
            current = placements[i]
            if compiled["call_outputs"][i] not in movable or not conflicts(i, current):
                continue
            (center, radius, angle), _, _, anchor = current
            name, args = calls[i]
            reach = math.dist(center, anchor)
            if reach < 1e-7:
                continue
            # Search nearby directions on both sides and outward lanes. Keep the
            # original intent when no conflict-free alternative can be found.
            options = []
            for step in range(-6, 7):
                direction = angle + math.radians(step * 5)
                for lane in (0, 2, 4, 6):
                    if not step and not lane:
                        continue
                    candidate = _diameter_placement(args, center, radius, direction, reach + lane * size, size)
                    options.append(candidate)
            for candidate in sorted(options, key=lambda item: math.dist(anchor, item[3])):
                if conflicts(i, candidate):
                    continue
                placements[i] = candidate
                direction = candidate[0][2]
                vector = [radius * math.cos(direction), radius * math.sin(direction)]
                points = [[c + sign * delta for c, delta in zip(center, vector)] for sign in (1, -1)]
                calls[i] = name, {**args, "points": points, "text_position": candidate[3]}
                break

        _outside_leaders(calls, compiled["call_outputs"], placements, movable, size)


def _outside_leaders(calls, outputs, placements, movable, size):
    """Share a single center mark across a dense group in the same view."""
    marked = []
    for i, ((center, radius, _), box, _, anchor) in placements.items():
        if outputs[i] not in movable or radius <= 2 * size:
            continue
        radii = {round(axis[1], 6) for axis, *_ in placements.values() if math.dist(center, axis[0]) < 1e-6}
        if len(radii) < 3 or math.dist(center, anchor) <= radius + 2 * size:
            continue
        if _near_circle(box, {"center": center, "radius": radius}, size * 0.4):
            continue
        name, args = calls[i]
        shared = any(math.dist(center, other) < 1e-6 for other in marked)
        if not shared:
            marked.append(center)
        calls[i] = name, {**args, "text_position": args.get("text_position", anchor),
                          "diameter_layout": "outside_shared_center" if shared else "outside"}


def _place_round_labels(calls, dimensions, size, labels, levels, footprints):
    """Reserve leader text before placing linear dimensions. Keep manual anchors fixed."""
    for index in sorted(dimensions, key=lambda i: "text_position" not in calls[i][1]):
        name, args = calls[index]
        radial = args["kind"] == "radial"
        if not radial and args["kind"] != "diametric":
            continue
        first, second = args["points"]
        if radial:
            # Radius points are centre, then rim. Extend the leader outwards only.
            first, second = second, first
        diameter = math.dist(first, second)
        if not diameter:
            continue
        value = diameter * args.get("measurement_scale", 1)
        width, height = _label_size(("R" if radial else "Ø") + f"{value:.8g}", size)
        width += size
        dx, dy = ((a - b) / diameter for a, b in zip(first, second))
        half_x = (abs(dx) * width + abs(dy) * height) / 2
        half_y = (abs(dy) * width + abs(dx) * height) / 2

        def box(x, y):
            return x - half_x, y - half_y, x + half_x, y + half_y

        if "text_position" in args:
            area = box(*args["text_position"])
        elif radial:
            reach = width / 2 + 2 * size + args.get("leader_length", 0)
            for lane in range(len(labels) + 1):
                distance = reach + lane * (width + size)
                point = [first[0] + dx * distance, first[1] + dy * distance]
                area = box(*point)
                if not any(_boxes_intersect(area, other, size * 0.25) for other in labels):
                    calls[index] = (name, {**args, "text_position": point})
                    break
            else:
                continue
        else:
            # AutoCAD normally puts the label beyond the first diameter point.
            reach = width / 2 + 2 * size + args.get("leader_length", 0)
            area = box(first[0] + dx * reach, first[1] + dy * reach)
            if any(_boxes_intersect(area, other, size * 0.25) for other in labels):
                for lane in range(len(labels) + 1):
                    distance = reach + lane * (width + size)
                    point = [second[0] - dx * distance, second[1] - dy * distance]
                    area = box(*point)
                    if not any(_boxes_intersect(area, other, size * 0.25) for other in labels):
                        calls[index] = (name, {**args, "text_position": point})
                        break
                else:
                    continue
        labels.append(area)
        if footprints is not None:
            footprints[index] = area
        _extend_levels(levels, area)


def circle_intersections(circles, axis, level, span, clearance):
    # Minimum distance from the circle center to the finite dimension line.
    start, end = span
    return sum(math.hypot(level - c["center"][axis],
                          max(start - c["center"][1 - axis], c["center"][1 - axis] - end, 0))
               < c["radius"] + clearance for c in circles)


def _cuts(line, edge):
    """Strict interior crossing. Shared corners and witness origins are legal."""
    (a, b), (c, d) = line, edge
    def straddles(p, q, r, s):
        dx, dy = q[0]-p[0], q[1]-p[1]
        eps = 1e-7 * max(abs(dx), abs(dy))
        u = dx*(r[1]-p[1]) - dy*(r[0]-p[0])
        v = dx*(s[1]-p[1]) - dy*(s[0]-p[0])
        return (u < -eps and v > eps) or (v < -eps and u > eps)
    return straddles(a, b, c, d) and straddles(c, d, a, b)


def _lane_segments(footprint):
    axis, level, _, arrows, extensions = footprint
    ends = [(x, level) if axis else (level, x) for x in arrows]
    return [ends, *((box[:2], box[2:]) for box in extensions)]


def _pair_cost(one, two, size):
    axis, level, label, arrows, extensions = one
    other_axis, other_level, other_label, other_arrows, other_extensions = two
    hits = int(_boxes_intersect(label, other_label, size * .12))
    hits += sum(_boxes_intersect(segment, other_label, size * .12) for segment in extensions)
    hits += sum(_boxes_intersect(segment, label, size * .12) for segment in other_extensions)
    if axis == other_axis and abs(level - other_level) < size:
        hits += min(arrows[1], other_arrows[1]) - max(arrows[0], other_arrows[0]) > 1e-7
    a, b = _lane_segments(one), _lane_segments(two)
    hits += _line_crosses_label(a[0], other_label) + _line_crosses_label(b[0], label)
    return hits, sum(_cuts(x, y) for x in a for y in b)


def _choose_lane(options, neighbors, size):
    # Pair penalties are nonnegative, so each partial score is a lower bound.
    best = (math.inf, math.inf)
    winner = None
    for hits, cost, footprint in options:
        for other in neighbors:
            if (hits, cost) >= best:
                break
            clash, crosses = _pair_cost(footprint, other, size)
            hits += clash
            cost += 2 * crosses
        if (hits, cost) < best:
            winner, best = footprint, (hits, cost)
    return winner


def saved_lane_warnings(calls, outputs, geometry):
    """Review actual native lines, never infer a pass from the proposed layout."""
    edges = [edge for key, (name, _) in zip(outputs, calls)
             for edge in straight_edges(name, geometry.get(key, {}))]
    warnings = []
    lanes = []
    for key, (name, args) in zip(outputs, calls):
        if name != "dimension_create" or args.get("kind") not in ("aligned", "rotated"):
            continue
        shape = geometry.get(key, {})
        lines = shape.get("annotation_lines", [])
        if not lines:
            warnings.append({"output": key, "message": "缺少原生标注线回读，需人工核对"})
            continue
        size = (args.get("annotation_scale") or 1) * 2.5
        # Only compare the dimension shafts, not shared extension lines.
        axis = {"x": 0, "y": 1}.get(shape.get("axis"))
        point = shape.get("dimension_point")
        if axis is not None and point:
            level = point[1-axis]
            for a, b in lines:
                if max(abs(p[1-axis] - level) for p in (a,b)) > 1e-6:
                    continue
                lo, hi = sorted((a[axis], b[axis]))
                for k, direction, offset, start, end in lanes:
                    if (k != key and direction == axis and abs(offset-level) < 1e-6
                            and min(end,hi) - max(start,lo) > 1e-6):
                        warnings.append({"output":key, "message":f"与 {k} 的尺寸线共线重叠", "conflict":True})
                        break
                lanes.append((key, axis, level, lo, hi))
        for line in lines:
            if math.dist(*line) < 5 * size:
                continue
            count = sum(_cuts(line, edge) for edge in edges)
            if count >= 3:
                warnings.append({"output": key, "message": f"一条标注线穿过 {count} 段图形边线，请核对可读性"})
                break
    return warnings


def _oblique_ends(args):
    if args["kind"] != "aligned" or len(args["points"]) != 3:
        return None
    a, b, point = args["points"]
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = math.hypot(dx, dy)
    if min(abs(dx), abs(dy)) <= length * 1e-9:
        return None
    normal = (-dy / length, dx / length)
    offset = sum((point[i]-a[i])*normal[i] for i in (0, 1))
    return [[p[i]+offset*normal[i] for i in (0, 1)] for p in (a, b)]


def _measured_span(args):
    first, second = args["points"][:2]
    dx, dy = second[0]-first[0], second[1]-first[1]
    if args["kind"] == "rotated":
        angle = args["rotation"]
        return abs(dx * math.cos(angle) + dy * math.sin(angle))
    return math.hypot(dx, dy)


def _arrange_dimensions(calls, indexes, bounds, size, gap, *, move, footprints=None, placements=None):
    left, bottom, right, top = bounds
    edges = {"left": left, "right": right, "bottom": bottom, "top": top}
    levels = edges.copy()
    placed = []
    alternatives = []
    edges_in_view = [edge for i in indexes for edge in straight_edges(*calls[i])] if move else []
    labels = [_text_box(args) for index in indexes for name, args in [calls[index]]
              if name == "text_create" and _text_layer((name, args)) not in LAYOUT_TEXT_LAYERS]
    circles = [calls[index][1] for index in indexes if calls[index][0] == "draw_circle"]
    dimensions = [index for index in indexes if calls[index][0] == "dimension_create"]
    if move:
        _place_round_labels(calls, dimensions, size, labels, levels, footprints)
        # Reserve exact coordinates first. A rotated dimension measures its
        # projection, not the diagonal between two staggered witnesses.
        dimensions.sort(key=lambda index: ((placements or {}).get(index) != "fixed",
                                           _measured_span(calls[index][1])))
    for index in dimensions:
        name, args = calls[index]
        if size is not None:
            args = {**args, "annotation_scale": size / 2.5}
        first, second, *locations = args["points"]
        if move and args["kind"] in {"aligned", "rotated"}:
            direction = ((math.cos(args["rotation"]), math.sin(args["rotation"]))
                         if args["kind"] == "rotated" else (second[0] - first[0], second[1] - first[1]))
            length = math.hypot(*direction)
            if length and min(map(abs, direction)) <= length * 1e-9:
                axis = 1 if abs(direction[0]) > abs(direction[1]) else 0
                low, high = (("bottom", "top") if axis else ("left", "right"))
                point = list(locations[0])
                side = low if abs(point[axis] - edges[low]) <= abs(point[axis] - edges[high]) else high
                other = high if side == low else low
                sign = -1 if side == low else 1
                levels_to_try = [edges[side] + sign * gap * i for i in range(1, len(placed) + 2)]
                # Overall dimensions belong outside the view even if a nearby
                # note occupies the first lane. Keep the specified side.
                overall = (min(first[1-axis],second[1-axis]) <= bounds[1-axis]+1e-7 and
                           max(first[1-axis],second[1-axis]) >= bounds[3-axis]-1e-7)
                if overall:
                    levels_to_try.append(edges[side]+sign*gap*(len(placed)+2))
                else:
                    levels_to_try.extend((min(first[axis], second[axis]) - gap,
                                      max(first[axis], second[axis]) + gap) if sign > 0 else
                                     (max(first[axis], second[axis]) + gap,
                                      min(first[axis], second[axis]) - gap))
                    levels_to_try.extend(edges[other] - sign * gap * i for i in range(1, len(placed) + 2))
                # Interior features can use nearby free space on either side.
                # Hole pitch belongs outside the feature field. A datum-to-hole
                # projection may also use a clear lane next to the datum.
                centers = [any(math.dist(p[:2], circle["center"][:2]) < 1e-7 for circle in circles)
                           for p in (first, second)]
                interior = (not overall and not any(centers)
                            and min(first[axis], second[axis]) > edges[low] + gap
                            and max(first[axis], second[axis]) < edges[high] - gap)
                if interior:
                    levels_to_try.extend(base + direction * gap * factor
                                         for factor in (.62, .8, 1.2, 1.55, 2, 2.5)
                                         for base, direction in ((min(first[axis], second[axis]), -1),
                                                                  (max(first[axis], second[axis]), 1)))
                placement = (placements or {}).get(index)
                if placement == "fixed":
                    levels_to_try = [point[axis]]
                elif placement:
                    direction = -1 if placement == low else 1
                    levels_to_try = [edges[placement] + direction * gap * i for i in range(1, len(placed)+2)]
                candidates = []
                for level in dict.fromkeys(levels_to_try):
                    if all(centers) and not placement and edges[low] < level < edges[high]:
                        continue
                    if (interior and not placement
                            and min(abs(level - p[axis]) for p in (first, second)) > 5 * gap):
                        continue
                    position = list(point)
                    position[axis] = level
                    candidate = {**args, "points": [first, second, position]}
                    label, arrows = _dimension_footprint(candidate, axis, size)
                    extensions = list(_extension_boxes(first, second, axis, level))
                    hits = sum(_boxes_intersect(segment, box, size * 0.12) for segment in [label, *extensions] for box in labels)
                    footprint = (axis, level, label, arrows, extensions)
                    segments = _lane_segments(footprint)
                    hits += circle_intersections(circles, axis, level, arrows, size * 0.25)
                    hits += sum(_line_crosses_label(segments[0], box) for box in labels)
                    hits += sum(_line_crosses_label(edge, label) for edge in edges_in_view)
                    travel = sum(abs(level - p[axis]) for p in (first, second)) / gap
                    crossings = sum(_cuts(line, edge) for line in segments for edge in edges_in_view)
                    cost = travel + 3 * crossings
                    # A preferred side breaks ties for a free chain. Explicit
                    # sides are constrained by levels_to_try above.
                    if not interior:
                        cost = .5 * travel + 3 * crossings + (1 if sign * (level - edges[side]) < 0 else 0)
                    candidates.append((hits, cost, footprint))
                    # A clear first exterior lane cannot be improved by going farther out.
                    if not interior and not hits and cost <= 1.000001 and not any(
                            any(_pair_cost(footprint, other_lane, size)) for other_lane in placed):
                        break
                placed.append(_choose_lane(candidates, placed, size))
                alternatives.append((index, candidates, not overall and not placement))
        calls[index] = (name, args)

    # Revisit free lanes against the complete chain. Explicit sides, exact
    # coordinates and overall lanes stay put during this refinement.
    for n in reversed(range(len(placed))):
        index, candidates, adjustable = alternatives[n]
        if adjustable and len(candidates) > 1:
            placed[n] = _choose_lane(candidates, placed[:n] + placed[n+1:], size)
        axis, level, label, _, _ = placed[n]
        name, args = calls[index]
        first, second, point = args["points"]
        position = list(point)
        position[axis] = level
        calls[index] = (name, {**args, "points": [first, second, position]})
        _extend_levels(levels, label)
    for index in dimensions:
        args = calls[index][1]
        # AutoCAD projects the placement point onto both extension lines.
        # Reserve the actual ends even for fixed oblique dimensions.
        if size:
            for x, y in _oblique_ends(args) or []:
                _extend_levels(levels, (x-size, y-size, x+size, y+size))
        for x, y in [*args["points"][2:], *([args["text_position"]] if "text_position" in args else [])]:
            _extend_levels(levels, (x, y, x, y))
    return levels


def _wrapped_text(args, width, height):
    if width < height * 1.2:
        raise ValueError("模板绘图区没有足够宽度排版图名或说明。")
    max_columns = max(1, int(width / (height * 1.45)))
    lines = [line for paragraph in args["content"].split("\n")
             for line in (wrap(paragraph, width=max_columns, break_on_hyphens=False) or [""])]
    return {**args, "content": "\n".join(lines), "height": height, "width": width}, len(lines) * 1.95 * height


def _reserve_fixed_text(calls, indexes, levels):
    for index in indexes:
        name, args = calls[index]
        if name != "text_create":
            continue
        left, _, right, _ = _text_box(args)
        _, y = args["insertion_point"]
        height = args["height"]
        if "width" in args:
            # Wrapped text uses a top-left anchor, plain text a baseline.
            _, extent = _wrapped_text(args, max(args["width"], height * 1.2), height)
            low, high = y - extent, y
        else:
            low, high = y - 0.4 * height, y + 1.5 * height
        _extend_levels(levels, (left, low, right, high))


def _text_layer(call):
    name, args = call
    return str(args.get("layer")).upper() if name == "text_create" else ""


def _note_column(calls, indexes, x, top, width, height):
    placed = []
    for index in indexes:
        wrapped, extent = _wrapped_text(calls[index][1], width, height)
        placed.append((index, {**wrapped, "insertion_point": [x, top]}))
        top -= max(extent + height * 0.65, height * 3.15)
    return placed, top


def _sheet_notes(calls, notes, occupied, views, title_top, gap, size, sheet_area, *, allow_columns=True):
    if not notes:
        return
    left, bottom, right, top = occupied
    height = size * 0.8
    if sheet_area:
        x, width = sheet_area[0] + gap, sheet_area[2] - sheet_area[0] - 2 * gap
    else:
        x, width = left, max(right - left - 2 * gap, size * 8)
    below, below_end = _note_column(calls, notes, x, bottom - gap, width, height)
    if sheet_area and below_end + height * 0.65 < sheet_area[1]:
        raise ValueError("模板绘图区下方没有足够空间排版技术说明，请预留说明区或调整视图位置。")
    selected = below
    if allow_columns and not sheet_area:
        content_width = right - left
        content_height = max(top, title_top) - bottom
        side_width = min(width, size * 54, max(content_width * 0.38, size * 26))
        # Compare usable page scale at the same text height.
        portrait = content_height > content_width
        page_width, page_height = (210, 297) if portrait else (297, 210)
        def page_scale(end_x, end_y):
            return max((max(right, end_x) - left) / page_width,
                       (max(top, title_top) - min(bottom, end_y)) / page_height)

        below_scale = page_scale(x + width, below_end)
        best = (below_scale, -min(bottom, below_end))
        candidates = [(right + 2 * gap, top, side_width)]
        for _, _, edge, _ in views:
            start = edge + gap
            if right - start >= size * 20:
                overhead = [lower - gap for _, lower, far, _ in views if far > start]
                candidates.extend((start, y, right - start) for y in [top, *overhead])
        for start, y, column_width in dict.fromkeys(candidates):
            proposed, end = _note_column(calls, notes, start, y, column_width, height)
            footprint = (start, end, start + column_width, y)
            scale = page_scale(footprint[2], end)
            if footprint[2] > right + 1e-7 and scale >= below_scale * 0.94:
                continue
            score = (scale, -min(bottom, end))
            if score < best and not any(_boxes_intersect(footprint, view, gap) for view in views):
                best, selected = score, proposed
    for index, args in selected:
        calls[index] = ("text_create", args)


def _place_multiview_text(calls, groups, bounds, size, gap, *, sheet_area=None, generated_indexes=None,
                         allow_note_columns=True, footprints=None, fit_dimensions=False, placements=None):
    left, bottom, right, top = bounds
    safe_width = (sheet_area[2] - sheet_area[0]) if sheet_area else (right - left)
    note_width = safe_width - 2 * gap if sheet_area else max(safe_width - 2 * gap, size * 8)
    auto = generated_indexes is None
    sheet_left = sheet_area[0] + gap if sheet_area else left
    levels = []
    view_areas = []
    local_notes = set()
    for view_id, indexes in groups.items():
        geometry = geometry_bounds(calls[i] for i in indexes)
        view_bounds = geometry or bounds
        edges = _arrange_dimensions(calls, indexes, view_bounds, size if auto else None, gap,
                                    move=auto and (not sheet_area or fit_dimensions), footprints=footprints, placements=placements)
        fixed = (index for index in indexes
                 if (not auto and index not in generated_indexes)
                 or _text_layer(calls[index]) not in LAYOUT_TEXT_LAYERS
                 or (not view_id and _text_layer(calls[index]) == "VIEW_LABEL"))
        _reserve_fixed_text(calls, fixed, edges)
        cursor = edges["bottom"] - gap
        middle = (view_bounds[0] + view_bounds[2]) / 2
        for index in indexes:
            name, args = calls[index]
            if name != "text_create" or (not auto and index not in generated_indexes):
                continue
            if view_id and _text_layer(calls[index]) == "VIEW_LABEL":
                calls[index] = (name, {**args, "height": size, "insertion_point": [middle, cursor], "alignment": "center"})
                _extend_levels(edges, _text_box(calls[index][1]))
                cursor -= 1.5 * size
        if auto and view_id and geometry:
            local_width = max(view_bounds[2] - view_bounds[0], size * 8)
            for index in indexes:
                name, args = calls[index]
                if name == "text_create" and str(args.get("layer")).upper() == "TECHNICAL_NOTE":
                    height = size * 0.8
                    wrapped, extent = _wrapped_text(args, local_width, height)
                    calls[index] = (name, {**wrapped, "insertion_point": [view_bounds[0], cursor]})
                    _extend_levels(edges, _text_box(calls[index][1]))
                    # AutoCAD font fallback can add an extra line to short notes.
                    cursor -= max(extent + height * 0.8, height * 3.5)
                    local_notes.add(index)
        levels.append((edges, cursor))
        if geometry:
            view_areas.append((edges["left"], min(edges["bottom"], cursor), edges["right"], edges["top"]))

    title_y = max([top, *[edges["top"] for edges, _ in levels]]) + gap
    notes_bottom = min([bottom, *[cursor for _, cursor in levels]])
    titles, notes = [], []
    for index, (name, args) in enumerate(calls):
        if name == "text_create" and (auto or index in generated_indexes) and index not in local_notes:
            role = str(args.get("layer")).upper()
            if role == "TITLE_BLOCK":
                titles.append(index)
            elif role == "TECHNICAL_NOTE":
                notes.append(index)
    for index in reversed(titles):
        height = size * (1.28 if index == titles[0] else 0.8)
        wrapped, extent = _wrapped_text(calls[index][1], note_width, height)
        top_y = title_y + extent
        if sheet_area and top_y > sheet_area[3]:
            raise ValueError("模板绘图区上方没有足够空间排版图名，请为图名登记模板字段或预留空白。")
        calls[index] = ("text_create", {**wrapped, "insertion_point": [sheet_left, top_y]})
        title_y = top_y + height * 0.45
    occupied = (min([left, *[edge["left"] for edge, _ in levels]]), notes_bottom,
                max([right, *[edge["right"] for edge, _ in levels]]),
                max([top, *[edge["top"] for edge, _ in levels]]))
    _sheet_notes(calls, notes, occupied, view_areas, title_y, gap, size, sheet_area,
                 allow_columns=auto and allow_note_columns)


def _has_annotations(calls):
    return any(name == "dimension_create" or _text_layer((name, args)) in LAYOUT_TEXT_LAYERS
               for name, args in calls)


def annotated_view_footprints(compiled, views):
    """Estimate the space used by each automatic view and its local annotation."""
    calls = compiled["calls"]
    if not _has_annotations(calls):
        return {}, None
    # Size the lettering from the largest view, independent of temporary gaps.
    groups = {view.id: [] for view in views}
    for call, owner in zip(calls, compiled["call_views"]):
        if owner in groups:
            groups[owner].append(call)
    view_bounds = {view_id: geometry_bounds(group) for view_id, group in groups.items()}
    if any(box is None for box in view_bounds.values()):
        return {}, None
    size = max(max(box[2] - box[0], box[3] - box[1]) for box in view_bounds.values()) / 108
    if size <= 0:
        return {}, None
    preview = {**compiled, "calls": list(calls), "requirements": []}
    footprints = {}
    arrange_annotations(preview, multiple_views=True, text_size=size, footprints=footprints)
    rectangles = {view_id: [box] for view_id, box in view_bounds.items()}
    for index, (call, view_id) in enumerate(zip(preview["calls"], preview["call_views"])):
        if view_id not in rectangles:
            continue
        name, args = call
        if name == "text_create" and _text_layer(call) != "TITLE_BLOCK":
            rectangles[view_id].append(_text_box(args))
        elif name == "dimension_create":
            first, second, *locations = args["points"]
            rectangles[view_id].extend((x - size, y - size, x + size, y + size)
                                       for x, y, *_ in locations)
            for x, y in _oblique_ends(args) or []:
                rectangles[view_id].append((x-size, y-size, x+size, y+size))
            if index in footprints:
                rectangles[view_id].append(footprints[index])
            elif text := args.get("text_position"):
                x, y = text[:2]
                rectangles[view_id].append((x - size, y - size, x + size, y + size))
            if args["kind"] in {"aligned", "rotated"}:
                if args["kind"] == "rotated":
                    x, y = math.cos(args["rotation"]), math.sin(args["rotation"])
                else:
                    x, y = second[0] - first[0], second[1] - first[1]
                length = math.hypot(x, y)
                if length and min(abs(x), abs(y)) <= length * 1e-9:
                    label, _ = _dimension_footprint(args, 1 if abs(x) > abs(y) else 0, size)
                    rectangles[view_id].append(label)
    return {view.id: tuple(
        (min if side < 2 else max)(box[side] for box in rectangles[view.id]) - view.origin_point[side % 2]
        for side in range(4)
    ) for view in views}, size


def sheet_fit_scale(compiled, text_size):
    """Compare automatic layouts using the space left after adding annotations."""
    arranged = {**compiled, "calls": list(compiled["calls"]), "requirements": []}
    arrange_annotations(arranged, multiple_views=True, text_size=text_size)
    left, bottom, right, top = geometry_bounds(arranged["calls"])
    bounds = {"left": left, "bottom": bottom, "right": right, "top": top}
    for name, args in arranged["calls"]:
        if name == "text_create":
            _extend_levels(bounds, _text_box(args))
        elif name == "dimension_create":
            for x, y in args["points"]:
                _extend_levels(bounds, (x - text_size, y - text_size, x + text_size, y + text_size))
    dimensions = sorted((bounds["right"] - bounds["left"], bounds["top"] - bounds["bottom"]))
    return max(dimensions[0] / 210, dimensions[1] / 297)


def arrange_annotations(compiled, *, multiple_views=False, sheet_area=None, sheet_layout=False,
                        generated_only=None, text_size=None, repair_saved_dimensions=False, allow_note_columns=True,
                        footprints=None, fit_dimensions=False):
    calls = compiled["calls"]
    bounds = geometry_bounds(calls)
    if bounds is None or not _has_annotations(calls):
        return
    auto_diameters = [key for key, (name, args) in zip(compiled.get("call_outputs", []), calls)
                      if name == "dimension_create" and args["kind"] == "diametric" and "text_position" not in args]
    left, bottom, right, top = bounds
    span = max(right - left, top - bottom)
    if not span:
        return
    size = text_size if text_size is not None else (span / 108 if multiple_views else span * 0.016)
    _spread_diameters(compiled, size)
    gap = (2 if multiple_views else 3) * size
    if multiple_views or sheet_area or sheet_layout or generated_only is not None:
        groups = {}
        for index, view_id in enumerate(compiled["call_views"]):
            groups.setdefault(view_id, []).append(index)
        indexes = None if generated_only is None else {index for index, output in enumerate(compiled["call_outputs"])
                                                       if output in generated_only}
        _place_multiview_text(calls, groups, bounds, size, gap, sheet_area=sheet_area, generated_indexes=indexes,
                             allow_note_columns=allow_note_columns, footprints=footprints, fit_dimensions=fit_dimensions,
                             placements=compiled.get("dimension_placements"))
        _add_layout_requirement(compiled, repair_saved_dimensions, auto_diameters)
        return
    levels = _arrange_dimensions(calls, range(len(calls)), bounds, size, gap, move=True,
                                 placements=compiled.get("dimension_placements"))
    _reserve_fixed_text(calls, (i for i, call in enumerate(calls) if _text_layer(call) not in LAYOUT_TEXT_LAYERS), levels)
    middle = (left + right) / 2
    lower = levels["bottom"] - gap
    titles = levels["top"] + gap
    for role, height, centered in (("TITLE_BLOCK", 1.35 * size, True), ("VIEW_LABEL", size, True),
                                    ("TECHNICAL_NOTE", 0.85 * size, False)):
        for index, (name, args) in enumerate(calls):
            if name != "text_create" or str(args.get("layer")).upper() != role:
                continue
            y = titles if role == "TITLE_BLOCK" else lower
            calls[index] = (name, {**args, "height": height, "insertion_point": [middle if centered else left, y],
                                    **({"alignment": "center"} if centered else {})})
            if role == "TITLE_BLOCK":
                titles += 2 * height
            else:
                lower -= 2 * height

    _add_layout_requirement(compiled, repair_saved_dimensions, auto_diameters)


def _add_layout_requirement(compiled, repair_saved_dimensions, auto_diameters):
    compiled["requirements"].append({
        "id": "__auto_layout", "kind": "annotation_check", "source": "标注与文字布局",
        "severity": "warning", "expected": {"layout": "文字与尺寸标注留有独立空间，尺寸有可读字号"},
    })
    if repair_saved_dimensions:
        settings = compiled["requirements"][-1]["expected"]
        settings["repair_saved_dimensions"] = True
        if compiled.get("dimension_placements"):
            settings["fixed_dimensions"] = [compiled["call_outputs"][i] for i in compiled["dimension_placements"]]
            settings["side_dimensions"] = [compiled["call_outputs"][i] for i, placement
                                           in compiled["dimension_placements"].items() if placement != "fixed"]
        if auto_diameters:
            settings["auto_diameters"] = auto_diameters


def _line_crosses_label(line, box):
    first, second = line
    lo, hi = 0, 1
    for axis in (0, 1):
        delta = second[axis] - first[axis]
        if abs(delta) < 1e-9:
            if not box[axis] < first[axis] < box[axis + 2]:
                return False
        else:
            a, b = sorted((edge - first[axis]) / delta for edge in (box[axis], box[axis + 2]))
            lo, hi = max(lo, a), min(hi, b)
    return hi - lo > 1e-7


def _outside_leader_issue(graphics, size, shared):
    """Use saved dimension graphics, not the requested AutoCAD style."""
    points = graphics.get("witnesses", [])
    if len(points) != 2:
        return "缺少直径端点"
    center, radius, angle = _diameter_axis(points)
    unit = (math.cos(angle), math.sin(angle))
    found = False
    center_lines = 0
    for line in graphics.get("annotation_lines", []):
        if max(math.dist(center, point) for point in line) <= 1.5 * size:
            if shared:
                return "重复绘制同心标记"
            center_lines += 1
            continue
        vectors = [(x - center[0], y - center[1]) for x, y in line]
        if any(abs(x * unit[1] - y * unit[0]) > 1e-5 for x, y in vectors):
            continue
        lo, hi = sorted(x * unit[0] + y * unit[1] for x, y in vectors)
        if lo < 0 < hi:
            return "直径线仍贯穿圆心"
        if radius - 1e-5 <= min(abs(lo), abs(hi)) <= radius + 2 * size and hi - lo > 1e-6:
            found = True
    if not found:
        return "未找到圆外直径引线"
    if not shared and center_lines < 2:
        return "缺少同心标记"
    return None


def straight_edges(name, shape):
    if name == "draw_line" and "start" in shape and "end" in shape:
        yield shape["start"], shape["end"]
    elif name == "draw_polyline" and shape.get("vertices"):
        for a, b, bulge in profile_segments(shape["vertices"], shape.get("closed"), shape.get("bulges")):
            if not bulge:
                yield a, b


def check_saved_annotations(calls, outputs, inspected_by_output, geometry_by_output):
    checked = []
    notes = []
    labels = []
    dimension_lines = []
    geometry_lines = []
    circles = {}
    axes = {}
    for output, (name, args) in zip(outputs, calls):
        entity = inspected_by_output.get(output, {})
        shape = geometry_by_output.get(output, {})
        if name == "draw_circle" and "center" in shape and "radius" in shape:
            circles[output] = shape
        geometry_lines.extend((output, line) for line in straight_edges(name, shape))
        if name == "dimension_create" and "annotation_scale" in args:
            if not entity.get("measurement") or not entity.get("dimension_scale"):
                notes.append(f"{output} 无法确认尺寸数值或标注比例")
            graphics = geometry_by_output.get(output, {})
            if args.get("diameter_layout"):
                issue = _outside_leader_issue(graphics, args["annotation_scale"] * 2.5,
                                              args["diameter_layout"] == "outside_shared_center")
                if issue:
                    notes.append(f"{output} {issue}")
            if args.get("kind") == "diametric" and len(graphics.get("witnesses", [])) == 2:
                axis = _diameter_axis(graphics["witnesses"])
                size = args["annotation_scale"] * 2.5
                for key, (other, height) in axes.items():
                    if _crowded_axes(axis, other, max(height, size)):
                        notes.append(f"{output} 与 {key} 的同心直径标注方向过近")
                axes[output] = axis, size
            if not graphics.get("label_boxes"):
                notes.append(f"{output} 无法读取保存后的尺寸文字范围")
            for box in graphics.get("label_boxes", []):
                labels.append((output, box))
            dimension_lines.append((output, graphics.get("annotation_lines", [])))
        if name == "text_create" and _text_layer((name, args)) not in LAYOUT_TEXT_LAYERS and entity.get("bounds"):
            lower, upper = entity["bounds"]
            labels.append((output, (*lower[:2], *upper[:2])))
        if _text_layer((name, args)) in LAYOUT_TEXT_LAYERS:
            if not entity or not entity.get("bounds"):
                notes.append(f"{output} 无法读取文字范围")
            else:
                checked.append(output)
    seen = set()
    for output in checked:
        seen.add(output)
        lower, upper = inspected_by_output[output]["bounds"]
        for other, entity in inspected_by_output.items():
            if other in seen or not entity.get("bounds"):
                continue
            a, b = entity["bounds"]
            if all(min(upper[i], b[i]) - max(lower[i], a[i]) > 1e-7 for i in (0, 1)):
                # An oblique dimension's bounds include large empty corners.
                # Keep the conservative check if native graphics are incomplete.
                shape = geometry_by_output.get(other, {})
                lines = shape.get("annotation_lines")
                boxes = shape.get("label_boxes")
                if (shape.get("axis") == "aligned" and lines and boxes
                        and any(abs(a[0]-b[0]) > 1e-7 and abs(a[1]-b[1]) > 1e-7 for a, b in lines)):
                    box = (*lower[:2], *upper[:2])
                    if not (any(_boxes_intersect(box, area) for area in boxes)
                            or any(_line_crosses_label(line, box) for line in lines)):
                        continue
                notes.append(f"{output} 与 {other} 的范围重叠")
    for index, (output, box) in enumerate(labels):
        for other, area in labels[index + 1:]:
            if other != output and _boxes_intersect(box, area):
                notes.append(f"{output} 与 {other} 的文字重叠")
        if output in axes:
            for other, circle in circles.items():
                if _near_circle(box, circle, axes[output][1] * 0.4):
                    notes.append(f"{output} 的直径文字与 {other} 圆周间距不足")
        for other, line in geometry_lines:
            if other != output and _line_crosses_label(line, box):
                notes.append(f"{other} 的几何线穿过 {output} 的文字")
        for other, lines in dimension_lines:
            if other != output and any(_line_crosses_label(line, box) for line in lines):
                notes.append(f"{other} 的标注线穿过 {output} 的文字")
    return not notes, notes or "已核对标注数值、比例、文字范围及原生标注线"
