"""Additional assembly sheets. All projected locations are recomputed on the new sheet."""
import math
import re
import textwrap
from collections import defaultdict

from ..base import AddSheetParameters
from .assembly_dimensions import _transform, dimension_assembly


def _measurements(data):
    return {(m["kind"], m["components"][0]) for v in data["views"]
            for m in v["measurements"] if m["components"]}


def _note(adapter, text, x, y, height=.003, bold=False):
    adapter._pack_drawing().ActivateView("")
    an = adapter._insert_sheet_note(text, x, y, height, bold)
    if an is None:
        raise RuntimeError(f"Could not insert note: {text}")
    return adapter._place_note(an, text, left=x, top=y)


def _spec_lines(spec):
    if not spec:
        return []
    lines = []
    for title, values in (("依据", [spec["source"]]), ("配合公差", spec.get("fits") or ["未指定，待校核"]),
                          ("装配要求", spec.get("instructions", []))):
        lines.append((title, True))
        for i, value in enumerate(values, 1):
            for line in value.splitlines():
                if line.strip():
                    lines.extend((s, False) for s in textwrap.wrap(
                        f"{i}. {line.strip()}", width=44, subsequent_indent="   ", break_on_hyphens=False))
    return lines


async def supplement(adapter, sheet, dimensions, spec):
    drawing = adapter._pack_drawing()
    original = adapter._active_sheet(drawing)
    extra = {"sheets": [], "views": [], "warnings": [], "requirements": spec or {}}
    dimensions["supplement"] = extra
    if not spec:
        extra["warnings"].append("未收到规格书条款，未自动指定配合公差和装配技术要求。")
    measured = _measurements(dimensions)
    ports = list(sheet.ports.values())
    groups = defaultdict(list)
    for p in ports:
        if ("shaft_diameter", p["component"]) not in measured:
            groups[p["axis"], p["sign"]].append(p)
    section = bool(spec and spec.get("section_required")) or any(
        ("shaft_extension", p["component"]) not in measured for p in ports)
    if section and not groups and ports:
        p = ports[0]
        groups[p["axis"], p["sign"]].append(p)
    if section and not ports:
        extra["warnings"].append("未识别可定位的外伸轴，不能自动确定剖切位置。")
    lines = _spec_lines(spec)
    mounting = (spec or {}).get("mounting_view")
    # A named base identifies the mounting footprint. With no explicit
    # orientation, inspect the reverse of the broadest orthographic projection.
    bases = {c for v in dimensions["views"] for m in v["measurements"]
             for c in m["components"] if re.search("底座|底脚|底板|下箱|base|foot", c, re.I)}
    if not mounting and bases:
        def area(view):
            x, y, u, v = view.GetOutline()
            return (u-x)*(v-y)
        broad = max((sheet.views[n] for n in sheet.ortho), key=area)
        t = broad.ModelToViewTransform.ArrayData
        k = max(range(3), key=lambda i: abs(t[3*i+2]))
        mounting = (("right", "left"), ("top", "bottom"), ("front", "back"))[k][t[3*k+2] > 0]
    if any(kind == "pattern_diameter" and (not bases or c in bases) for kind, c in measured):
        mounting = None
    if not groups and not lines and not mounting:
        return

    async def new_page():
        name = f"Assembly-{len(extra['sheets'])+1}"
        result = await adapter.add_sheet(AddSheetParameters(name=name, paper_size="a3", scale="1:4"))
        if not result.is_success or adapter._active_sheet(drawing) != name:
            raise RuntimeError(result.error or f"Sheet not active: {name}")
        extra["sheets"].append(name)

    def add_view(result, role):
        if not result.is_success:
            extra["warnings"].append(f"{role}: {result.error}")
            return None
        name = result.data["name"]
        view = adapter._pack_view(drawing, name)
        extra["views"].append(dict(name=name, role=role, sheet=extra["sheets"][-1]))
        return view

    def dimension(view, targets):
        if not targets:
            return
        names = {p["component"] for p in ports} | {p["cover"] for p in ports}
        data = dimension_assembly(adapter, {view.GetName2(): view}, only=names, wanted=targets)
        dimensions["views"].extend(data["views"])
        dimensions["dimensions_added"] += data["dimensions_added"]
        measured.update(_measurements(data))

    try:
        for (axis, sign), needed in groups.items():
            await new_page()
            orientation = (("left", "right"), ("bottom", "top"), ("back", "front"))[axis][sign > 0]
            scale = min(.3, float(sheet.scale[0])/sheet.scale[1]*1.35)
            result = await adapter.create_drawing_view(dict(model_path=sheet.path, view_type=orientation,
                                                            position_x=119, position_y=212, scale=scale))
            parent = add_view(result, "end")
            if parent is None:
                continue
            name = parent.GetName2()
            box = parent.GetOutline()
            factor = min(1., .155/(box[2]-box[0]), .085/(box[3]-box[1]))
            if factor < 1:
                parent.ScaleDecimal = scale*factor
                adapter.currentModel.EditRebuild3()
                box = parent.GetOutline()
            t = parent.ModelToViewTransform.ArrayData
            if abs(t[axis*3+2]-sign) > 1e-5:
                extra["warnings"].append(f"{name} 端视方向不符，未添加尺寸。")
                continue
            p = min(needed, key=lambda x: x["diameter"])
            xy = [x*1000 for x in _transform(p["point"], t)[:2]]
            targets = {("shaft_diameter", q["component"]) for q in needed} - measured
            # Small rims need a separate, legible leader on a magnified view.
            if p["diameter"]*t[12] < .006 and ("shaft_diameter", p["component"]) in targets:
                radius = max(4., p["diameter"]*t[12]*900)
                mag = min(4., .029*t[12]*1000/radius)
                ratio = max(1, math.floor(mag*10))
                detail = add_view(await adapter.create_detail_view(
                    name, xy, radius, [309, 226], f"{ratio}:10", label="B"), "detail")
                if detail is not None:
                    dimension(detail, {("shaft_diameter", p["component"])})
            dimension(parent, targets-measured)
            if section:
                cut = add_view(await adapter.create_section_view(
                    name, [box[0]*1000-4, xy[1]], [box[2]*1000+4, xy[1]],
                    [119, 85], label="A"), "section")
                if cut is not None:
                    dimension(cut, {("shaft_extension", q["component"]) for q in ports}-measured)
                    section = False
            _note(adapter, f"轴端连接   /   {orientation.upper()}    ·    {p['component']}", .035, .280, .004, True)
            for row in extra["views"]:
                if row["sheet"] != extra["sheets"][-1]:
                    continue
                view = adapter._pack_view(drawing, row["name"])
                bounds = adapter._pack_outline(view)
                row["outline_mm"] = bounds
                if bounds and (bounds[0] < 22 or bounds[1] < 12 or bounds[2] > 408 or bounds[3] > 285):
                    extra["warnings"].append(f"{row['name']} 超出图框，需调整。")
        if mounting:
            await new_page()
            mount = add_view(await adapter.create_drawing_view(dict(
                model_path=sheet.path, view_type=mounting, position_x=190, position_y=165,
                scale=float(sheet.scale[0])/sheet.scale[1])), "mount")
            if mount is not None:
                _note(adapter, "安装面   /   " + mounting.upper(), .035, .280, .004, True)
                data = dimension_assembly(adapter, {mount.GetName2(): mount}, only=bases or None)
                dimensions["views"].extend(data["views"])
                dimensions["dimensions_added"] += data["dimensions_added"]
                if not any(k == "pattern_diameter" for k, c in _measurements(data)):
                    extra["warnings"].append("安装面未发现可唯一识别的四孔组，孔位仍需核对。")
        if lines:
            if not groups or mounting or len(lines) > 8:
                await new_page()
                x, top = .035, .274
            else:
                x, top = .224, .124
            for line, heading in lines:
                if top < .074:
                    await new_page()
                    x, top = .035, .274
                box = _note(adapter, line, x, top, .0035 if heading else .003, heading)
                top = box[1]-.003
                if box[2] > .407:
                    extra["warnings"].append(f"技术要求超出图框：{line}")
        for p in ports:
            for kind, label in (("shaft_diameter", "轴端直径"), ("shaft_extension", "轴伸长度")):
                if (kind, p["component"]) not in measured:
                    extra["warnings"].append(f"{p['component']} 未确认{label}")
    finally:
        if adapter._active_sheet(drawing) != original and not drawing.ActivateSheet(original):
            raise RuntimeError("无法恢复装配图首页")
