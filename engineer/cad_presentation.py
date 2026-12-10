"""Placement and preflight checks for generated two-dimensional views."""

import math
from textwrap import wrap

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


def place_view_origins(views, bounds, projections, *, sheet_area=None):
    """Lay out view footprints while retaining explicit anchors and projected axes."""
    def translated(box, origin):
        return tuple(value + origin[index % 2] for index, value in enumerate(box))

    def direction(view):
        return view.direction if isinstance(view.direction, str) else view.kind.casefold()

    positions = {key: list(view.origin) for key, view in views.items() if view.origin is not None}
    occupied = {key: translated(bounds[key], origin) for key, origin in positions.items()}
    pinned = bool(positions)
    # The clearance is proportional to view geometry, in the drawing's own units.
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


def _arrange_dimensions(calls, indexes, bounds, size, gap, *, move):
    left, bottom, right, top = bounds
    edges = {"left": left, "right": right, "bottom": bottom, "top": top}
    levels = edges.copy()
    lanes = {side: [] for side in edges}
    dimensions = [index for index in indexes if calls[index][0] == "dimension_create"]
    if move:
        # Keep shorter measurements inside the overall dimensions on each side.
        dimensions.sort(key=lambda index: math.dist(*calls[index][1]["points"][:2]))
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
                begin, end = sorted((first[1 - axis], second[1 - axis]))
                side_lanes = lanes[side]
                for lane, spans in enumerate(side_lanes):
                    if not any(begin < last - 1e-7 and start < end - 1e-7 for start, last in spans):
                        break
                else:
                    lane = len(side_lanes)
                    side_lanes.append([])
                side_lanes[lane].append((begin, end))
                point[axis] = edges[side] + (-gap if side == low else gap) * (lane + 1)
                args["points"] = [first, second, point]
        for x, y in [*args["points"][2:], *([args["text_position"]] if "text_position" in args else [])]:
            levels["left"], levels["right"] = min(levels["left"], x), max(levels["right"], x)
            levels["bottom"], levels["top"] = min(levels["bottom"], y), max(levels["top"], y)
        calls[index] = (name, args)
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
        _, y = args["insertion_point"]
        height = args["height"]
        if "width" in args:
            # Wrapped text uses a top-left anchor, plain text a baseline.
            _, extent = _wrapped_text(args, max(args["width"], height * 1.2), height)
            low, high = y - extent, y
        else:
            low, high = y - 0.4 * height, y + 1.5 * height
        levels["bottom"] = min(levels["bottom"], low)
        levels["top"] = max(levels["top"], high)


def _text_layer(call):
    name, args = call
    return str(args.get("layer")).upper() if name == "text_create" else ""


def _place_multiview_text(calls, groups, bounds, size, gap, *, sheet_area=None, generated_indexes=None):
    left, bottom, right, top = bounds
    safe_width = (sheet_area[2] - sheet_area[0]) if sheet_area else (right - left)
    note_width = safe_width - 2 * gap if sheet_area else max(safe_width - 2 * gap, size * 8)
    auto = generated_indexes is None
    sheet_left = sheet_area[0] + gap if sheet_area else left
    levels = []
    local_notes = set()
    for view_id, indexes in groups.items():
        view_bounds = geometry_bounds(calls[i] for i in indexes) or bounds
        edges = _arrange_dimensions(calls, indexes, view_bounds, size if auto else None, gap,
                                    move=auto and not sheet_area)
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
                cursor -= 1.5 * size
        if auto and view_id:
            local_width = max(view_bounds[2] - view_bounds[0], size * 8)
            for index in indexes:
                name, args = calls[index]
                if name == "text_create" and str(args.get("layer")).upper() == "TECHNICAL_NOTE":
                    height = size * 0.8
                    wrapped, extent = _wrapped_text(args, local_width, height)
                    calls[index] = (name, {**wrapped, "insertion_point": [view_bounds[0], cursor]})
                    # AutoCAD font fallback can add an extra line to short notes.
                    cursor -= max(extent + height * 0.8, height * 3.5)
                    local_notes.add(index)
        levels.append((edges, cursor))

    title_y = max([top, *[edges["top"] for edges, _ in levels]]) + gap
    notes_y = min([bottom, *[cursor for _, cursor in levels]]) - gap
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
    for index in notes:
        height = size * 0.8
        wrapped, extent = _wrapped_text(calls[index][1], note_width, height)
        next_y = notes_y - extent
        if sheet_area and next_y < sheet_area[1]:
            raise ValueError("模板绘图区下方没有足够空间排版技术说明，请预留说明区或调整视图位置。")
        calls[index] = ("text_create", {**wrapped, "insertion_point": [sheet_left, notes_y]})
        notes_y = next_y - height * 0.45


def arrange_annotations(compiled, *, multiple_views=False, sheet_area=None, sheet_layout=False, generated_only=None):
    calls = compiled["calls"]
    bounds = geometry_bounds(calls)
    if bounds is None or not any(_text_layer(call) in LAYOUT_TEXT_LAYERS for call in calls):
        return
    left, bottom, right, top = bounds
    span = max(right - left, top - bottom)
    if not span:
        return
    size = span / 108 if multiple_views else span * 0.016
    gap = (2 if multiple_views else 3) * size
    if multiple_views or sheet_area or sheet_layout or generated_only is not None:
        groups = {}
        for index, view_id in enumerate(compiled["call_views"]):
            groups.setdefault(view_id, []).append(index)
        indexes = None if generated_only is None else {index for index, output in enumerate(compiled["call_outputs"])
                                                       if output in generated_only}
        _place_multiview_text(calls, groups, bounds, size, gap, sheet_area=sheet_area, generated_indexes=indexes)
        _add_layout_requirement(compiled)
        return
    levels = _arrange_dimensions(calls, range(len(calls)), bounds, size, gap, move=True)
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

    _add_layout_requirement(compiled)


def _add_layout_requirement(compiled):
    compiled["requirements"].append({
        "id": "__auto_layout", "kind": "annotation_check", "source": "空白图标注与文字布局",
        "severity": "warning", "expected": {"layout": "文字与尺寸标注留有独立空间，尺寸有可读字号"},
    })


def check_saved_annotations(calls, outputs, inspected_by_output):
    checked = []
    notes = []
    for output, (name, args) in zip(outputs, calls):
        entity = inspected_by_output.get(output)
        if name == "dimension_create" and "annotation_scale" in args:
            if not entity or not entity.get("measurement") or not entity.get("dimension_scale"):
                notes.append(f"{output} 无法确认尺寸数值或标注比例")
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
                notes.append(f"{output} 与 {other} 的范围重叠")
    return not notes, notes or "已核对标注数值、比例及图面文字范围"
