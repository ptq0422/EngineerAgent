"""Compile straight wall segments and hosted openings from one geometric definition."""

from collections import defaultdict
import math

from cad_plan_contract import CadPlanV2, HOSTED_OPENING_KINDS, _finite_point


WALL_KINDS = HOSTED_OPENING_KINDS | {"wall"}
EPSILON = 1e-7


def _length(value):
    return type(value) in {int, float} and math.isfinite(value) and abs(value) <= 1e8


def _wall_frame(wall):
    geometry = wall.geometry
    points = geometry.get("points")
    thickness = geometry.get("thickness")
    if (geometry.keys() - {"points", "thickness", "layer"} or not isinstance(points, list) or len(points) != 2
            or not all(_finite_point(point) and len(point) == 2 for point in points)
            or not _length(thickness) or thickness <= EPSILON):
        raise ValueError(f"墙段 {wall.id} 需要两个二维中心线点及正的 thickness，可指定 layer。")
    start, end = points
    length = math.dist(start, end)
    if length <= EPSILON:
        raise ValueError(f"墙段 {wall.id} 的起终点重合。")
    dx, dy = ((b - a) / length for a, b in zip(start, end))

    def project(along, across):
        return [start[0] + dx * along - dy * across, start[1] + dy * along + dx * across]

    return length, thickness / 2, project


def _rectangle(project, start, end, half):
    return [project(start, -half), project(end, -half), project(end, half), project(start, half)]


def _overlaps_rectangle(first, second):
    # Check along each rectangle's two edge axes. Touching is a valid wall junction.
    for box in (first, second):
        for i in (1, 3):
            size = math.dist(box[0], box[i])
            dx, dy = ((b - a) / size for a, b in zip(box[0], box[i]))
            a, b = [[dx * x + dy * y for x, y in polygon] for polygon in (first, second)]
            if min(max(a), max(b)) - max(min(a), min(b)) <= EPSILON:
                return False
    return True


def expand_hosted_openings(plan):
    """Return executable geometry while the authored plan retains its wall and opening features."""
    hosted = [feature for feature in plan.features if feature.kind.casefold() in WALL_KINDS]
    if not hosted:
        return plan, {}
    walls = {feature.id: feature for feature in hosted if feature.kind.casefold() == "wall"}
    frames = {key: _wall_frame(wall) for key, wall in walls.items()}
    outlines = {key: _rectangle(frame[2], 0, frame[0], frame[1]) for key, frame in frames.items()}
    openings = defaultdict(list)
    for feature in hosted:
        kind = feature.kind.casefold()
        if kind == "wall":
            continue
        g = feature.geometry
        wall_id = g.get("wall")
        wall = walls.get(wall_id) if isinstance(wall_id, str) else None
        if wall is None or feature.view != wall.view:
            raise ValueError(f"开口 {feature.id} 必须引用同一视图的 wall。")
        offset, width = g.get("offset"), g.get("width")
        length, half, project = frames[wall_id]
        if (not _length(offset) or not _length(width) or width <= EPSILON or offset <= EPSILON
                or offset + width >= length - EPSILON):
            raise ValueError(f"开口 {feature.id} 的 offset 与 width 须在墙段 {wall_id} 内保留两端墙体。")
        door = kind == "door_opening"
        keys = {"wall", "offset", "width", "layer", "dimension"} | ({"hinge", "swing"} if door else set())
        if (g.keys() - keys or type(g.get("dimension", door)) is not bool
                or (door and (g.get("hinge") not in ("start", "end") or g.get("swing") not in ("left", "right")))):
            raise ValueError(f"开口 {feature.id} 参数无效。门需要 hinge=start/end 和 swing=left/right，dimension 为布尔值。")
        gap = _rectangle(project, offset, offset + width, half)
        if any(other_id != wall_id and walls[other_id].view == wall.view and _overlaps_rectangle(gap, other)
               for other_id, other in outlines.items()):
            raise ValueError(f"开口 {feature.id} 被同视图的其他墙段挡住。")
        openings[wall_id].append((offset, offset + width, feature))

    data = plan.model_dump()
    data["features"] = [feature.model_dump() for feature in plan.features if feature.kind.casefold() not in WALL_KINDS]
    verified = {}

    def geometry(owner, suffix, points, layer, bulges=None):
        key = f"{owner.id}.{suffix}"
        info = {"points": points, "layer": layer}
        if bulges:
            info.update(bulges=bulges, closed=False)
        data["features"].append({"id": key, "kind": "polyline" if bulges else "line", "view": owner.view, "geometry": info})
        return key

    for key, wall in walls.items():
        length, half, project = frames[key]
        layer = wall.geometry.get("layer") or "WALL"
        cursor = 0
        wall_outputs = []

        def wall_piece(index, start, end):
            return [geometry(wall, f"{side}_{index}", [project(start, across), project(end, across)], layer)
                    for side, across in (("right", -half), ("left", half))]

        for index, (start, end, opening) in enumerate(sorted(openings[key], key=lambda item: item[0]), 1):
            if start - cursor <= EPSILON:
                raise ValueError(f"墙段 {key} 的开口 {opening.id} 与前一个开口重叠或没有间隔。")
            wall_outputs.extend(wall_piece(index, cursor, start))
            cursor = end
            jambs = [geometry(opening, side, [project(pos, -half), project(pos, half)], layer)
                     for side, pos in (("start_jamb", start), ("end_jamb", end))]
            g = opening.geometry
            door = opening.kind.casefold() == "door_opening"
            symbol_layer = g.get("layer") or ("DOOR" if door else "WINDOW")
            if door:
                hinge, strike = (start, end) if g["hinge"] == "start" else (end, start)
                sign = 1 if g["swing"] == "left" else -1
                pivot = project(hinge, sign * half)
                tip = project(hinge, sign * (half + end - start))
                bulge = math.tan(math.pi / 8) * sign * (1 if hinge == start else -1)
                symbols = [geometry(opening, "leaf", [pivot, tip], symbol_layer),
                           geometry(opening, "swing", [project(strike, sign * half), tip], symbol_layer, [bulge])]
            else:
                symbols = [geometry(opening, side, [project(start, offset), project(end, offset)], symbol_layer)
                           for side, offset in (("glazing_a", -half / 3), ("glazing_b", half / 3))]
            verified[opening.id] = (opening.view, [*jambs, *symbols])
            if g.get("dimension", door):
                side = "end" if door and g["swing"] == "left" else "start"
                a, b = project(start, 0), project(end, 0)
                axis = "x" if abs(a[1] - b[1]) <= EPSILON else "y" if abs(a[0] - b[0]) <= EPSILON else "aligned"
                data["operations"].append({"id": f"{opening.id}.width", "kind": "anchored_dimension",
                    "inputs": {"view": opening.view, "anchors": [f"{jamb}:{side}" for jamb in jambs]},
                    "parameters": {"axis": axis}})
        wall_outputs.extend(wall_piece(len(openings[key]) + 1, cursor, length))
        wall_outputs.extend(geometry(wall, suffix, [project(pos, -half), project(pos, half)], layer)
                            for suffix, pos in (("start_cap", 0), ("end_cap", length)))
        verified[key] = (wall.view, wall_outputs)
    return CadPlanV2.model_validate(data), verified
