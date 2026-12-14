"""Planar clearances of circular holes and axis-aligned rectangular cutouts."""
from itertools import combinations
import math


def clearances(outline, holes, windows, *, hole_edges_only=False):
    """Yield distances with their responsible objects. Touching or overlapping windows give zero."""
    left, bottom, right, top = outline
    for key, (x, y, r) in holes.items():
        for edge, distance in zip(("左边", "下边", "右边", "上边"), (x-left, y-bottom, right-x, top-y)):
            yield distance-r, key, edge
    if hole_edges_only:
        return
    for (key, (x,y,r)), (other, (u,v,s)) in combinations(holes.items(), 2):
        yield math.hypot(x-u, y-v)-r-s, key, other
    for key, (a,b,c,d) in windows.items():
        for edge, distance in zip(("左边", "下边", "右边", "上边"), (a-left, b-bottom, right-c, top-d)):
            yield distance, key, edge
        for other,(x,y,r) in holes.items():
            yield math.hypot(max(a-x,0,x-c), max(b-y,0,y-d))-r, key, other
    for (key,(a,b,c,d)), (other,(e,f,g,h)) in combinations(windows.items(),2):
        yield math.hypot(max(a-g,e-c,0), max(b-h,f-d,0)), key, other


def bounds(shape):
    pts = [tuple(p) for p in shape["vertices"]]
    if len(pts) != 4 or not shape["closed"] or any(shape.get("bulges") or []):
        raise ValueError("缺少闭合直边矩形")
    x, y = zip(*pts)
    if (len(set(pts)) != 4 or len(set(x)) != 2 or len(set(y)) != 2 or
            not all(math.isfinite(n) for n in (*x, *y)) or
            any(a != c and b != d for (a,b),(c,d) in zip(pts, pts[1:] + pts[:1]))):
        raise ValueError("外框不是轴对齐矩形")
    return min(x), min(y), max(x), max(y)


def stations(values, tolerance):
    levels = []
    for v in sorted(values):
        if not levels or v-levels[-1] > tolerance:
            levels.append(v)
    return levels


def check_pattern(expected, facts):
    """Read only mapped entities, without inferring missing members from design dimensions."""
    try:
        outline = bounds(facts[expected["outline"]])
        left,bottom,right,top = outline
        scale = expected["scale"]
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError("视图比例无效")
        tol = scale * 1e-6
        holes = {}
        for key in expected["holes"]:
            x,y = facts[key]["center"]
            r = facts[key]["radius"]
            if not all(math.isfinite(n) for n in (x,y,r)) or r <= 0:
                raise ValueError(f"{key} 圆孔无效")
            holes[key] = (x,y,r)
        if not holes or len(holes) != len(expected["holes"]):
            raise ValueError("阵列成员缺失或重复")
        windows = {key: bounds(facts[key]) for key in expected["windows"]}
        mode, target = expected["mode"], expected["target"]
        if mode in ("clearance", "hole_edge"):
            gaps = list(clearances(outline, holes, windows, hole_edges_only=mode=="hole_edge"))
            minimum = min(d for d,_,_ in gaps)
            pairs = [f"{a} ↔ {b}" for d,a,b in gaps if d <= minimum+tol]
            detail = (f"净距要求 ≥ {target:g} mm，最小 {minimum/scale:.9g} mm，"
                      f"检查 {len(gaps)} 对，限制位置 " + "、".join(pairs[:12]))
            if len(pairs)>12:
                detail += f" 等 {len(pairs)} 处"
            return minimum >= target*scale-tol, detail

        xs = stations([x for x,y,r in holes.values()],tol)
        ys = stations([y for x,y,r in holes.values()],tol)
        cells = set()
        for key,(x,y,r) in holes.items():
            if min(x-left,right-x,y-bottom,top-y) < r-tol:
                raise ValueError(f"{key} 越过板边")
            cell = (next(u for u in xs if abs(x-u)<=tol), next(v for v in ys if abs(y-v)<=tol))
            if cell in cells:
                raise ValueError(f"{key} 孔位重复")
            cells.add(cell)
        grid = f"{len(xs)} 列 × {len(ys)} 排，共 {len(holes)} 孔"
        if len(cells) != len(xs)*len(ys):
            positions = "、".join(f"{k} ({(x-left)/scale:g}, {(y-bottom)/scale:g})"
                                  for k,(x,y,_) in list(holes.items())[:12])
            return False, f"{grid}，孔位未填满矩形阵列。相对板左下角 mm · {positions}"
        if mode == "grid":
            return [len(xs), len(ys)] == target, grid
        if mode == "corner" and (len(xs),len(ys)) != (2,2):
            return False, grid + "，需要四角孔"
        if mode not in ("corner", "vertical", "horizontal"):
            raise ValueError("未知孔位约束")
        margins = []
        for key,(x,y,_) in holes.items():
            if mode != "vertical":
                if x-xs[0]<=tol:
                    margins.append((key, "左", x-left))
                if xs[-1]-x<=tol:
                    margins.append((key, "右", right-x))
            if mode != "horizontal":
                if y-ys[0]<=tol:
                    margins.append((key, "下", y-bottom))
                if ys[-1]-y<=tol:
                    margins.append((key, "上", top-y))
        worst = max(margins, key=lambda item: abs(item[2]-target*scale))
        passed = abs(worst[2]-target*scale) <= tol
        detail = f"{grid}，孔心边距要求 {target:g} mm，核对 {len(margins)} 处"
        return passed, detail + (f"，均为 {target:g} mm" if passed else
                                 f"，{worst[0]} 至{worst[1]}边 {worst[2]/scale:.9g} mm")
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, StopIteration) as exc:
        return False, f"孔阵列测量失败，{exc}"
