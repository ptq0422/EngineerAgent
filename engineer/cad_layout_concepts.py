"""Compare rectangular zoning concepts without rendering or publishing candidates."""
from collections import defaultdict
from hashlib import sha256
import math
import re

from cad_layout_refinement import Refinement, refine
from pydantic import BaseModel, ConfigDict, Field


class Zone(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=20, pattern=r"\S")
    x: int = Field(ge=0, le=1000000)
    y: int = Field(ge=0, le=1000000)
    width: int = Field(gt=0, le=1000000)
    height: int = Field(gt=0, le=1000000)


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")
    width: int = Field(gt=0, le=1000000)
    height: int = Field(gt=0, le=1000000)
    zones: list[Zone] = Field(min_length=2, max_length=32)


class LayoutBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refinement: Refinement | None = None
    layouts: list[Layout] = Field(min_length=2, max_length=3)


class LayoutChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=16, max_length=16)
    reason: str = Field(min_length=1, max_length=300, pattern=r"\S")


def area_goal(contract):
    hits = []
    for row in contract["clauses"]:
        if row.get("withdrawnBy") or row.get("withdraws"):
            continue
        text = row["text"]
        if re.search(r"套内|净面积|使用面积|建筑面积|公摊|施工图", text):
            raise ValueError("当前概念分区按单层外轮廓面积计算，请核对面积口径和限制条件。")
        for match in re.finditer(r"(?<![\d.])([0-9]+(?:\.[0-9]+)?)\s*(?:平方米|㎡|m²|m2\b|平(?!方))", text, re.I):
            if (re.search(r"(?:[-~～—至<>≤≥]|不超过|至少|不低于|不少于|至多|大于|小于|最多|最少)\s*$", text[:match.start()])
                    or re.match(r"\s*(?:以上|以下|以内|[~～—至-])", text[match.end():])):
                raise ValueError("区间或单侧面积限制不能作为唯一目标面积。")
            hits.append((row["id"], float(match[1])))
    if len(hits) != 1 or not 0 < hits[0][1] <= 1000000:
        raise ValueError("需要原文中唯一的外轮廓目标面积（平方米）。")
    return hits[0]


def inspect_layout(layout, goal):
    errors = []
    w,h = layout.width, layout.height
    if not math.isclose(w*h/1e6, goal, abs_tol=1e-9, rel_tol=0):
        errors.append("外轮廓面积偏离目标")
    zones = layout.zones
    if len({z.name.strip() for z in zones}) != len(zones):
        errors.append("分区名称重复")
    if sum(z.width*z.height for z in zones) != w*h:
        errors.append("分区面积和与外轮廓不符")
    adjacency = []
    for i,a in enumerate(zones):
        if a.x+a.width > w or a.y+a.height > h:
            errors.append(f"{a.name} 越界")
        for b in zones[:i]:
            dx = min(a.x+a.width,b.x+b.width)-max(a.x,b.x)
            dy = min(a.y+a.height,b.y+b.height)-max(a.y,b.y)
            if min(dx,dy) > 0:
                errors.append(f"{a.name} 与 {b.name} 重叠")
            elif min(dx,dy) == 0 and max(dx,dy)>0:
                adjacency.append([a.name,b.name,max(dx,dy)])
    return dict(name=layout.name, area=w*h/1e6, perimeter=2*(w+h)/1000,
                partitionLength=(sum(z.width+z.height for z in zones)-w-h)/1000 if not errors else None,
                areas={z.name:z.width*z.height/1e6 for z in zones}, sharedEdgesMm=adjacency,
                errors=errors[:10])


def compare(layouts, contract, refinement=None):
    batch = LayoutBatch(layouts=layouts, refinement=refinement)
    spec = batch.refinement
    if spec and len({tuple(sorted(z.name for z in l.zones)) for l in batch.layouts}) != 1:
        raise ValueError("深化比较需要相同的房间清单。")
    clause, goal = area_goal(contract)
    result, seen = [], set()
    if len({layout.name.strip() for layout in batch.layouts}) != len(batch.layouts):
        raise ValueError("候选方案名称需要互不重复。")
    for layout in batch.layouts:
        signature = sorted((z.x,z.y,z.width,z.height) for z in layout.zones)
        token = sha256((layout.model_dump_json()+(spec.model_dump_json() if spec else "")).encode()).hexdigest()[:16]
        row = inspect_layout(layout, goal)
        if tuple(signature) in seen:
            row["errors"].append("与前一候选的几何分区重复")
        if not row["errors"] and spec:
            try:
                row["detail"] = refine(layout,spec)
            except ValueError as exc:
                row["errors"].append(str(exc))
        if not row["errors"]:
            seen.add(tuple(signature))
        result.append(dict(**row, token=token, layout=layout.model_dump()))
    report = dict(clause=clause, target=goal, candidates=result, ready=len(seen)>=2)
    if spec:
        report["refinement"] = spec.model_dump()
        valid = [r for r in result if not r["errors"]]
        if valid:
            report["recommended"] = min(valid,key=lambda r: (r["detail"]["after"]["worst"],
                r["detail"]["after"]["total"],r["partitionLength"]))["token"]
    return report


def select(comparison, choice):
    choice = LayoutChoice.model_validate(choice)
    if not comparison or not comparison["ready"]:
        raise ValueError("请先比较至少两个不同且通过几何检查的分区方案。")
    selected = next((r for r in comparison["candidates"] if r["token"]==choice.token), None)
    if not selected or selected["errors"]:
        raise ValueError("所选方案已失效或几何检查未通过。")
    return Layout.model_validate(selected["layout"]), dict(**comparison, selected=choice.token, reason=choice.reason)


def drawing(layout):
    """Emit one outside loop and the union of internal edges, once per segment."""
    w,h = layout.width,layout.height
    features = [dict(id="envelope",kind="rectangle",view="layout",geometry=dict(width=w,height=h))]
    ops, edges = [], defaultdict(list)
    def label(key, content, x, y, height, kind="text"):
        ops.append(dict(id=key,kind=kind,inputs=dict(view="layout"),
                        parameters=dict(content=content,insertion_point=[x,y],height=height)))
    for i,z in enumerate(layout.zones):
        if z.x:
            edges[0,z.x].append((z.y,z.y+z.height))
        if z.y:
            edges[1,z.y].append((z.x,z.x+z.width))
        area = f"{z.width*z.height/1e6:g} m²"
        size = min(min(w,h)/48,z.width/(max(len(z.name),len(area)*0.65)+2),z.height/5)
        label(f"name{i}",z.name,z.x+(z.width-len(z.name)*size)/2,z.y+z.height/2+size*.25,size)
        label(f"area{i}",area,z.x+(z.width-len(area)*size*.5)/2,z.y+z.height/2-size*1.35,size*.8)
    for (axis,pos),segments in sorted(edges.items()):
        merged = []
        for a,b in sorted(segments):
            if merged and a == merged[-1][1]:
                merged[-1][1] = b
            else:
                merged.append([a,b])
        for pair in merged:
            points = [[pos,t] if axis==0 else [t,pos] for t in pair]
            features.append(dict(id=f"edge{len(features)}",kind="line",view="layout",geometry=dict(points=points)))
    size = min(w,h)/48
    label("heading",f"{layout.name}  |  概念分区  ·  外轮廓 {w*h/1e6:g} m²",0,h+2*size,size*1.25,"view_label")
    label("legend","分区含分隔线，不计墙厚。共边不表示通行。非施工图。",0,-3*size,size*.8,"technical_note")
    for i,axis in enumerate("xy"):
        ops.append(dict(id=f"span{axis}",kind="anchored_dimension",
                        inputs=dict(anchors=["envelope:vertex.0",f"envelope:vertex.{1 if not i else 3}"]),
                        parameters=dict(axis=axis)))
    return dict(unit="mm",views=[dict(id="layout",kind="top")],features=features,operations=ops)
