"""Resolve associative vertices against straight and circular edges in one CAD view."""

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from cad_geometry_checks import arc_candidates, arc_parameters


class PlanPointLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    vertex: int = Field(ge=0, le=1000)
    source: str = Field(min_length=1, max_length=100)
    segment: int = Field(ge=0, le=1000)
    axis: Literal["x", "y"] | None = Field(
        default=None, description="需保留的定位坐标轴。省略时接到指定边上最近的点。",
    )


def _points(feature):
    geometry = feature.geometry
    if feature.kind in {"line", "edge"}:
        return geometry.get("points") or [geometry["start"], geometry["end"]], False
    if feature.kind not in {"polyline", "profile", "boundary", "plate", "support"}:
        raise ValueError(f"图元 {feature.id} 不支持直边顶点链接。")
    points = geometry.get("points") or geometry.get("vertices")
    if not points:
        raise ValueError(f"图元 {feature.id} 缺少可链接顶点。")
    return points, geometry.get("closed", feature.kind != "polyline")


def _anchor(feature, index):
    name = ("start", "end")[index] if feature.kind in {"line", "edge"} else f"vertex.{index}"
    return f"{feature.id}:{name}"


def _locate_on_edge(seed, a, b, bulge, axis, link_id):
    chord = math.dist(a, b)
    if chord <= 1e-9:
        raise ValueError(f"几何链接 {link_id} 的来源边端点重合。")
    if axis is None:
        if bulge:
            candidates = arc_candidates(a, b, bulge, (), toward=seed)
            return list(min((a, b, *candidates), key=lambda point: math.dist(seed, point)))
        direction = [(second - first) / chord for first, second in zip(a, b)]
        along = sum((coordinate - start) * step for coordinate, start, step in zip(seed, a, direction))
        along = min(chord, max(0, along))
        return [start + step * along for start, step in zip(a, direction)]
    station = seed[axis]
    if not bulge:
        run = b[axis] - a[axis]
        if abs(run) < 1e-9:
            raise ValueError(f"几何链接 {link_id} 的边不能沿所选轴定位，请换轴。")
        along = (station - a[axis]) / run
        if -1e-9 <= along <= 1 + 1e-9:
            point = [a[i] + (b[i] - a[i]) * along for i in (0, 1)]
            point[axis] = station
            return point
    else:
        cx, cy, radius, _, _ = arc_parameters(a, b, bulge)
        center = [cx, cy]
        offset = abs(station - center[axis])
        if offset <= radius + 1e-9:
            delta = math.sqrt(max(0, radius - offset) * (radius + offset))
            candidates = [p for p in (a, b) if abs(p[axis] - station) <= 1e-9]
            for cross in (center[1 - axis] - delta, center[1 - axis] + delta):
                point = [station, cross] if axis == 0 else [cross, station]
                if arc_candidates(a, b, bulge, (), toward=point):
                    candidates.append(point)
            if candidates:
                return list(min(candidates, key=lambda point: math.dist(seed, point)))
    raise ValueError(f"几何链接 {link_id} 的定位点超出来源边。")


def resolve_point_links(plan):
    if not plan.point_links:
        return plan
    features = {item.id: item for item in plan.features}
    pending = list(plan.point_links)
    targets = {(link.target, link.vertex) for link in pending}
    if len(targets) != len(pending) or len({link.id for link in pending}) != len(pending):
        raise ValueError("几何链接 ID 或目标顶点重复。")

    rules = []
    while pending:
        unresolved = {item.target for item in pending}
        ready = [item for item in pending if item.source not in unresolved]
        if not ready:
            raise ValueError("几何链接存在循环引用。")
        for link in ready:
            target, source = features.get(link.target), features.get(link.source)
            if not target or not source or target.view != source.view:
                raise ValueError(f"几何链接 {link.id} 需要同一视图中已有的两个图元。")
            dest, _ = _points(target)
            edge, closed = _points(source)
            if link.vertex >= len(dest) or link.segment >= len(edge) - (not closed):
                raise ValueError(f"几何链接 {link.id} 引用的顶点或边序号无效。")
            following = (link.segment + 1) % len(edge)
            a, b = edge[link.segment], edge[following]
            axis = "xy".index(link.axis) if link.axis else None
            bulge = bulges[link.segment] if (bulges := source.geometry.get("bulges")) else 0
            updated = [list(point) for point in dest]
            updated[link.vertex] = _locate_on_edge(dest[link.vertex], a, b, bulge, axis, link.id)
            features[link.target] = target.model_copy(update={"geometry": {**target.geometry, "points": updated}})
            rules.append({"id": f"contact:{link.id}", "kind": "anchor_contact_relation", "view": target.view,
                          "expected": {"anchor": _anchor(target, link.vertex),
                                       "segment": [_anchor(source, link.segment), _anchor(source, following)],
                                       **({"follow_profile": True} if bulge else {})}})
            pending.remove(link)
    from cad_plan_contract import PlanRequirement

    retained = [rule for rule in plan.requirements if rule.id not in {item["id"] for item in rules}]
    return plan.model_copy(update={"features": list(features.values()),
                                   "requirements": [*retained, *map(PlanRequirement.model_validate, rules)]})

