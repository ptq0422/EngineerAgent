"""Build read-only follow-up queries and extract evidence from their results."""

import math
import re
from collections import Counter, defaultdict
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, field_validator


class ProbeRay(BaseModel):
    origin: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    direction: tuple[FiniteFloat, FiniteFloat, FiniteFloat]

    @field_validator("direction")
    @classmethod
    def unit_vector(cls, vector):
        length = math.hypot(*vector)
        if not math.isfinite(length) or length == 0:
            raise ValueError("方向必须是非零向量")
        return tuple(component / length for component in vector)


class MeasurementProbe(BaseModel):
    model: str
    requirements: list[str | int]
    sections: list[Literal["cylinders", "circular_edges", "bore_profiles", "planes", "features"]] = Field(default_factory=list)
    rays: list[ProbeRay] = Field(default_factory=list, max_length=24)


def supplemental_requests(probes, remaining, targets, *, previous=None):
    sections, rays = defaultdict(set), defaultdict(dict)
    for probe in probes:
        if probe.model in targets and any(requirement in remaining for requirement in probe.requirements):
            sections[probe.model].update(probe.sections)
            for ray in probe.rays:
                key = (ray.origin, tuple(round(value, 10) for value in ray.direction))
                if key not in rays[probe.model]:
                    rays[probe.model][key] = {**ray.model_dump(), "node": f"ray-{len(rays[probe.model]) + 1}"}

    for model, target in targets.items():
        queries = {}
        parts = sections[model]
        path = target["reference"]["path"]
        if len(targets) == 1 and path.casefold().endswith(".sldprt"):
            roles = {row.get("evidence_kind") or "" for row in remaining.values()}
            if "keyway_count" in roles:
                parts.add("bore_profiles")
            if roles & {"through_hole_count", "shaft_bore_count"}:
                parts.update(("cylinders", "circular_edges"))
            if roles & {"axis", "radial_extension", "slot_side"} or any(role.startswith("position_") for role in roles):
                parts.add("cylinders")
            if roles & {"point", "angular_spacing"} or any(role.startswith("position_") for role in roles):
                parts.add("circular_edges")
        cached = (previous or {}).get(path, {})
        if "bore_profiles" in parts:
            parts.update(("cylinders", "circular_edges"))
        if "faces" in cached.get("topology", {}):
            parts.discard("cylinders")
        if "edges" in cached.get("topology", {}):
            parts.discard("circular_edges")
        parts.difference_update(cached.keys())
        topology = {**({"faces": {"type": "cylinder", "limit": 2000}} if "cylinders" in parts else {}),
                    **({"edges": {"curve": "circle", "limit": 2000}} if "circular_edges" in parts else {})}
        if topology:
            queries["topology", None] = ("inspect_geometry", {"input_data": {"bodies": False, **topology}}, (), None)
        if "planes" in parts:
            queries["planes", None] = ("list_faces", {"input_data": {"type": "plane", "limit": 2000}}, (), None)
        prior = cached.get("batch", [])
        seen = {(ray["origin"], tuple(round(value, 10) for value in ray["direction"])) for ray in prior}
        batch = [ray for key, ray in rays[model].items() if key not in seen][:24]
        last_node = max((int(ray["node"][4:]) for ray in prior if re.fullmatch(r"ray-\d+", ray.get("node", ""))),
                        default=len(prior))
        for index, ray in enumerate(batch, last_node + 1):
            ray["node"] = f"ray-{index}"
        if batch:
            queries["rays", None] = ("list_ray_hits_batch", {"input_data": {"rays": batch}}, ("rays",), None)
        if queries or "features" in parts:
            # The inventory cache is keyed by section, not by ray origins or topology filters.
            # Only 'previous' above can determine which dynamic queries are reusable.
            yield {**target, "cache": None, "sections": ["features"] if "features" in parts else [],
                   "extra_queries": queries}, batch


def _rim_ends(rims, axis):
    """Remove shared seam vertices and project each remaining rim endpoint onto the bore section."""
    endpoints = Counter()
    for arc in rims:
        if arc.get("closed"):
            continue
        if not arc.get("start_mm") or not arc.get("end_mm"):
            return None
        for point in (arc["start_mm"], arc["end_mm"]):
            endpoints[tuple(round(point[i], 5) for i in range(3) if i != axis)] += 1
    if any(count > 2 for count in endpoints.values()):
        return None
    return {point for point, count in endpoints.items() if count == 1}


def _verified_rim(edge, walls, axis):
    """A surface curve can be a true bore rim. Check its support and samples against the native wall."""
    center, radius = edge["center_mm"], edge["radius_mm"]
    points = [edge.get("point_mm")]
    if not edge.get("closed"):
        points.extend([edge.get("start_mm"), edge.get("end_mm")])
    if not all(len(p or ()) == 3 and abs(p[axis] - center[axis]) <= 0.001
               and abs(math.dist(p, center) - radius) <= 0.001 for p in points):
        return False
    for face_id in edge.get("faces") or ():
        wall = walls.get(face_id)
        if not wall or wall.get("fitted") or not wall.get("radius_mm"):
            continue
        normal, origin = wall.get("axis"), wall.get("axis_point_mm")
        if (len(normal or ()) == len(origin or ()) == 3 and abs(normal[axis]) >= 0.999999
                and abs(radius - wall["radius_mm"]) <= 0.001
                and all(abs(center[i] - origin[i]) <= 0.001 for i in range(3) if i != axis)):
            return True
    return False


def bore_counts(topology, bounds, add, slots):
    """Count through bores, matching both rim openings and ray-measured side walls."""
    faces, edges = topology.get("faces"), topology.get("edges")
    if not faces or not edges or faces.get("truncated") or edges.get("truncated"):
        return
    if len(bounds.get("min") or ()) != 3 or len(bounds.get("max") or ()) != 3:
        return
    holes = {face["id"]: face for face in faces.get("faces", ()) if face.get("role") == "hole" and face.get("id")}
    bores = defaultdict(lambda: [[], []])
    for edge in edges.get("edges", ()):
        if not holes.keys() & set(edge.get("faces") or ()):
            continue
        center, normal = edge.get("center_mm"), edge.get("axis")
        if not center or not normal or not edge.get("radius_mm"):
            continue
        axis = max(range(3), key=lambda i: abs(normal[i]))
        if abs(normal[axis]) < 0.999999:
            continue
        offset = tuple(center[i] for i in range(3) if i != axis)
        for index, limit in enumerate(("min", "max")):
            if abs(center[axis] - bounds[limit][axis]) <= 0.001:
                if edge.get("fitted") and not _verified_rim(edge, holes, axis):
                    return
                bores[axis, offset, edge["radius_mm"]][index].append(edge)
    matched = []
    for (axis, offset, radius), (bottom, top) in bores.items():
        if not bottom or not top or all(edge.get("fitted") for edge in bottom + top):
            continue
        # Separate opposing blind holes have different walls, even if their rims coincide in projection.
        lower_faces = {face for edge in bottom for face in edge["faces"] if face in holes}
        upper_faces = {face for edge in top for face in edge["faces"] if face in holes}
        if lower_faces != upper_faces:
            continue
        matched.append((axis, offset, radius, bottom, top))
    if not matched or len(matched) != len(bores):
        return
    centers = {(axis, offset) for axis, offset, _, _, _ in matched}
    locations = "、".join(f"{'XYZ'[axis]} 轴投影 {offset}" for axis, offset in sorted(centers))
    method = "，含经原生孔壁和边上采样点复核的拟合圆边" if any(
        edge.get("fitted") for *_, bottom, top in matched for edge in bottom + top) else ""
    add(f"两端孔口共用内圆柱面，按轴线去重的直通孔数（{locations}{method}）", len(centers),
        "count", "孔口几何", "through_hole_count")
    if len(centers) == 1 and math.hypot(*next(iter(centers))[1]) <= 0.001:
        axis, offset, radius, bottom, top = matched[0]
        info = {}
        if len(matched) == 1:
            info = {"axisIndex": axis, "radius": radius, "center": bottom[0]["center_mm"],
                    "limits": [bounds["min"][axis], bounds["max"][axis]],
                    "walls": sorted({f for e in bottom for f in e["faces"] if f in holes})}
        add(f"唯一贯通孔轴线通过模型原点（{locations}{method}）", 1, "count", "孔口几何", "shaft_bore_count", **info)
    count = 0
    evidence = []
    for axis, offset, radius, bottom, top in matched:
        ends = _rim_ends(bottom, axis)
        opposite = _rim_ends(top, axis)
        if ends is None or opposite is None or len(ends) != len(opposite) or len(ends) % 2:
            return
        # Fitted and analytic edges can carry different rounded end coordinates.
        for point in ends:
            matches = [other for other in opposite if math.dist(point, other) <= 0.001]
            if len(matches) != 1:
                return
            opposite.remove(matches[0])
        opening_count = len(ends) // 2
        label = f"Ø{2 * radius:g} mm 孔沿 {'XYZ'[axis]} 两端对应开口，轴心投影 {offset}，投影端点 {sorted(ends)}"
        add(label, opening_count, "count", "孔口几何", "bore_openings")
        # Multiple axial samples of one slot must consume the same pair of endpoints just once.
        for center, axial, direction, transverse, walls in slots:
            if axial != axis or math.dist(offset, [center[i] for i in range(3) if i != axis]) > 0.001:
                continue
            indices = [i for i in range(3) if i != axis]
            pair = {}
            for point in ends:
                displacement = [point[j] - offset[j] for j in range(2)]
                if sum(delta * direction[i] for delta, i in zip(displacement, indices)) <= 0:
                    continue
                side = sum(delta * transverse[i] for delta, i in zip(displacement, indices))
                for wall in walls:
                    if abs(side - wall) < 0.001:
                        pair[wall] = point
            if len(set(pair.values())) == 2:
                ends.difference_update(pair.values())
        if ends:
            return
        count += opening_count
        if opening_count:
            evidence.append(f"Ø{2 * radius:g} mm 孔沿 {'XYZ'[axis]} 两端对应 {opening_count} 组")
    add("两端开口按位置去重，逐组核对槽底与两侧壁。" + "，".join(evidence), count,
        "count", "孔口与射线实测", "keyway_count")


def plane_readings(planes, add):
    for face in planes.get("faces", ()):
        normal, point = face.get("normal"), face.get("point_mm")
        if len(normal or ()) != 3 or len(point or ()) != 3:
            continue
        name = f"平面 {face.get('id')}（{face.get('feature') or face.get('body') or '实体'}）"
        meta = {"entity": face.get("id"), "feature": face.get("feature"), "body": face.get("body"), "point": point}
        add(f"{name}单位法向", normal, "", "平面几何", "normal", vector=normal, **meta)
        axis = max(range(3), key=lambda i: abs(normal[i]))
        if all(abs(normal[i]) < 1e-6 for i in range(3) if i != axis) and abs(normal[axis]) > 0.999999:
            coordinate = "XYZ"[axis]
            add(f"{name}{coordinate} 坐标", point[axis], "mm", "平面几何", f"position_{coordinate}",
                normalSign=1 if normal[axis] > 0 else -1, **meta)


def _arc_angles(items, center, axis, ring, add):
    """Measure the phase and width of each circular sector, including sectors crossing zero."""
    x, y = ((1, 2), (2, 0), (0, 1))[axis]
    sectors = []
    for arc in items:
        points = (arc.get("start_mm"), arc.get("end_mm"))
        sweep = arc.get("angle_deg")
        if not all(len(p or ()) == 3 for p in points) or not sweep or not 0 < sweep < 180:
            return
        a, b = (math.degrees(math.atan2(p[y] - center[y], p[x] - center[x])) for p in points)
        delta = (b - a + 180) % 360 - 180
        if abs(abs(delta) - sweep) > 0.01:
            return
        sectors.append((arc.get("id"), (a + delta / 2) % 360, abs(delta) / 2))
    label = f"{ring}R={math.dist(points[0], center):.5g} mm，+{'XYZ'[x]} 朝 +{'XYZ'[y]}"
    if len(sectors) >= 3:
        phases = sorted(phase for _, phase, _ in sectors)
        gaps = [(right-left) for left, right in pairwise([*phases, phases[0]+360])]
        adjacent = [sorted(arc.get("faces") or []) for arc in items]
        if min(gaps) > 0.001:
            add(f"{label}，两端点角平分线的周向间隔", len(phases), "count", "圆弧端点实测",
                "arc_pattern", gaps=gaps, ringFaces=adjacent, center=center, axisIndex=axis,
                radius=items[0]["radius_mm"], body=items[0].get("body"))
    if len(items) > 32:
        return
    for edge, phase, _ in sectors:
        add(f"{label}，圆弧 {edge} 两端点的角平分线方位", phase, "deg", "圆弧端点实测", "arc_phase")
    widths = [width for _, _, width in sectors]
    if max(widths) - min(widths) <= 1e-6:
        add(f"{label}，{len(items)} 段圆弧的角向半宽", widths[0], "deg", "圆弧端点实测", "arc_half_width")
    else:
        for edge, _, width in sectors:
            add(f"{label}，圆弧 {edge} 的角向半宽", width, "deg", "圆弧端点实测", "arc_half_width")


def topology_readings(topology, add):
    edges = topology.get("edges") or {}
    rims_by_face = defaultdict(list)
    for edge in edges.get("edges", ()):
        if len(edge.get("center_mm") or ()) == 3 and not edge.get("fitted"):
            for face_id in edge.get("faces", ()):
                rims_by_face[face_id].append(edge)
    faces = defaultdict(list)
    for face in (topology.get("faces") or {}).get("faces", ()):
        if type(face.get("radius_mm")) in (int, float):
            axis, point = face.get("axis") or (), face.get("axis_point_mm") or ()
            offset = ()
            if len(axis) == len(point) == 3:
                distance = sum(component * position for component, position in zip(axis, point))
                offset = tuple(round(position - distance * component, 4) for component, position in zip(axis, point))
            key = (face.get("body"), face.get("feature"), face.get("role"), tuple(axis), offset, face["radius_mm"])
            faces[key].append(face)
    for (body, feature, role, axis, offset, radius), items in faces.items():
        example = items[0]
        center = f"，轴线上近原点位置 {offset}" if offset else ""
        label = f"圆柱面（{feature or body or '实体'}，{role or '未分类'}，轴向 {axis}{center}，面 {example.get('id')}）"
        for face in items:
            meta = {"entity": face.get("id"), "feature": feature, "wall": role, "body": body}
            if len(axis) == 3 and offset:
                meta.update(vector=axis, axisPoint=offset)
                axial = max(range(3), key=lambda i: abs(axis[i]))
                rims = [e for e in rims_by_face[face.get("id")] if e.get("closed")
                        and abs((e.get("radius_mm") or 0) - radius) < 1e-5
                        and len(e.get("axis") or ()) == 3 and abs(e["axis"][axial]) >= 0.999999
                        and all(abs(e["center_mm"][i]-offset[i]) < 1e-4 for i in range(3) if i != axial)]
                if (len(rims) == 2 and abs(axis[axial]) >= 0.999999 and not edges.get("truncated")
                        and not face.get("fitted") and rims[0]["center_mm"][axial] != rims[1]["center_mm"][axial]):
                    meta.update(axisIndex=axial, rimBounds=sorted(e["center_mm"][axial] for e in rims),
                                rims=[e.get("id") for e in sorted(rims, key=lambda e: e["center_mm"][axial])])
            face_label = label.rsplit("，面 ", 1)[0] + f"，面 {face.get('id')}）"
            add(f"{face_label}直径", 2 * radius, "mm", "圆柱面几何", "diameter", **meta)
        if len(axis) != 3 or max(map(abs, axis)) < 0.999999:
            continue
        axis_index = max(range(3), key=lambda i: abs(axis[i]))
        axis_name = "XYZ"[axis_index]
        add(f"{label}轴线方向", axis_name, "", "圆柱面几何", "axis", vector=axis)
        if edges.get("truncated"):
            continue
        # Measure absolute end positions from adjacent native circular rims.
        rim_positions = {}
        if len(items) > 1:
            continue  # Separate coaxial intervals cannot share a single envelope.
        for face in items:
            for edge in rims_by_face[face.get("id")]:
                if edge.get("radius_mm") == radius and abs((edge.get("axis") or [0, 0, 0])[axis_index]) >= 0.999999:
                    rim_positions[edge["center_mm"][axis_index]] = edge.get("id")
        if len(rim_positions) >= 2:
            low, high = min(rim_positions), max(rim_positions)
            for end, value in (("下界", low), ("上界", high)):
                add(f"{label}{axis_name} 坐标{end}（圆边 {rim_positions[value]}）", value, "mm",
                    "圆边端面几何", f"position_{axis_name}")

    rings = defaultdict(list)
    for edge in edges.get("edges", ()):
        center, axis = edge.get("center_mm"), edge.get("axis")
        radius = edge.get("radius_mm")
        if len(center or ()) != 3 or len(axis or ()) != 3 or type(radius) not in (int, float) or edge.get("fitted"):
            continue
        axis_index = max(range(3), key=lambda i: abs(axis[i]))
        if abs(axis[axis_index]) >= 0.999999:
            rings[edge.get("body"), tuple(center), axis_index, radius, edge.get("closed")].append(edge)
    listed_centers = set()
    for (body, center, axis, radius, closed), items in rings.items():
        larger = any(other_radius > radius and (other_body, other_center, other_axis) == (body, center, axis)
                     for other_body, other_center, other_axis, other_radius, _ in rings)
        ring = f"{'同心组最外侧圆边' if not larger and not edges.get('truncated') else '圆边'}（"
        ring += f"{body or '实体'}，圆心 {center}，法向 {'XYZ'[axis]}，边 {items[0].get('id')}）"
        add(f"{ring}直径", 2 * radius, "mm", "圆边几何", "diameter", entity=items[0].get("id"))
        if closed is False and not edges.get("truncated"):
            _arc_angles(items, center, axis, ring, add)
        center_key = (body, center, axis)
        if center_key not in listed_centers:
            add(f"{ring}圆心坐标", center, "mm", "圆边几何", "point", entity=items[0].get("id"),
                normal=items[0].get("axis"), faces=items[0].get("faces", []))
            listed_centers.add(center_key)
        if closed is not False or len(items) < 3 or edges.get("truncated") or not all(e.get("point_mm") for e in items):
            continue
        x, y = (index for index in range(3) if index != axis)
        angles = sorted(math.degrees(math.atan2(e["point_mm"][y] - center[y], e["point_mm"][x] - center[x]))
                        for e in items)
        gaps = [right - left for left, right in pairwise([*angles, angles[0] + 360])]
        if min(gaps) > 0.001:
            add(f"{ring}共圆圆弧段数", len(items), "count", "圆边几何")
            add(f"{ring}相邻圆弧最小角间隔", min(gaps), "deg", "圆边几何")
            add(f"{ring}相邻圆弧最大角间隔", max(gaps), "deg", "圆边几何")
            if max(gaps) - min(gaps) <= 0.001:
                add(f"{ring}相邻圆弧等分角（取各角间隔的平均值）", sum(gaps) / len(gaps), "deg", "圆边几何",
                    "angular_spacing")


def radial_extension(origin, direction, distance, faces):
    holes = set()
    for face in faces:
        axis, point, box, radius = (face.get(key) for key in ("axis", "axis_point_mm", "box_mm", "radius_mm"))
        if face.get("role") != "hole" or not axis or not point or len(box or ()) != 6 or not radius:
            continue
        axial = max(range(3), key=lambda i: abs(axis[i]))
        if (abs(axis[axial]) >= 0.999999 and abs(direction[axial]) < 1e-9
                and box[axial] < origin[axial] < box[axial + 3]
                and all(abs(origin[i] - point[i]) <= 1e-4 for i in range(3) if i != axial)):
            holes.add((radius, axial))
    if len(holes) == 1:
        radius, axial = holes.pop()
        if distance - radius > 1e-5:
            return distance - radius, axial
    return None


def ray_readings(results, batch, add, *, hole_faces=()):
    by_node = {item["node"]: item for item in batch}
    entering = {}
    recesses, cross_sections, slots = [], [], []
    for row in results:
        ray = by_node.get(row.get("node"))
        if not ray or row.get("status") != "success" or not isinstance(row.get("hits"), list):
            continue
        origin, direction, hits = ray["origin"], ray["direction"], row["hits"]
        label = f"射线（起点 {origin} mm，方向 {direction}）"
        axial = next((i for i, v in enumerate(direction) if abs(v) == 1), None)
        add(f"{label}交点数", len(hits), "count", "射线实测", "ray_hits",
            origin=origin, direction=direction, rayAxis=axial)
        if hits and hits[0].get("enters") and type(hits[0].get("distance_mm")) in (int, float):
            distance = hits[0]["distance_mm"]
            add(f"{label}到首个进入材料的距离", distance, "mm", "射线实测")
            if extension := radial_extension(origin, direction, distance, hole_faces):
                depth, axial = extension
                add(f"{label}超出同轴孔圆柱半径的径向深度", depth, "mm", "射线与圆柱面实测", "radial_extension")
                recesses.append((origin, direction, axial, distance, depth))
            axis = tuple(round(value, 10) for value in direction)
            opposite = tuple(-value for value in axis)
            if other := entering.get((origin, opposite)):
                add(f"{label}沿正反方向的空隙宽度", distance + other, "mm", "射线实测")
                cross_sections.append((origin, direction, -other, distance))
                if 1 in map(abs, axis):
                    coordinate = next(i for i, value in enumerate(axis) if abs(value) == 1)
                    axis_name = "XYZ"[coordinate]
                    boundary = sorted((origin[coordinate] + distance * axis[coordinate],
                                       origin[coordinate] - other * axis[coordinate]))
                    add(f"{label}正反两侧交点中点 {axis_name}", sum(boundary)/2, "mm", "射线实测", f"position_{axis_name}")
                    add(f"{label}正反两侧交点的 {axis_name} 坐标", boundary, "mm", "射线实测", f"boundary_{axis_name}")
            entering[origin, axis] = distance
        for index, (start, end) in enumerate(pairwise(hits), 1):
            if start.get("enters") and end.get("exits"):
                low, high = start.get("distance_mm"), end.get("distance_mm")
                if type(low) in (int, float) and type(high) in (int, float) and high > low:
                    add(f"{label}第 {index} 至 {index + 1} 个交点间的材料厚度", high - low, "mm", "射线实测")

    # Only a transverse gap outside the bore and inside the radial recess locates the slot.
    for center, direction, axial, distance, depth in recesses:
        for point, transverse, low, high in cross_sections:
            if abs(transverse[axial]) > 1e-6 or abs(point[axial] - center[axial]) > 1e-5:
                continue
            if abs(sum(a * b for a, b in zip(direction, transverse))) > 1e-6:
                continue
            delta = [a - b for a, b in zip(point, center)]
            offset = sum(a * b for a, b in zip(delta, direction))
            shift = sum(a * b for a, b in zip(delta, transverse))
            walls = (shift + low, shift + high)
            if not (distance - depth < offset < distance and walls[0] < 0 < walls[1]):
                continue
            slots.append((center, axial, direction, transverse, walls))
            if 1 in map(abs, direction) and 1 in map(abs, transverse):
                radial = next(i for i, value in enumerate(direction) if abs(value) == 1)
                side = next(i for i, value in enumerate(transverse) if abs(value) == 1)
                bounds = sorted(center[side] + wall * transverse[side] for wall in walls)
                sign = ("+" if direction[radial] > 0 else "-") + "XYZ"[radial]
                label = (f"孔轴截点 {center}，沿 {sign} 的槽底距轴 {distance:g} mm，孔半径 {distance-depth:g} mm，"
                         f"在 {'XYZ'[radial]}={point[radial]:g} mm 处测得两侧槽壁 {'XYZ'[side]}="
                         f"{bounds[0]:g}、{bounds[1]:g} mm")
                add(label, sign, "", "槽底与两侧槽壁联合测量", "slot_side",
                    sectionPoint=point, axisIndex=axial, depth=depth, sideBounds=bounds, floor=center[radial] + distance * direction[radial])
    return slots


def central_bore_rays(model, ids):
    """Probe from the measured axis and inside a recess bounded by three planes of one feature."""
    facts = model["readings"]
    bores = [f for f in facts if f["role"] == "shaft_bore_count" and f.get("limits")]
    if len(bores) != 1:
        return []
    bore = bores[0]
    axis, (lo, hi) = bore["axisIndex"], bore["limits"]
    center = list(bore["center"])
    center[axis] = (lo + hi) / 2

    def ray(point, i, sign=1):
        return {"origin": point, "direction": [sign if j == i else 0 for j in range(3)]}

    start = center.copy()
    start[axis] = lo - 0.01
    rays = [ray(start, axis)]
    features = {name for key in ids for name in model.get("locators", {}).get(key, [])}
    for feature in sorted(features):
        planes = defaultdict(list)
        for fact in facts:
            if fact.get("feature") == feature and (fact["role"] or "").startswith("position_"):
                planes["XYZ".index(fact["role"][-1])].append(fact["actual"])
        for radial, floor in planes.items():
            if radial == axis or len(floor) != 1:
                continue
            side = 3 - radial - axis
            walls = sorted(planes.get(side, []))
            delta = floor[0] - center[radial]
            if len(walls) != 2 or not walls[0] < center[side] < walls[1] or abs(delta) <= bore["radius"]:
                continue
            point = center.copy()
            sign = 1 if delta > 0 else -1
            point[radial] += (delta + sign * bore["radius"]) / 2
            axial = point.copy()
            axial[axis] = start[axis]
            rays.extend([ray(center, radial, sign), ray(point, side), ray(point, side, -1), ray(axial, axis)])
    return rays
