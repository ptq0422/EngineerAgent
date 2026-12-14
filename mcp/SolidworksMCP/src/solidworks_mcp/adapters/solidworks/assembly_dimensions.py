"""Conservative, associative assembly dimensions from visible drawing entities."""
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .. import sw_type_info as sw


@dataclass
class Pick:
    xy: tuple[float, float]  # sheet metres
    entity: Any
    component: str
    diameter: float = 0.0  # model metres
    depth: float = 0.0


def _transform(p, t, vector=False):
    return tuple(sum(p[j] * t[3*j+i] for j in range(3)) * t[12]
                 + (0 if vector else t[9+i]) for i in range(3))


def _geometry(view, transform, warnings, profiles=None, only=None):
    doc = sw.flagged(view.ReferencedDocument, "IAssemblyDoc", "IModelDoc2")
    if doc is None or doc.GetType() != 2:
        warnings.append("Assembly reference unavailable")
        return [], []
    vertices, circles = [], []
    for component in view.GetVisibleComponents() or ():
        name = component.Name2.partition("/")[2]
        if only is not None and name not in only:
            continue
        if not name or "/" in name:
            warnings.append(f"Unresolved or nested component: {component.Name2}")
            continue
        part = doc.GetComponentByName(name)
        if part is None or part.Transform2 is None:
            warnings.append(f"No assembly transform: {name}")
            continue
        local = part.Transform2.ArrayData

        def project(p, vector=False):
            return _transform(_transform(p, local, vector), transform, vector)

        for edge in view.GetVisibleEntities2(component, 1) or ():
            sw.flag_members(edge, "GetCurve", "GetCurveParams2", "GetStartVertex", "GetEndVertex")
            curve = edge.GetCurve()
            if curve is None:
                continue
            sw.flag_members(curve, "IsCircle", "IsLine")
            if curve.IsCircle():
                cp = curve.CircleParams
                if cp and profiles is not None and re.search(
                    r"输入轴|输出轴|传动轴|驱动轴|从动轴|shaft|通盖|端盖|end.?cap|bearing.?cover", name, re.I
                ):
                    normal = _transform(cp[3:6], local, True)
                    axis = max(range(3), key=lambda i: abs(normal[i]))
                    if abs(normal[axis]) > .99999 and abs(transform[axis*3+2]) < 1e-6:
                        profiles.append((name, axis, _transform(cp, local), edge, cp[6]*2))
                if cp and math.hypot(*project(cp[3:6], True)[:2]) < 1e-7:
                    x, y, z = project(cp)
                    circles.append(Pick((x, y), edge, name, 2 * cp[6], z/transform[12]))
            elif curve.IsLine():
                ends = edge.GetCurveParams2()
                if ends:
                    for offset, vertex in ((0, edge.GetStartVertex()), (3, edge.GetEndVertex())):
                        if vertex is not None:
                            vertices.append(Pick(project(ends[offset:])[:2], vertex, name))
    return vertices, circles


def _candidates(vertices, circles, box):
    left, bottom, right, top = box
    width, height = right-left, top-bottom
    # Four equal projected rims on the same component, spanning the footprint.
    groups = defaultdict(dict)
    for p in circles:
        groups[p.component, round(p.diameter, 7)][tuple(round(x, 7) for x in p.xy)] = p
    patterns = []
    for group in groups.values():
        xs, ys = (sorted({k[i] for k in group}) for i in (0, 1))
        if (len(group) == 4 and len(xs) == len(ys) == 2
                and xs[1]-xs[0] > width*.5 and ys[1]-ys[0] > height*.5):
            patterns.append((group[xs[0], ys[0]], group[xs[1], ys[0]], group[xs[0], ys[1]]))
    if len(patterns) == 1:
        a, b, c = patterns[0]
        yield "pattern_x", 0, a, b, ((a.xy[0]+b.xy[0])/2, bottom-.008)
        yield "pattern_y", 1, a, c, (left-.008, (a.xy[1]+c.xy[1])/2)
        yield "pattern_diameter", 2, c, None, (left-.009, top+.005)
        base = [v for v in vertices if v.component == a.component]
        if base:
            corner = min(base, key=lambda v: (round(v.xy[1], 7), v.xy[0]))
            opposite = max(base, key=lambda v: (round(v.xy[1], 7), v.xy[0]))
            if corner.xy[0] < a.xy[0] and corner.xy[1] < a.xy[1]:
                yield "offset_x", 0, corner, a, (left-.012, bottom-.017)
                yield "offset_y", 1, corner, a, (left-.018, bottom-.008)
            if opposite.xy[1]-corner.xy[1] > height*.65:
                lower = max(base, key=lambda v: (-round(v.xy[1], 7), v.xy[0]))
                yield "base_width", 1, lower, opposite, (right+.009, (lower.xy[1]+opposite.xy[1])/2)

    # Only exposed shafts and bearing/end covers, never fasteners or bearing rings.
    centers = {}
    for p in circles:
        shaft = re.search(r"(?:输入|输出|传动|驱动|从动|中间)轴|shaft", p.component, re.I)
        if not shaft and not re.search(r"端盖|盲盖|通盖|end.?cap|bearing.?cover", p.component, re.I):
            continue
        key = tuple(round(x, 6) for x in p.xy)
        # Prefer the exposed end, including the rim just behind its chamfer.
        score = (bool(shaft), p.depth)
        if key not in centers or score > centers[key][0]:
            centers[key] = (score, p)
    row = [p for _, p in sorted(centers.values(), key=lambda item: item[1].xy)]
    if 1 <= len(row) <= 5 and max(p.xy[1] for p in row)-min(p.xy[1] for p in row) < 1e-6:
        for index, (a, b) in enumerate(zip(row, row[1:])):
            if b.xy[0]-a.xy[0] > .012:
                y = bottom-.009 if index % 2 and b.xy[0]-a.xy[0] < .03 else top+.009
                yield "axis_pitch", 0, a, b, ((a.xy[0]+b.xy[0])/2, y)
        if vertices:
            bases = [p for p in vertices if re.search("底座|底脚|底板|下箱|base|foot", p.component, re.I)]
            base = max(bases or vertices, key=lambda p: (abs(p.xy[1]-row[0].xy[1]), -p.xy[0]))
            if bases and abs(row[0].xy[1]-base.xy[1]) > .01:
                yield "axis_height", 1, base, row[0], (left-.009, (base.xy[1]+row[0].xy[1])/2)
        for i, p in enumerate(row):
            if centers[tuple(round(x, 6) for x in p.xy)][0][0]:
                p = max((q for q in circles if q.component == p.component and
                         math.dist(q.xy, p.xy) < 1e-6 and p.depth-q.depth <= .002),
                        key=lambda q: q.diameter)
                yield "shaft_diameter", 2, p, None, (p.xy[0]+(-.014 if i == 0 else .014), bottom-.01)

    for axis, size in enumerate((width, height)):
        if not vertices:
            continue
        # Visible vertex span only. Rounded silhouettes can extend beyond it.
        a = min(vertices, key=lambda p: (round(p.xy[axis], 7), -p.xy[1-axis]))
        b = max(vertices, key=lambda p: (round(p.xy[axis], 7), p.xy[1-axis]))
        if b.xy[axis]-a.xy[axis] < size*.75 or (a.component != b.component and
                any(re.search("轴|shaft", p.component, re.I) for p in (a, b))):
            continue
        mid = (a.xy[axis]+b.xy[axis])/2
        pos = (mid, top+(.018 if row else .009)) if axis == 0 else (right+.009, mid)
        yield ("span_x", "span_y")[axis], axis, a, b, pos


def _place(adapter, view, axis, a, b, pos, expected, kind):
    model = adapter.currentModel
    model.ClearSelection2(True)
    try:
        if kind == "envelope":
            if not adapter._select_sketch_entity(a, append=False) or not adapter._select_sketch_entity(b, append=True):
                return "无法选中极值参考点"
        elif not view.SelectEntity(a.entity, False) or (b and not view.SelectEntity(b.entity, True)):
            return "Could not select visible entities"
        method = ("AddHorizontalDimension2", "AddVerticalDimension2", "AddDiameterDimension2")[axis]
        display = sw.flagged(getattr(model, method)(*pos, 0.), "IDisplayDimension")
        if display is None:
            return "No display dimension created"
        try:
            dim = sw.flagged(display.GetDimension2(0), "IDimension")
            value = abs(float(dim.SystemValue))
            if math.isclose(value, expected, abs_tol=.00001):
                if kind == "pattern_diameter":
                    adapter._attempt(lambda: display.SetText(1, "4× <MOD-DIAM>"))
                return round(value*1000, 4)
            reason = f"Read {value*1000:g} mm, expected {expected*1000:g} mm"
        except Exception as exc:
            reason = str(exc)
        if not adapter._delete_display_dimension(model, sw.flagged(display.GetAnnotation(), "IAnnotation")):
            raise RuntimeError(f"Unverified dimension could not be removed: {reason}")
        return reason
    finally:
        model.ClearSelection2(True)


def _extensions(profiles, t, box, ports):
    """Pair a shaft end with the outermost rim of a unique coaxial cover."""
    shafts = defaultdict(list)
    covers = defaultdict(list)
    for row in profiles:
        name, axis, xyz, edge, diameter = row
        group = shafts if re.search("轴|shaft", name, re.I) else covers
        group[name, axis].append(row)
    for (name, axis), rows in shafts.items():
        point = rows[0][2]
        coaxial = [r for (cap, k), rims in covers.items() if k == axis for r in rims
                   if all(abs(point[j]-r[2][j]) < 1e-5 for j in range(3) if j != axis)]
        for sign in (-1, 1):
            end = max(rows, key=lambda r: sign*r[2][axis])
            # An outer rim must lie behind the tip, on the exposed end of the
            # shaft. Do not measure through the machine to an opposite cover.
            near = [r for r in coaxial if .0001 < sign*(end[2][axis]-r[2][axis]) < 6*end[4]
                    and r[4] > end[4]]
            if len({r[0] for r in near}) != 1:
                continue
            ref = max(near, key=lambda r: sign*r[2][axis])
            if any(sign*(r[2][axis]-end[2][axis]) >= 0 for r in coaxial if r[0] == ref[0]):
                continue
            if any(sign*(r[2][axis]-ref[2][axis]) < -.002 for r in rows):
                continue
            a, b = [Pick(_transform(r[2], t)[:2], r[3], r[0]) for r in (end, ref)]
            k = 0 if abs(t[3*axis]) > .999 else 1
            side = 1-k
            pos = [(p+q)/2 for p, q in zip(a.xy, b.xy)]
            pos[k] = box[k+2]+.014 if a.xy[k] > b.xy[k] else box[k]-.014
            pos[side] = (box[side]-.016 if pos[side] < (box[side]+box[side+2])/2
                         else box[side+2]+.016)
            ports[name, axis, sign] = dict(component=name, axis=axis, sign=sign,
                                          point=end[2], diameter=end[4], cover=ref[0])
            yield "shaft_extension", k, a, b, pos


def _controls(circles, box):
    """Prefer the widest pair of repeated circular controls, not arbitrary arcs."""
    groups = defaultdict(dict)
    for c in circles:
        if not re.search("摇杆|按键|按钮|旋钮|手轮|joystick|button|knob|dial", c.component, re.I):
            continue
        key = (re.sub(r"-\d+$", "", c.component), round(c.diameter, 6))
        groups[key][c.component] = c
    pairs = [sorted(g.values(), key=lambda p: p.xy) for g in groups.values() if len(g) == 2]
    if not pairs:
        return
    a, b = max(pairs, key=lambda pair: math.dist(pair[0].xy, pair[1].xy))
    left, bottom, right, top = box
    if abs(a.xy[0]-b.xy[0]) > .01:
        yield "control_x", 0, a, b, ((a.xy[0]+b.xy[0])/2, bottom-.009)
    if abs(a.xy[1]-b.xy[1]) > .008:
        yield "control_y", 1, a, b, (right+.009, (a.xy[1]+b.xy[1])/2)
    yield "control_diameter", 2, a, None, (left-.008, top+.004)


def _reference_span(adapter, view, name, axis, points, pos, expected):
    """Native drawing dimensions on projected measured points, not driving model geometry."""
    drawing = adapter._pack_drawing()
    model = adapter.currentModel
    if not drawing.ActivateView(name):
        return "无法激活视图"
    anchors = []
    try:
        for point in points:
            xy = adapter._pack_to_view(view, [v*1000 for v in point])
            anchor = model.SketchManager.CreatePoint(*xy, 0.)
            if anchor is None:
                return "无法建立极值参考点"
            anchors.append(anchor)
        result = _place(adapter, view, axis, *anchors, pos, expected, "envelope")
        if not isinstance(result, str):
            anchors.clear()
        return result
    finally:
        for anchor in anchors:
            adapter._pack_discard(anchor)
        model.ClearSelection2(True)
        drawing.ActivateView("")


def _envelope(adapter, views, reports):
    """Cover X/Y/Z once across standard orthographic views on an otherwise undimensioned sheet."""
    from .io import _extreme_point_box, _solid_bodies

    contacts = {}
    available = []
    for row in reports:
        view = views[row["view"]]
        t = view.ModelToViewTransform.ArrayData
        if max(abs(t[i]) for i in (2, 5, 8)) < .99999 or adapter._pictorial(view):
            continue
        available.append((row, view, t))
    if not available:
        return
    doc = sw.flagged(available[0][1].ReferencedDocument, "IModelDoc2")
    try:
        if doc.GetType() == 2:
            adapter._list_assembly_bodies(doc, include_volume=False, contacts=contacts)
        else:
            bodies = _solid_bodies(adapter, sw.flagged(doc, "IPartDoc"))
            if not _extreme_point_box(adapter, bodies or [], contacts=contacts):
                return
    except Exception as exc:
        available[0][0]["warnings"].append(f"无法测量实体极值：{exc}")
        return
    if len(contacts) != 6:
        return
    sheet = adapter._sheet_bounds(adapter._pack_drawing())
    seen = set()
    # Spread references over the views first, then cover any missing direction.
    for single in (True, False):
        for row, view, t in available:
            if sw.flagged(view.ReferencedDocument, "IModelDoc2").GetPathName() != doc.GetPathName():
                continue
            box = view.GetOutline()
            for axis in (0, 1):
                k = max(range(3), key=lambda j: abs(t[3*j+axis]))
                if k in seen or abs(t[3*k+axis]) < .999999:
                    continue
                ends = [contacts[k, high] for high in (False, True)]
                points = [_transform(p, t)[:2] for p in ends]
                if any(not (box[0] <= x <= box[2] and box[1] <= y <= box[3]) for x, y in points):
                    continue
                mid = sum(p[axis] for p in points)/2
                pos = (mid, box[3]+.009) if axis == 0 else (box[0]-.009, mid)
                if not sheet or not (.006 < pos[0] < sheet[2]-.006 and .006 < pos[1] < sheet[3]-.006):
                    continue
                expected = ends[1][k]-ends[0][k]
                if expected <= 1e-6:
                    continue
                result = _reference_span(adapter, view, row["view"], axis, points, pos, expected)
                if isinstance(result, str):
                    row["warnings"].append(result)
                    continue
                seen.add(k)
                row["measurements"].append(dict(kind="envelope_"+"xyz"[k], value_mm=result,
                                                components=[], reference="projected_extrema"))
                row["dimensions_after"] = adapter._view_dimension_count(view)
                row["added"] = row["dimensions_after"]-row["dimensions_before"]
                row["warnings"] = [w for w in row["warnings"] if not w.startswith("未新增")]
                if single:
                    break


def dimension_assembly(adapter, views, *, ports=None, only=None, wanted=None):
    drawing = adapter._pack_drawing()
    sheet = adapter._sheet_bounds(drawing)
    reports, seen = [], set()
    for name, view in views.items():
        sw.flag_methods(view, "IView")
        before = adapter._view_dimension_count(view)
        items, warnings = [], []
        report = dict(view=name, dimensions_before=before, dimensions_after=before,
                      added=0, measurements=items, warnings=warnings)
        reports.append(report)
        if before:
            warnings.append("已有尺寸，保留原标注并跳过自动添加。")
            continue
        t = view.ModelToViewTransform.ArrayData
        if max(abs(t[i]) for i in (2, 5, 8)) < .99999 or adapter._pictorial(view):
            warnings.append("轴测或斜视图保留作示意。")
            continue
        try:
            profiles = []
            vertices, circles = _geometry(view, t, warnings, profiles, only)
        except Exception as exc:
            warnings.append(f"Visible geometry unavailable: {exc}")
            continue
        box = view.GetOutline()
        candidates = list(_candidates(vertices, circles, box))
        candidates.extend(_extensions(profiles, t, box, ports if ports is not None else {}))
        if not candidates and not only and wanted is None:
            candidates.extend(_controls(circles, box))
        for kind, axis, a, b, pos in candidates:
            if wanted is not None and (kind, a.component) not in wanted:
                continue
            expected = abs(a.xy[axis]-b.xy[axis])/t[12] if b else a.diameter
            direction = tuple(abs(round(t[i+axis], 6)) for i in (0, 3, 6)) if b else ()
            if b:
                # Same offsets on opposing views are the same dimension even
                # when the visible rim belongs to a different end cover.
                coords = tuple(sorted(round((p.xy[axis]-t[9+axis])/t[12] *
                                            sum(t[i+axis] for i in (0, 3, 6)), 6)
                                      for p in (a, b)))
                key = (direction, coords)
                if kind == "shaft_extension":
                    key = (kind, a.component, b.component)
            else:
                key = (kind, a.component, round(expected, 7))
            if key in seen:
                continue
            if not sheet or not (sheet[0]+.005 < pos[0] < sheet[2]-.005 and
                                 sheet[1]+.005 < pos[1] < sheet[3]-.005):
                warnings.append(f"{kind}: insufficient sheet margin")
                continue
            result = _place(adapter, view, axis, a, b, pos, expected, kind)
            if isinstance(result, str):
                warnings.append(f"{kind}: {result}")
                continue
            seen.add(key)
            items.append(dict(kind=kind, value_mm=result, components=[a.component]+([b.component] if b else [])))
        adapter.currentModel.EditRebuild3()
        after = adapter._view_dimension_count(view)
        report.update(dimensions_after=after, added=max(0, after-before))
        if after-before != len(items):
            warnings.append("重建后标注数量与创建时不一致，需复核。")
        if not items:
            warnings.append("未新增可核实的独立尺寸，请核对其他视图是否已覆盖。")
    if (not only and wanted is None and not any(r["dimensions_before"] for r in reports)
            and all(m["kind"].startswith("control_") for r in reports for m in r["measurements"])):
        _envelope(adapter, views, reports)
    return dict(method="assembly", views=reports, dimensions_added=sum(r["added"] for r in reports))
