"""Resolve directed one-dimensional layouts before expanding CAD features."""
import math
from copy import deepcopy

from pydantic import BaseModel, ConfigDict, Field

from cad_interval import PositionQuestion
from cad_parameter_space import axis_constraints, project_lengths
from engineering_parameters import FACTORS
from cad_plan_contract import MAX_PLAN_FEATURES, HOSTED_OPENING_KINDS, _finite_point


class AxisLayout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    start_margin: float | None = Field(default=None, gt=0)
    end_margin: float | None = Field(default=None, gt=0)
    centered: bool = False
    columns: int | None = Field(default=None, ge=2, lt=MAX_PLAN_FEATURES)


def solve_axis(total, repeats, step, layout, clearance=0):
    """The host supplies total length. Centering is an independent constraint."""
    if (type(repeats) is not int or repeats < 1 or not _finite_point([total, clearance])
            or total <= 0 or clearance < 0 or (step is not None and
            (not _finite_point([step, 0]) or step <= 0))):
        raise ValueError("轴向定位需要正的宿主长度、重复次数和有效尺寸。")
    given = dict(total=total, first=layout.start_margin, step=step, last=layout.end_margin, diameter=2*clearance)
    # A rational pitch may have rounded when written back to the numeric plan.
    # With two independent anchors, rederive it and check the redundant value below.
    anchors = sum(v is not None for v in (layout.start_margin, layout.end_margin)) + layout.centered
    if anchors >= 2:
        given["step"] = None
    restrictions = {k: [] if v is None else [("exact", v)] for k,v in given.items()}
    equations, gaps = axis_constraints(repeats, layout.centered, {k:k for k in given})
    try:
        bounds = project_lengths(equations, restrictions, strict=gaps)
    except ValueError as exc:
        raise ValueError("定位条件不一致，或对象相切、超出宿主边界。") from exc
    values = {}
    for key in ("first", "step", "last"):
        lower, upper = bounds[key]["minimum"], bounds[key]["maximum"]
        if lower != upper:
            name = "起侧边距" if key == "first" else ("孔距" if layout.columns else "洞宽")
            raise PositionQuestion(f"沿轴定位尚未唯一确定。请补充{name}或等效定位条件，"
                                   f"{name}的可行区间为 {float(lower):.12g} 至 {float(upper):.12g}（不含端点，图纸单位）。")
        values[key] = float(lower)
    if step is not None and abs(values["step"] - step) > 4*max(math.ulp(step), math.ulp(values["step"])):
        raise ValueError("指定跨度与两侧边距推导的跨度冲突。")
    return values


def _locate(key, unit, *args):
    try:
        return solve_axis(*args)
    except PositionQuestion as exc:
        raise PositionQuestion(f"{key}（{unit}）{exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{key} 的定位条件冲突。{exc}") from exc


def normalize_pitch_bindings(plan, bindings):
    """Collapse redundant draft pitch fields only for the same source and value."""
    if not isinstance(plan, dict) or not bindings:
        return plan, bindings
    plan, bindings = deepcopy(plan), dict(bindings)
    for feature in plan.get("features") or []:
        if not isinstance(feature, dict) or feature.get("kind") != "hole_pattern":
            continue
        key = feature.get("id")
        owners = [p for p in plan.get("hole_patterns") or []
                  if isinstance(p, dict) and p.get("holes") == [key]]
        if len(owners) != 1:
            continue
        owner = owners[0]
        canonical = f"hole_patterns.{owner.get('id')}.pitch_x"
        if canonical not in bindings:
            continue
        geometry = feature.get("geometry") or {}
        if not isinstance(geometry, dict):
            continue
        for prefix, container in (("", geometry), ("axis_layout.", geometry.get("axis_layout"))):
            path = f"features.{key}.geometry.{prefix}pitch_x"
            if path not in bindings:
                continue
            if bindings[path] != bindings[canonical]:
                raise ValueError(f"{path} 与 {canonical} 的孔距来源冲突。")
            if isinstance(container, dict) and "pitch_x" in container:
                if container["pitch_x"] != owner.get("pitch_x"):
                    raise ValueError(f"{path} 与 {canonical} 的孔距数值冲突。")
                del container["pitch_x"]
            del bindings[path]
    return plan, bindings


def _layouts(data):
    features = data.get("features", [])
    if any(not isinstance(f, dict) or not isinstance(f.get("geometry", {}), dict)
           or not isinstance(f.get("id"), str) or not isinstance(f.get("kind"), str) for f in features):
        raise ValueError("定位计划需要有效的特征 ID、类型和几何对象。")
    for feature in features:
        g = feature.get("geometry", {})
        if "axis_layout" not in g:
            continue
        key = feature["id"]
        kind = feature["kind"].casefold()
        layout = AxisLayout.model_validate(g["axis_layout"])
        pattern = None
        if kind == "hole_pattern":
            patterns = data.get("hole_patterns", [])
            if not isinstance(patterns, list) or not all(isinstance(p, dict) for p in patterns):
                raise ValueError("hole_patterns 需要对象列表。")
            candidates = [p for p in patterns if p.get("holes") == [key]]
            if len(candidates) != 1:
                raise ValueError(f"{key} 需要唯一的所属底板和独立孔组。")
            pattern = candidates[0]
            host_id = pattern.get("outline")
        elif kind in HOSTED_OPENING_KINDS:
            host_id = g.get("wall")
        else:
            raise ValueError(f"{key} 不支持 axis_layout。")
        hosts = [f for f in features if f["id"] == host_id]
        if len(hosts) != 1 or hosts[0].get("view") != feature.get("view"):
            raise ValueError(f"{key} 需要同一视图的唯一宿主。")
        host = hosts[0]
        yield key, g, host, layout, pattern


def parameter_axes(data, paths, facts):
    """Keep local coordinates private. Only bindings connect a layout to source evidence."""
    if not isinstance(data, dict) or not isinstance(data.get("features", []), list):
        return
    unit = data.get("unit", "mm")
    if unit not in FACTORS:
        raise ValueError("资料参数需要有效的图纸长度单位。")
    for key, g, host, layout, pattern in _layouts(data):
        geom, host_id = host.get("geometry", {}), host["id"]
        if pattern is not None:
            if not layout.columns or host["kind"].casefold() not in {"rectangle","rectangular_plate"}:
                raise ValueError("孔阵列轴向定位需要列数和矩形底板。")
            fields = dict(total=f"features.{host_id}.geometry.width",
                          diameter=f"features.{key}.geometry.diameter",
                          step=f"hole_patterns.{pattern.get('id')}.pitch_x")
            values = dict(total=geom.get("width"), diameter=g.get("diameter"), step=pattern.get("pitch_x"))
        else:
            points = geom.get("points")
            if (host["kind"].casefold() != "wall" or layout.columns is not None or
                    not isinstance(points, list) or len(points)!=2 or not all(map(_finite_point, points))):
                raise ValueError("开口定位需要一段有向直墙。")
            if any(path.startswith(f"features.{host_id}.geometry.points.") and
                   facts.get(paths[path], {}).get("status") == "pending" for path in paths):
                continue  # Unknown wall direction makes Euclidean length nonlinear.
            fields = dict(step=f"features.{key}.geometry.width")
            values = dict(total=math.dist(*points), diameter=0, step=g.get("width"))
        variables = {name: paths[path] for name,path in fields.items() if paths.get(path) in facts}
        if not any(facts[k]["status"] == "pending" for k in variables.values()):
            continue
        if any(facts[k]["unit"] not in FACTORS for k in variables.values()):
            raise ValueError("轴向定位只能绑定长度参数。")
        values.update(first=layout.start_margin, last=layout.end_margin)
        for name in variables:
            values[name] = None  # Never treat a planner placeholder as evidence.
        if any(not _finite_point([v,0]) for name,v in values.items()
               if name not in variables and (v is not None or name in {"total","diameter"})):
            raise ValueError("轴向定位缺少有效的宿主长度或孔径。")
        repeats = layout.columns-1 if layout.columns else 1
        def term(name, default):
            if name in variables:
                return facts[variables[name]]["label"]
            return default if values[name] is None else f"{values[name]:g}{unit}"
        equation = (f"结构 {key} {term('total','总长')}={term('first','起距')}+"
                    f"{repeats}×{term('step','孔距' if pattern else '洞宽')}+{term('last','终距')}"
                    + ("（居中）" if layout.centered else "")
                    + (f"，孔径 {term('diameter','待定')}" if pattern else ""))
        yield dict(clause="axis:"+key, equation=equation, variables=variables, values=values,
                   unit=unit, repeats=repeats, columns=layout.columns, centered=layout.centered)


def expand_axis_layouts(data, checks):
    unit = data.get("unit", "mm")
    for key, g, host, layout, pattern in _layouts(data):
        g.pop("axis_layout")
        geom, host_id = host.get("geometry", {}), host["id"]
        if pattern is not None:
            grid, diameter = g.get("grid"), g.get("diameter")
            if (not layout.columns or not isinstance(grid, dict) or set(grid) != {"y"}
                    or not isinstance(grid["y"], list) or not grid["y"]
                    or len(grid["y"])*layout.columns >= MAX_PLAN_FEATURES or "centers" in g
                    or not _finite_point([diameter, 0]) or diameter <= 0):
                raise ValueError(f"{key} 请提供 columns、正孔径和 grid.y，不要同时填写孔心或 grid.x。")
            origin = geom.get("origin", [0, 0])
            if (host["kind"].casefold() not in {"rectangle", "rectangular_plate"}
                    or not _finite_point(origin) or "face_vertices" in geom or "points" in geom):
                raise ValueError("孔阵列轴向定位需要由原点和宽高确定的矩形板。")
            total, repeats = geom.get("width"), layout.columns - 1
            solved = _locate(key, unit, total, repeats, pattern.get("pitch_x"), layout, diameter/2)
            grid["x"] = [origin[0] + solved["first"] + i*solved["step"] for i in range(layout.columns)]
            pattern["pitch_x"] = solved["step"]
            ids = [host_id, *(f"{key}_{i+1}" for i in range(layout.columns*len(grid["y"])))]
        else:
            points = geom.get("points")
            if (host["kind"].casefold() != "wall" or not isinstance(points, list) or len(points) != 2
                    or not all(map(_finite_point, points)) or layout.columns is not None or "offset" in g):
                raise ValueError("开口轴向定位需要一段完整墙体，不能同时填写 columns 或 offset。")
            total, repeats = math.dist(*points), 1
            solved = _locate(key, unit, total, repeats, g.get("width"), layout)
            g.update(width=solved["step"], offset=solved["first"])
            ids = [host_id+".start_cap", key+".start_jamb", key+".end_jamb", host_id+".end_cap"]
        checks.append(dict(id="axis:"+key, kind="axis_layout_relation", target=key, severity="error",
                           expected=dict(ids=ids, columns=layout.columns, total=total, **solved)))
