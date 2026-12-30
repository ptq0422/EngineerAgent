"""Small, repeatable features over the existing native MCP batches (millimetres)."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, TypeAdapter, model_validator

from solidworks_tools import validate_arguments


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Plate(Params):
    length: PositiveFloat
    width: PositiveFloat
    thickness: PositiveFloat


class Corners(Params):
    diameter: PositiveFloat
    offset: PositiveFloat = 10


class Round(Params):
    radius: PositiveFloat


class Hole(Params):
    diameter: PositiveFloat
    x: float = 0
    y: float = 0


class Step(Params):
    kind: Literal["picked", "plate", "corners", "hole", "round", "create_extruded_profile",
                  "create_cut_profile", "create_hole_group", "add_fillet", "set_dimension"]
    params: dict

    @model_validator(mode="after")
    def normalize_splines(self):
        if self.kind not in ("create_extruded_profile", "create_cut_profile"):
            return self
        entities = self.params.get("entities")
        if not isinstance(entities, list):
            return self
        for index, entity in enumerate(entities):
            if not isinstance(entity, dict) or entity.get("tool") != "add_spline":
                continue
            params = entity.get("params")
            points = params.get("points") if isinstance(params, dict) else None
            field = f"entities[{index}].add_spline.points"
            if not isinstance(points, list) or len(points) < 2:
                raise ValueError(f"{field} 至少需要两个二维坐标点")
            normalized = []
            for i, point in enumerate(points):
                if isinstance(point, (list, tuple)) and len(point) == 2:
                    point = {"x": point[0], "y": point[1]}
                if not isinstance(point, dict) or not all(type(point.get(k)) in (int, float) for k in ("x", "y")):
                    raise ValueError(f'{field}[{i}] 需要数值坐标，例如 {{"x": 0, "y": 40}}')
                normalized.append(point)
            params["points"] = normalized
        return self


class Edit(Params):
    steps_json: str = Field(max_length=24000, description="JSON array of {kind,params} in execution order")
    replace_from: int = Field(ge=0, description="0 appends. N replaces step N and all following steps, one-based")
    final: bool = Field(description="True when these operations finish the request")


STEPS = TypeAdapter(list[Step])
NATIVE = {"create_extruded_profile", "create_cut_profile", "create_hole_group", "add_fillet", "set_dimension"}
LABELS = {"picked": "编辑选中几何", "plate": "拉伸底板", "corners": "创建四角孔", "hole": "创建孔", "round": "创建圆角",
          "create_extruded_profile": "拉伸轮廓", "create_cut_profile": "切除轮廓",
          "create_hole_group": "创建孔组", "add_fillet": "创建圆角", "set_dimension": "修改尺寸"}


def compile_step(step, plate, catalog):
    kind, p = step.kind, step.params
    if kind == "picked":
        return kind, p, plate
    sketch = {"plane": "Front Plane"}
    if kind == "plate":
        if plate:
            raise ValueError("已有底板，请替换原步骤")
        plate = Plate(**p)
        x, y = plate.length / 2, plate.width / 2
        kind, p = "create_extruded_profile", dict(
            sketch=sketch, feature={"depth": plate.thickness},
            entities=[dict(tool="add_rectangle", params=dict(x1=-x, y1=-y, x2=x, y2=y))])
    elif kind in ("corners", "hole"):
        if kind == "corners":
            holes = Corners(**p)
            if not plate:
                raise ValueError("四角孔需要底板")
            x, y = plate.length / 2 - holes.offset, plate.width / 2 - holes.offset
            if min(x, y, holes.offset) <= holes.diameter / 2:
                raise ValueError("孔重叠或超出底板")
            points = [(i, j) for i in (-x, x) for j in (-y, y)]
        else:
            holes = Hole(**p)
            points = [(holes.x, holes.y)]
        kind, p = "create_hole_group", dict(
            sketch=sketch, feature=dict(depth=1, end_condition="ThroughAllBoth"),
            circles=[dict(center_x=i, center_y=j, radius=holes.diameter / 2) for i, j in points])
    elif kind == "round":
        if not plate:
            raise ValueError("四条竖边圆角需要底板")
        radius = Round(**p).radius
        if radius >= min(plate.length, plate.width) / 2:
            raise ValueError("圆角半径过大")
        kind, p = "add_fillet", dict(radius=radius, edge_names=[
            f"edge_mm:{i * plate.length / 2},{j * plate.width / 2},{plate.thickness / 2}"
            for i in (-1, 1) for j in (-1, 1)])
    if kind not in NATIVE or kind not in catalog:
        raise ValueError("当前 MCP 不支持该操作")
    json.dumps(p, allow_nan=False)
    validate_arguments(catalog[kind], {"input_data": p})
    return kind, p, plate


PROMPT = """你直接操作一个已打开的 SolidWorks 零件。只执行当前指令，不分析、不确认、不输出方案。
调用 edit_part，在 steps_json 传 JSON 数组，例如 [{"kind":"plate","params":{"length":100,"width":80,"thickness":10}}]。
单位 mm，默认合理尺寸。plate 位于 Front Plane，中心原点，向 +Z 拉伸。
corners 参数 diameter,offset(边距默认10)，hole 参数 diameter,x,y(默认中心)，均为通孔。
round 参数 radius，表示底板四条竖边圆角。优先用上述语义步骤。多特征可在一次调用内顺序给出。
replace_from=0 追加。改长宽、孔径等无驱动尺寸时，replace_from=被改步骤序号(从1起)，
必须同时给出该步及之后所有保留步骤，系统重算孔位和圆角。勿重复创建已有特征。
厚度优先用 set_dimension 参数 name(真实 full_name),value，replace_from=0。
其他轮廓可用 create_extruded_profile/create_cut_profile，参数 sketch:{plane:'Front Plane'},
entities:[{tool:'add_circle',params:{center_x,center_y,radius}}],feature:{depth}。
样条使用 add_spline，params.points 为 [{"x":0,"y":40},{"x":24,"y":42},...]，按轮廓顺序排列。
可调用 describe_feature 查询原生工具参数，原生 params 是 input_data 内部对象。
完成本次请求设 final=true。不执行文件操作。无法完成时只给一句简短原因。"""
