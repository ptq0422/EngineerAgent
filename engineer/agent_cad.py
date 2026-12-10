"""Structured inputs for CAD clarification, source inspection and edits."""

import math
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.exceptions import HTTPException


Handle = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[0-9A-Fa-f]{1,16}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Coordinate = Annotated[float, Field(ge=-1e8, le=1e8)]
Point2D = tuple[Coordinate, Coordinate]
NATIVE_GEOMETRY_EDITS = frozenset({"line_endpoints", "polyline_vertices", "dimension_witnesses"})


class CadQuestion(BaseModel):
    label: Label
    prompt: Label
    options: list[Label] = Field(default_factory=list, max_length=12)


class CadClarification(BaseModel):
    workflow: Literal["create", "modify", "undetermined"]
    questions: list[CadQuestion] = Field(min_length=1, max_length=8)


class CadSource(BaseModel):
    source: str = Field(min_length=1, max_length=1500, description="对话成果 UUID 或工作区 DWG 相对路径。")


class CadInspection(CadSource):
    handle: Handle | None = None
    handles: list[Handle] = Field(default_factory=list, max_length=40, description="一次读取已定位的多个实体句柄。")
    layer: Label | None = None
    object_type: Label | None = Field(default=None, description="如 AcDbCircle、AcDbLine、AcDbText。")
    offset: int = Field(default=0, ge=0)


class CadEdit(BaseModel):
    handle: Handle


class CadGeometryEdit(CadEdit):
    model_config = ConfigDict(extra="forbid")

    def require(self, actual, types, fields):
        if actual.get("type") not in types or any(actual.get(field) is None for field in fields):
            raise HTTPException(422, f"实体 #{self.handle} 的类型或几何信息不足，请核对目标后重新规划。")


class LineEndpointsEdit(CadGeometryEdit):
    operation: Literal["line_endpoints"]
    start: Point2D | None = None
    end: Point2D | None = None

    def tool_call(self, actual):
        self.require(actual, {"AcDbLine"}, ("start", "end"))
        start, end = ([*point, actual[key][2]] if point is not None else actual[key]
                      for key, point in (("start", self.start), ("end", self.end)))
        if (self.start is None and self.end is None) or math.dist(start, end) <= 1e-7:
            raise HTTPException(422, f"直线 #{self.handle} 需要新的端点，且起终点不能重合。")
        return "line_set_endpoints", {"start": start, "end": end}, {"start": start, "end": end}


class VertexEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0, description="从 0 开始的顶点索引，凸度属于从该顶点出发的一段。")
    point: Point2D | None = None
    bulge: Annotated[float, Field(ge=-1e6, le=1e6)] | None = None


class PolylineVerticesEdit(CadGeometryEdit):
    operation: Literal["polyline_vertices"]
    changes: list[VertexEdit] = Field(min_length=1, max_length=200)

    def tool_call(self, actual):
        self.require(actual, {"AcDbPolyline"}, ("vertices", "bulges", "closed"))
        if actual.get("normal", [0, 0, 1]) != [0, 0, 1]:
            raise HTTPException(422, f"多段线 #{self.handle} 的顶点位于非标准二维平面。")
        vertices, bulges = list(actual["vertices"]), list(actual["bulges"])
        if len({change.index for change in self.changes}) != len(self.changes):
            raise HTTPException(422, f"多段线 #{self.handle} 的每个顶点只可提交一项变更。")
        for change in self.changes:
            i = change.index
            if (i >= len(vertices) or (change.bulge is not None and i >= len(bulges))
                    or (change.point is None and change.bulge is None)):
                raise HTTPException(422, f"多段线 #{self.handle} 的顶点索引或变更参数无效。")
            if change.point is not None:
                vertices[i] = list(change.point)
            if change.bulge is not None:
                bulges[i] = change.bulge
        if any(math.dist(a, b) <= 1e-7 for a, b in zip(vertices, vertices[1:] + (vertices[:1] if actual["closed"] else []))):
            raise HTTPException(422, f"多段线 #{self.handle} 修改后有重合的相邻顶点。")
        expected = {"vertices": vertices, "bulges": bulges, "closed": actual["closed"]}
        return "polyline_set_vertices", {"vertices": vertices, "bulges": bulges}, expected


class DimensionWitnessesEdit(CadGeometryEdit):
    operation: Literal["dimension_witnesses"]
    first: Point2D | None = None
    second: Point2D | None = None
    dimension_point: Point2D | None = None
    text_override: str | None = Field(default=None, max_length=300)

    def tool_call(self, actual):
        self.require(actual, {"AcDbRotatedDimension", "AcDbAlignedDimension"},
                     ("witnesses", "dimension_point", "rotation_angle", "measurement"))
        if (actual.get("plane_z") != 0 or actual.get("normal", [0, 0, 1]) != [0, 0, 1]
                or not any(value is not None for value in (self.first, self.second, self.dimension_point, self.text_override))):
            raise HTTPException(422, f"尺寸 #{self.handle} 需为标准 XY 平面上的原生线性尺寸，并提供修改内容。")
        first, second = [list(new) if new is not None else old
                         for new, old in zip((self.first, self.second), actual["witnesses"])]
        rotation = actual["rotation_angle"]
        dx, dy = (b - a for a, b in zip(first, second))
        measured = (math.hypot(dx, dy) if actual["type"] == "AcDbAlignedDimension" else
                    abs(dx * math.cos(rotation) + dy * math.sin(rotation)))
        if measured <= 1e-7:
            raise HTTPException(422, f"尺寸 #{self.handle} 修改后在标注方向上的测量值为零。")
        override = actual.get("text_override", "") if self.text_override is None else self.text_override
        if override and "<>" not in override and not math.isclose(measured, actual["measurement"], rel_tol=0, abs_tol=1e-7):
            raise HTTPException(422, f"尺寸 #{self.handle} 的手填文字会遮盖新测量值。请明确清除或使用 <> 引用实测尺寸。")
        location = list(self.dimension_point) if self.dimension_point is not None else actual["dimension_point"]
        location = linear_dimension_location(actual["type"], [first, second], rotation, location)
        expected = {"witnesses": [first, second], "dimension_point": location, "measurement": measured,
                    "text_override": override, "rotation_angle": rotation}
        return "dimension_set_witnesses", {"first": first, "second": second, "dimension_point": self.dimension_point,
                                            "text_override": self.text_override}, expected


class RadiusEdit(CadEdit):
    operation: Literal["radius"]
    radius: float = Field(gt=0, le=1e8)

    def tool_call(self, actual):
        if actual["type"] != "AcDbCircle":
            raise HTTPException(422, f"实体 {self.handle} 不是圆，请重新核对目标。")
        return "circle_set_radius", {"radius": self.radius}, {"radius": self.radius}


class MoveEdit(CadEdit):
    operation: Literal["move"]
    delta: tuple[Coordinate, Coordinate, Coordinate] = Field(description="图纸单位下的 [dx, dy, dz]。")

    def tool_call(self, actual):
        for key in ("center", "start", "insertion_point"):
            if key in actual:
                expected = [value + delta for value, delta in zip(actual[key], self.delta)]
                return "entity_transform", {"operation": "move", "base": [0, 0, 0], "second": list(self.delta)}, {key: expected}
        raise HTTPException(422, f"实体 {self.handle} 缺少可校验的定位点，请选择其他修改方式。")


class StyleEdit(CadEdit):
    operation: Literal["color_index", "layer"]
    value: Annotated[int, Field(ge=1, le=255)] | Label

    def tool_call(self, actual):
        if self.operation == "color_index" and not isinstance(self.value, int):
            raise HTTPException(422, "颜色需要有效的 ACI 索引（1–255）。")
        if self.operation == "layer" and not isinstance(self.value, str):
            raise HTTPException(422, "请提供目标图层名。")
        return "entity_style", {"property_name": self.operation, "value": self.value}, {self.operation: self.value}


class TextEdit(CadEdit):
    operation: Literal["text"]
    text: str = Field(max_length=4000)

    def tool_call(self, actual):
        if "text" not in actual:
            raise HTTPException(422, f"实体 {self.handle} 没有可修改的文字。")
        return "text_update", {"content": self.text}, {"text": self.text}


Edit = Annotated[RadiusEdit | MoveEdit | StyleEdit | TextEdit | LineEndpointsEdit | PolylineVerticesEdit | DimensionWitnessesEdit,
                 Field(discriminator="operation")]


def linear_dimension_location(entity_type, witnesses, rotation, point):
    first, second = witnesses
    distance = math.dist(first, second)
    if entity_type == "AcDbAlignedDimension" and distance > 0:
        dx, dy = ((b - a) / distance for a, b in zip(first, second))
    else:
        dx, dy = math.cos(rotation), math.sin(rotation)
    # AutoCAD may slide DXF point 10 along the dimension line after recalculation.
    nx, ny = -dy, dx
    offset = (point[0] - second[0]) * nx + (point[1] - second[1]) * ny
    return [second[0] + offset * nx, second[1] + offset * ny]


def cad_source_path(source, artifact_ids, cad_directory: Path, workspace_path):
    try:
        artifact_id = UUID(source)
    except ValueError:
        artifact_id = None
    if artifact_id in artifact_ids and artifact_id is not None:
        path = cad_directory / f"{artifact_id}.dwg"
        if path.is_file() and not path.is_symlink():
            return path
    if workspace_path and source.lower().endswith(".dwg"):
        parts = source.split("/")
        if len(parts) <= 9 and all(part and not part.startswith(".") and not part.endswith((" ", "."))
                                  and not any(char in '<>:"\\|?*' or ord(char) < 32 for char in part) for part in parts):
            try:
                root = Path(workspace_path).resolve(strict=True)
                path = root.joinpath(*parts).resolve(strict=True)
                if path.is_relative_to(root) and path.is_file() and path.suffix.lower() == ".dwg":
                    return path
            except (OSError, ValueError, RuntimeError):
                pass
    raise HTTPException(422, "请指定当前对话中的 DWG 成果或工作区中的 DWG 相对路径。")
