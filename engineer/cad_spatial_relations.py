"""Spatial checks shared by CAD drafting and saved-DWG verification."""

import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError, model_validator

from cad_geometry_checks import EXTREMA, anchor_point, arc_candidates, arc_parameters, parse_anchor, profile_segments


class SpatialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Concentric(SpatialInput):
    circles: list[str] = Field(min_length=2)
    tolerance: FiniteFloat = Field(default=1e-6, ge=0)


class Containment(SpatialInput):
    anchor: str
    boundary: str


class Angle(SpatialInput):
    anchors: tuple[str, str]
    degrees: FiniteFloat | None = Field(default=None, ge=0, le=90)
    derive: bool = False
    reference_anchors: tuple[str, str] | None = None
    tolerance: FiniteFloat = Field(default=0.1, ge=0, le=10)

    @model_validator(mode="after")
    def validate_basis(self):
        if sum((self.degrees is not None, self.derive, self.reference_anchors is not None)) != 1:
            raise ValueError("角度验收应选一种依据：固定 degrees、derive=true 或 reference_anchors。")
        return self


def segment_angle(anchors, facts):
    a, b = (anchor_point(anchor, facts) for anchor in anchors)
    if math.dist(a, b) <= 1e-6:
        raise ValueError("测角点重合")
    return math.degrees(math.atan2(abs(b[1] - a[1]), abs(b[0] - a[0])))


class Contact(SpatialInput):
    anchor: str
    segment: tuple[str, str] | None = None
    circle: str | None = Field(default=None, min_length=1)
    tolerance: FiniteFloat = Field(default=0.1, ge=0)
    follow_profile: bool = False

    @model_validator(mode="after")
    def contact_target(self):
        if (self.segment is None) == (self.circle is None):
            raise ValueError("接合验收须指定 segment 或 circle 其中一项。")
        if self.circle and self.follow_profile:
            raise ValueError("follow_profile 只适用于轮廓边。")
        return self


class Span(SpatialInput):
    anchors: tuple[str, str]
    axis: Literal["x", "y"]
    sign: Literal[-1, 1] = 1


class Projection(SpatialInput):
    spans: tuple[Span, Span]
    compare_extent: bool = Field(default=False, strict=True)
    tolerance: FiniteFloat = Field(default=0.1, ge=0)


PathCoordinate = Annotated[FiniteFloat, Field(ge=-1e8, le=1e8)]


class PathClearance(SpatialInput):
    points: list[tuple[PathCoordinate, PathCoordinate]] = Field(min_length=2, max_length=40)
    obstacles: list[str] = Field(min_length=1, max_length=200)
    clearance: FiniteFloat = Field(default=0, ge=0, le=1e8)


SPATIAL_RULES = {
    "concentric_relation": Concentric,
    "anchor_containment_relation": Containment,
    "anchor_contact_relation": Contact,
    "segment_angle_relation": Angle,
    "projected_offset_relation": Projection,
    "path_clearance_relation": PathClearance,
}

def containment_requirement(output, point, region, view):
    return {"id": f"inside:{output}", "kind": "anchor_containment_relation", "view": view,
            "expected": {"anchor": f"{output}:{point}", "boundary": region}, "severity": "error"}


def spatial_outputs(kind, expected):
    if kind == "concentric_relation":
        return expected["circles"]
    if kind == "anchor_containment_relation":
        return [parse_anchor(expected["anchor"])[0], expected["boundary"]]
    if kind == "anchor_contact_relation":
        if expected.get("circle"):
            return [parse_anchor(expected["anchor"])[0], expected["circle"]]
        return [parse_anchor(anchor)[0] for anchor in (expected["anchor"], *expected["segment"])]
    if kind == "projected_offset_relation":
        return [parse_anchor(anchor)[0] for span in expected["spans"] for anchor in span["anchors"]]
    if kind == "segment_angle_relation":
        return [parse_anchor(anchor)[0] for anchor in (*expected["anchors"], *(expected.get("reference_anchors") or []))]
    return expected["obstacles"]


def bind_spatial_rule(rule, owners, views, facts):
    kind = rule["kind"]
    try:
        expected = SPATIAL_RULES[kind].model_validate(rule["expected"]).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        details = [".".join(map(str, err["loc"])) + " " + err["msg"] for err in exc.errors()]
        raise ValueError("验收参数有误：" + "；".join(details)) from exc
    outputs = spatial_outputs(kind, expected)
    missing = [ref for ref in outputs if ref not in owners]
    if missing:
        raise ValueError("找不到已编译的图元：" + "、".join(dict.fromkeys(missing)))

    def scale_in_view(refs, specified_view=None):
        owner = owners[refs[0]]
        if any(owners[ref] != owner for ref in refs) or (specified_view is not None and specified_view != owner):
            raise ValueError("同一组测量点和障碍物必须位于同一视图。")
        view = views.get(owner)
        return owner, view.scale if view and view.coordinate_space != "sheet" else 1

    if kind == "projected_offset_relation":
        if owners[outputs[0]] == owners[outputs[2]]:
            raise ValueError("投影对应验收需要两个不同视图。")
        for index, span in enumerate(expected["spans"]):
            _, span["scale"] = scale_in_view(outputs[index * 2:index * 2 + 2])
        return {**rule, "expected": expected}

    owner, scale = scale_in_view(outputs[:2] if kind == "segment_angle_relation" else outputs, rule["view"])
    if kind == "segment_angle_relation":
        if expected.get("reference_anchors"):
            scale_in_view(outputs[2:])
        if expected.pop("derive", False):
            expected["degrees"] = segment_angle(expected["anchors"], facts)
    if kind == "concentric_relation":
        if len(set(outputs)) != len(outputs) or any("radius" not in facts.get(key, {}) for key in outputs):
            raise ValueError("同心验收须引用同一视图内至少两个不同的圆。")
        expected["view_scale"] = scale
    if kind == "anchor_contact_relation":
        if expected.get("circle") and not {"center", "radius"} <= facts.get(expected["circle"], {}).keys():
            raise ValueError(f"接合对象 {expected['circle']} 必须是圆。")
        expected["tolerance"] *= scale
        expected["view_scale"] = scale
    if kind == "path_clearance_relation":
        view = views.get(owner)
        origin = view.origin_point if view and view.coordinate_space != "sheet" else None
        x, y = origin or (0, 0)
        expected["points"] = [[x + scale * u, y + scale * v] for u, v in expected["points"]]
        if any(math.dist(a, b) <= 1e-6 for a, b in zip(expected["points"], expected["points"][1:])):
            raise ValueError("通路相邻点必须不同。")
        expected["clearance"] *= scale
    return {**rule, "view": owner, "expected": expected}


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    if not length:
        return math.dist(point, a)
    along = min(1, max(0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length))
    return math.dist(point, (a[0] + along * dx, a[1] + along * dy))


def _segment_distance(a, b, c, d):
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
        return 0
    return min(_point_segment_distance(a, c, d), _point_segment_distance(b, c, d),
               _point_segment_distance(c, a, b), _point_segment_distance(d, a, b))

def simple_polygon(points):
    edges = list(zip(points, points[1:] + points[:1]))
    return not any(_segment_distance(a, b, c, d) <= 1e-9
                   for i, (a, b) in enumerate(edges)
                   for c, d in edges[i + 2:len(edges) - (i == 0)])


def _segment_arc_distance(a, b, start, end, bulge):
    cx, cy, radius, _, _ = arc_parameters(start, end, bulge)
    length = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    along = (cx - a[0]) * ux + (cy - a[1]) * uy
    normal = (cx - a[0]) * -uy + (cy - a[1]) * ux
    if abs(normal) <= radius:
        offset = math.sqrt(max(0, (radius - abs(normal)) * (radius + abs(normal))))
        for station in (along - offset, along + offset):
            if 0 <= station <= length:
                angle = math.atan2(a[1] + station * uy - cy, a[0] + station * ux - cx)
                if arc_candidates(start, end, bulge, (angle,)):
                    return 0

    # Without an intersection the nearest pair must touch an endpoint, or
    # the line and circle must share a normal with both points on their spans.
    normal_angle = math.atan2(ux, -uy)
    candidates = [start, end, *arc_candidates(start, end, bulge, (normal_angle, normal_angle + math.pi))]
    for endpoint in (a, b):
        candidates.extend(arc_candidates(start, end, bulge, (), toward=endpoint))
    return min(_point_segment_distance(point, a, b) for point in candidates)


def _blocked(a, b, shape, clearance, profile_clearance):
    if {"center", "radius"} <= shape.keys():
        return _point_segment_distance(shape["center"], a, b) <= shape["radius"] + clearance + 1e-6
    if {"start", "end"} <= shape.keys():
        segments = [(shape["start"], shape["end"], 0)]
    elif len(shape.get("vertices", ())) >= 2:
        segments = profile_segments(shape["vertices"], shape.get("closed", False), shape.get("bulges"))
        if shape.get("closed") and (profile_clearance(a, shape)[0] or profile_clearance(b, shape)[0]):
            return True
    else:
        raise ValueError("通路障碍须为线段、多段线或圆。")
    return any((_segment_arc_distance(a, b, c, d, bulge) if abs(bulge) * math.dist(c, d) > 1e-6
                else _segment_distance(a, b, c, d)) <= clearance + 1e-6 for c, d, bulge in segments)


def _projected_offsets(span, facts, compare_extent):
    datum, target = span["anchors"]
    axis = span["axis"]
    index = "xy".index(axis)
    origin = anchor_point(datum, facts)[index]

    def offset(ref):
        return (anchor_point(ref, facts)[index] - origin) * span["sign"] / span["scale"]

    position = offset(target)
    if not compare_extent:
        return position, None
    # Measure the actual outline, including arc extrema. Reflection reverses
    # near/far in sheet coordinates, so sort only after mapping to model space.
    feature, _ = parse_anchor(target)
    low, high = sorted(offset(f"{feature}:{end}_{axis}") for end in ("min", "max"))
    return position, (low, high, high - low)


def evaluate_spatial(rule, facts, profile_clearance):
    expected = rule["expected"]
    kind = rule["kind"]
    try:
        if kind == "concentric_relation":
            circles = expected["circles"]
            for key in circles:
                if not {"center", "radius"} <= facts.get(key, {}).keys():
                    return False, f"缺少圆 {key} 或图元类型不符"
            # Check the farthest pair, including circles on opposite sides of the first center.
            distance, first, second = max(
                (math.dist(facts[a]["center"], facts[b]["center"]), a, b)
                for index, a in enumerate(circles) for b in circles[index + 1:]
            )
            deviation = distance / expected["view_scale"]
            limit = expected["tolerance"]
            return deviation <= limit + 1e-9, (
                f"{len(circles)} 个圆，最大圆心距 {deviation:.8g}（{first}、{second}），允许 {limit:g}")
        if kind == "anchor_contact_relation":
            point = anchor_point(expected["anchor"], facts)
            if circle := expected.get("circle"):
                shape = facts[circle]
                if not {"center", "radius"} <= shape.keys():
                    return False, f"接合对象 {circle} 缺少圆心或半径"
                gap = abs(math.dist(point, shape["center"]) - shape["radius"])
                return gap <= expected["tolerance"] + 1e-9, (
                    f"{expected['anchor']} 距 {circle} 圆周 {gap / expected['view_scale']:.8g}")
            a, b = (anchor_point(anchor, facts) for anchor in expected["segment"])
            if math.dist(a, b) <= 1e-6:
                return False, "接合边的两个端点重合"
            distance = _point_segment_distance(point, a, b)
            if expected.get("follow_profile"):
                (source, begin), (other, end) = (parse_anchor(ref) for ref in expected["segment"])
                profile = facts.get(source, {})
                vertices = profile.get("vertices", [])
                segments = list(profile_segments(vertices, profile.get("closed"), profile.get("bulges")))
                index = int(begin[7:]) if begin.startswith("vertex.") else -1
                if (source != other or not 0 <= index < len(segments)
                        or end != f"vertex.{(index + 1) % len(vertices)}"):
                    return False, "接合边没有引用同一轮廓的相邻顶点"
                bulge = segments[index][2]
                if bulge:
                    candidates = arc_candidates(a, b, bulge, (), toward=point)
                    distance = min(math.dist(point, candidate) for candidate in (a, b, *candidates))
            return distance <= expected["tolerance"], f"定位点距接合边 {distance / expected['view_scale']:.3f}"
        if kind == "anchor_containment_relation":
            point = anchor_point(expected["anchor"], facts)
            boundary = facts[expected["boundary"]]
            if {"center", "radius"} <= boundary.keys():
                inside = math.dist(point, boundary["center"]) <= boundary["radius"] + 1e-6
            elif boundary.get("closed") and len(boundary.get("vertices", ())) >= 2:
                inside, distance = profile_clearance(point, boundary)
                inside = inside or distance <= 1e-6
            else:
                return False, f"{expected['boundary']} 缺少闭合边界"
            return inside, f"{expected['anchor']} {'位于' if inside else '未落入'} {expected['boundary']}"
        if kind == "segment_angle_relation":
            degrees = segment_angle(expected["anchors"], facts)
            reference = expected.get("reference_anchors")
            required = segment_angle(reference, facts) if reference else expected["degrees"]
            label = "基准边" if reference else "要求"
            return abs(degrees - required) <= expected["tolerance"], f"{label} {required:g}°，实测 {degrees:.2f}°"
        if kind == "projected_offset_relation":
            compare_extent = expected.get("compare_extent", False)
            (a, first), (b, second) = [
                _projected_offsets(span, facts, compare_extent) for span in expected["spans"]
            ]
            error = abs(a - b)
            detail = f"两视图距各自基准分别为 {a:.10g} 与 {b:.10g}"
            if compare_extent:
                errors = [abs(x - y) for x, y in zip(first, second, strict=True)]
                error = max(error, *errors)
                detail += (f"，投影区间 [{first[0]:.10g}, {first[1]:.10g}] 与 "
                           f"[{second[0]:.10g}, {second[1]:.10g}]，跨度 {first[2]:.10g} 与 {second[2]:.10g}")
            if error <= expected["tolerance"]:
                return True, detail
            detail += f"，偏差 {error:.6g}，允许偏差 {expected['tolerance']:g}"
            for span in expected["spans"]:
                for ref in span["anchors"]:
                    output, point = parse_anchor(ref)
                    vertices = facts[output].get("vertices")
                    if point not in EXTREMA or not vertices:
                        continue
                    axis, sign = EXTREMA[point]
                    edge = max(sign * vertex[axis] for vertex in vertices)
                    overrun = (sign * anchor_point(ref, facts)[axis] - edge) / span["scale"]
                    if overrun > 1e-7:
                        detail += f"。{ref} 的圆弧比顶点外廓多出 {overrun:.6g}"
            return False, detail
        points = expected["points"]
        for ref in expected["obstacles"]:
            shape = facts[ref]
            if any(_blocked(a, b, shape, expected["clearance"], profile_clearance) for a, b in zip(points, points[1:])):
                return False, f"通路与 {ref} 相交或净距不足"
        return True, f"通路已核对 {len(expected['obstacles'])} 个障碍"
    except KeyError as exc:
        return False, f"图纸缺少对象 {exc.args[0]}"
    except ValueError as exc:
        return False, str(exc)

