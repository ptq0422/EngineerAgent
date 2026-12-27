"""Compute the section in part coordinates before opening a native sketch (mm)."""
from math import cos, sin, hypot, radians
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat


class Placement(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    shape: Literal["box", "cylinder", "hole", "slot_box", "gusset", "polygon", "cut_polygon"] = Field(
        description="长方体、圆柱、圆孔、矩形切除、两垂直面间三角加强筋、多边形拉伸或切除")
    outline: list[tuple[float, float]] | None = Field(default=None, min_length=3, max_length=48,
        description="多边形按顺序给出局部二维顶点，自动闭合、居中并按 width 和可选 height 缩放")
    width: PositiveFloat = Field(description="面内第一方向尺寸，圆形为直径；加强筋为第一条直角边")
    height: PositiveFloat | None = Field(default=None, description="面内第二方向尺寸，默认等于 width")
    depth: PositiveFloat | None = Field(default=None, description="法向拉伸长度；切除省略则贯穿；加强筋为厚度")
    anchor: Literal["center", "click", "edge", "between", "middle", "points"] = "center"
    u: float = Field(default=0, description="沿局部第一方向移动 mm")
    v: float = Field(default=0, description="沿局部第二方向移动 mm，选边时正值朝面内")
    gap: float = Field(default=0, ge=0, description="与基准面的法向间距，正值生成独立实体")
    angle: float = Field(default=0, description="沿法线右手旋转角度，垂直于参考边为90")
    merge: bool = Field(default=True, description="贴合并合并；单独零件用 false 在零件内生成独立实体")
    count: int = Field(default=1, ge=1, le=48)
    pitch: PositiveFloat | None = Field(default=None, description="沿第一方向阵列的中心距，选直边时省略则均布")
    reference: int = Field(default=1, ge=1, le=12, description="主基准序号，从1起")
    guide: int | None = Field(default=None, ge=1, le=12, description="辅助面、边或点的序号")


def delta(a, b):
    return [x-y for x, y in zip(a, b, strict=True)]


def dot(a, b):
    return sum(x*y for x, y in zip(a, b, strict=True))


def move(p, axis, d):
    return [x+d*y for x, y in zip(p, axis, strict=True)]


def unit(v):
    length = hypot(*v)
    if length < 1e-6:
        raise ValueError("参考方向重合，请重新选择")
    return [x/length for x in v]


def cross(a, b):
    return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]


def project(p, origin, n):
    return move(p, n, -dot(delta(p, origin), n))


def center(face):
    return project(face["center"], face["point"], unit(face["normal"]))


def frame(face, edge=None):
    n = unit(face["normal"])
    if edge:
        if edge.get("curve") != "line" or abs(dot(edge["direction"], n)) > 1e-5:
            raise ValueError("请选择与基准面平行的直边")
        a = edge["direction"]
    else:
        a = [1, 0, 0] if abs(n[0]) < 0.9999 else [0, 1, 0]
    v = unit(cross(n, a))
    if edge and dot(v, delta(center(face), edge["point"])) < 0:
        v = [-x for x in v]
    return unit(cross(v, n)), v, n


def gusset(spec, face, other):
    a, b = unit(face["normal"]), unit(other["normal"])
    if abs(dot(a, b)) > 1e-5 or not spec.depth:
        raise ValueError("三角筋需要两个互相垂直的平面和筋厚")
    if spec.count != 1 or spec.gap or spec.angle or spec.v:
        raise ValueError("三角筋仅支持沿交线移动")
    n = unit(cross(a, b))
    axis = max(range(3), key=lambda i: abs(n[i]))
    if abs(n[axis]) < 0.999999:
        raise ValueError("三角筋的交线需平行于模型主轴")
    p = project(center(face), other["point"], b)
    p = move(p, n, dot(delta(center(other), p), n)/2 + spec.u)
    plane = ["Right Plane", "Top Plane", "Front Plane"][axis]
    return dict(sketch=dict(reference=plane), offset=p[axis], origin=p, normal=n,
                polygons=[[p, move(p, b, spec.width), move(p, a, spec.height or spec.width)]],
                circles=[], feature=dict(depth=spec.depth, both_directions=True, merge_result=spec.merge))


def plan(spec, hits):
    if spec.reference > len(hits) or (spec.guide and spec.guide > len(hits)):
        raise ValueError("引用的选择编号不存在")
    face = hits[spec.reference - 1]
    rest = [h for h in hits if h is not face]
    other = hits[spec.guide - 1] if spec.guide else next(iter(rest), None)
    if other is face:
        raise ValueError("请指定不同的参考对象")
    if face["surface"] != "plane":
        raise ValueError("请点选平面，或从平面一侧选择边或顶点")
    if spec.shape == "gusset":
        if not other or other["surface"] != "plane":
            raise ValueError("请选择两个垂直平面")
        return gusset(spec, face, other)
    edge = next((h for h in (face, other) if h and h["kind"] == "edge"), None)
    u, v, n = frame(face, edge)
    depth, gap = spec.depth, spec.gap
    origin = center(face)
    anchors = [origin]
    cut = spec.shape in ("hole", "slot_box", "cut_polygon")
    outline = None
    if spec.shape in ("polygon", "cut_polygon"):
        outline = scaled_outline(spec)
    elif spec.outline:
        raise ValueError("轮廓顶点只适用于多边形")
    if spec.anchor in ("between", "middle"):
        if not other or other["surface"] != "plane" or abs(dot(other["normal"], n)) < 0.99999:
            raise ValueError("请选择两个平行平面")
        distance = dot(delta(other["point"], origin), n)
        if distance <= 0.001 or dot(other["normal"], n) > 0:
            raise ValueError("请选择间隙内两个相向的平面")
        middle = project(center(other), origin, n)
        anchors = [move(origin, delta(middle, origin), 0.5)]
        if cut or gap:
            raise ValueError("面间建模请使用实体并取消额外间距")
        if spec.anchor == "between":
            depth = distance
        elif depth and depth <= distance:
            gap = (distance - depth)/2
        else:
            raise ValueError("居中隔板厚度须在两面间距内")
    elif spec.anchor == "edge":
        if not edge:
            raise ValueError("请选择一条直边作为定位基准")
        anchors = [project(move(edge["start_mm"], delta(edge["end_mm"], edge["start_mm"]), 0.5), origin, n)]
    elif spec.anchor == "points":
        if any(abs(dot(delta(h["point"], origin), n)) > 0.01 for h in hits):
            raise ValueError("多个定位点应位于同一个草图平面")
        anchors = [h["point"] for h in hits]
    elif spec.anchor == "click" or face["kind"] in ("vertex", "point"):
        anchors = [face["point"]]
    if cut and gap:
        raise ValueError("切除暂不支持离面间距")
    if not cut and not depth:
        raise ValueError("请指定拉伸深度")
    pitch = spec.pitch or (edge["length_mm"]/spec.count if edge else 0)
    if spec.count > 1 and (not pitch or len(anchors) > 1):
        raise ValueError("请指定阵列间距或选择单条直边")
    angle = radians(spec.angle)
    x = move([c*cos(angle) for c in u], v, sin(angle))
    y = cross(n, x)
    polygons, circles = [], []
    for p in anchors:
        p = move(move(move(p, u, spec.u), v, spec.v), n, gap)
        for i in range(spec.count):
            q = move(p, u, pitch * (i-(spec.count-1)/2))
            if outline:
                polygons.append([move(move(q, x, s), y, t) for s, t in outline])
            elif spec.shape in ("box", "slot_box"):
                polygons.append([move(move(q, x, s*spec.width/2), y, t*(spec.height or spec.width)/2)
                                 for s, t in [(-1,-1), (1,-1), (1,1), (-1,1)]])
            else:
                circles.append((q, spec.width/2))
    feature = (dict(depth=depth or 1, end_condition="Blind" if depth else "ThroughAll") if cut
               else dict(depth=depth, merge_result=spec.merge and not gap))
    return dict(sketch=dict(face_id=face["face_id"]), offset=gap, origin=move(origin, n, gap), normal=n,
                polygons=polygons, circles=circles, feature=feature, cut=cut)


def scaled_outline(spec):
    points = spec.outline
    if not points:
        raise ValueError("请给出多边形的轮廓顶点")
    if points[0] == points[-1]:
        points = points[:-1]
    xs, ys = zip(*points)
    length, height = max(xs)-min(xs), max(ys)-min(ys)
    if len(set(points)) != len(points) or min(length, height) < 1e-6 or len(points) < 3:
        raise ValueError("多边形轮廓退化或存在重复点")
    cx, cy = (max(xs)+min(xs))/2, (max(ys)+min(ys))/2
    sx = spec.width / length
    sy = spec.height / height if spec.height else sx
    return [((x-cx)*sx, (y-cy)*sy) for x,y in points]


def sketch_entities(section, transform):
    origin, axes = transform["point"], transform["axes"]
    def xy(p):
        d = delta(p, section["origin"])
        q = [a + dot(d, row) for a, row in zip(origin, zip(*axes))]
        if abs(q[2]) > 0.01:
            raise ValueError("基准面与目标位置不一致")
        return q[:2]
    out = []
    for poly in section["polygons"]:
        coords = [xy(p) for p in poly]
        for (a,b), (c,d) in zip(coords, coords[1:] + coords[:1]):
            out.append(dict(tool="add_line", params=dict(x1=a, y1=b, x2=c, y2=d)))
    for p, r in section["circles"]:
        a, b = xy(p)
        out.append(dict(tool="add_circle", params=dict(center_x=a, center_y=b, radius=r)))
    return out, dot(section["normal"], [a[2] for a in axes]) < 0
