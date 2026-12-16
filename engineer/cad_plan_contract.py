"""Schema and reference validation for version 2 CAD plans."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from cad_geometry_checks import DECLARED_RELATIONS, LINEAR_AXES, parse_anchor
from cad_spatial_relations import SPATIAL_RULES, simple_polygon
from cad_point_links import PlanPointLink


@dataclass(frozen=True)
class OperationContract:
    inputs: frozenset[str]
    parameters: frozenset[str]
    same_view_refs: str | None = None
    primary_geometry_role: str | None = None


_DIMENSION_KINDS = ("dimension", "aligned_dimension", "rotated_dimension", "angular_dimension", "radial_dimension", "diametric_dimension")
_HOLE_DIMENSION_KINDS = ("hole_diameter_dimension", "hole_location_dimension")
_CIRCLE_FEATURE_KINDS = frozenset({"circle", "cylindrical_bore", "hole", "shaft"})
_POLYLINE_FEATURE_KINDS = frozenset({"polyline", "profile", "boundary", "plate", "support"})
_TEXT_KINDS = ("text", "view_label", "technical_note", "title_block")
_TEXT_KIND_BY_ROLE = {"view": "view_label", "title": "title_block", "note": "technical_note"}
_ANNOTATION_LAYER_BY_KIND = {
    "view_label": "VIEW_LABEL",
    "title_block": "TITLE_BLOCK",
    "technical_note": "TECHNICAL_NOTE",
}
_CENTERLINE_KINDS = ("centerline", "center_line")
_HIDDEN_LINE_KINDS = ("hidden_line", "hidden_lines")
DIMENSION_PLACEMENT = ("auto", "top", "bottom", "left", "right")
_SECTION_DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "up": (0, 1), "down": (0, -1)}
_SECTION_TOLERANCE = 1e-9
MAX_STAGE_ENTITIES = 60
MAX_PLAN_FEATURES = 200
MAX_DRAWING_FEATURES = MAX_PLAN_FEATURES * 2
MAX_PLAN_OPERATIONS = 300
HOSTED_OPENING_KINDS = frozenset({"door_opening", "window_opening"})
HOSTED_MEASUREMENT_EDGES = {"wall": ("start_cap", "end_cap"),
    **dict.fromkeys(HOSTED_OPENING_KINDS, ("start_jamb", "end_jamb"))}
OPERATION_CONTRACTS = {
    **{kind: OperationContract(frozenset({"view"}), frozenset({"kind", "points", "leader_length", "layer", "rotation", "text_position"}))
       for kind in _DIMENSION_KINDS},
    "hole_diameter_dimension": OperationContract(frozenset({"view", "feature_refs"}), frozenset({"leader_length", "layer", "text_position"}),
                                                 same_view_refs="feature_refs"),
    "hole_location_dimension": OperationContract(frozenset({"view", "feature_refs"}), frozenset({"axis", "datum", "position", "layer"}),
                                                 same_view_refs="feature_refs"),
    "anchored_dimension": OperationContract(frozenset({"view", "anchors", "diameter_source"}), frozenset({"axis", "position", "layer", "text_position"}),
                                             same_view_refs="anchors"),
    "component_insert": OperationContract(frozenset({"view", "anchors", "region"}), frozenset({"component_id", "position", "layer", "scale", "angle"}),
                                           same_view_refs="anchors"),
    "plate_edge_view": OperationContract(frozenset({"view", "outline", "feature_refs"}), frozenset({"thickness", "layer", "hidden_layer"}),
                                          primary_geometry_role="outline"),
    "plate_section_view": OperationContract(frozenset({"view", "source"}), frozenset({"pattern"})),
    **{kind: OperationContract(frozenset({"view", "angle_anchors"}), frozenset({"content", "insertion_point", "height", "layer", "style"}))
       for kind in _TEXT_KINDS},
    **{kind: OperationContract(frozenset({"view", "feature_refs"}), frozenset({"extension", "overhang", "segments", "layer", "linetype"}),
                               same_view_refs="feature_refs")
       for kind in _CENTERLINE_KINDS},
    **{kind: OperationContract(frozenset({"view", "feature_refs"}), frozenset({"lines", "segments", "layer", "linetype"}),
                               same_view_refs="feature_refs")
       for kind in _HIDDEN_LINE_KINDS},
    "section_mark": OperationContract(
        frozenset({"view", "section_view"}),
        frozenset({"lines", "start", "end", "cutting_line", "display_segments", "layer", "label", "label_start", "label_end", "end_labels", "text_height", "style", "direction", "viewing_direction"}),
    ),
    "hatch": OperationContract(frozenset({"view", "boundaries"}), frozenset({"pattern", "layer", "scale", "angle", "separate_outer_loops", "exclude_voids"}),
                               same_view_refs="boundaries"),
    "feature_group": OperationContract(frozenset({"view", "features"}), frozenset({"layer", "linetype"})),
    "cutting_line": OperationContract(frozenset({"view", "section_view", "feature_refs"}), frozenset({"cutting_line", "display_segments", "viewing_direction", "label", "end_labels", "layer", "text_height", "avoid_overlay_with_centerline"})),
}
# cutting_line is accepted only by the draft adapter and compiled as section_mark.
SUPPORTED_OPERATION_KINDS = frozenset(OPERATION_CONTRACTS) - {"cutting_line"}
VIEW_BOUND_OPERATION_KINDS = frozenset({
    "dimension", "aligned_dimension", "rotated_dimension", "angular_dimension", "radial_dimension", "diametric_dimension",
    "hole_diameter_dimension", "hole_location_dimension", "anchored_dimension", "plate_edge_view", "plate_section_view",
    "view_label", "centerline", "center_line", "hidden_line",
    "hidden_lines", "section_mark", "hatch", "component_insert",
})
PENDING_REQUIREMENT_KINDS = frozenset({"deferred", "projection_alignment"})


def operation_field_guide():
    """Expose canonical field ownership to the planning tool from the validator registry."""
    groups = {}
    for kind, contract in OPERATION_CONTRACTS.items():
        if kind in SUPPORTED_OPERATION_KINDS:
            groups.setdefault(contract, []).append(kind)
    return "\n".join(
        f"{'/'.join(kinds)} inputs({','.join(sorted(contract.inputs))}) "
        f"parameters({','.join(sorted(contract.parameters))})"
        for contract, kinds in groups.items()
    )


def require_executable_checks(requirements):
    pending = [
        f"{item.get('id') or item['kind']}（{item.get('expected', {}).get('deferred_check') or item['kind']}）"
        for item in requirements
        if item["kind"] in PENDING_REQUIREMENT_KINDS and item.get("severity", "error") == "error"
    ]
    if pending:
        raise ValueError("以下必验规则尚无自动检查：" + "、".join(pending)
                         + "。请改用可执行的验收规则，或在任务单中明确需要人工确认的事项。")

Coordinate = Annotated[float, Field(ge=-1e8, le=1e8)]
PlanPoint = Annotated[list[Coordinate], Field(min_length=2, max_length=2)]
ViewDirection = Literal["front", "top", "bottom", "left", "right", "rear", "isometric", "section", "auxiliary"]
SectionDirection = Literal["left", "right", "up", "down"]


class PlanSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=20)
    cutting_line: Annotated[list[PlanPoint], Field(min_length=2, max_length=2)]
    viewing_direction: SectionDirection
    layer: str = Field(default="SECTION", max_length=64)
    text_height: float = Field(default=3.5, gt=0, le=1e6)

    @model_validator(mode="after")
    def validate_cutting_line(self):
        if self.cutting_line[0] == self.cutting_line[1]:
            raise ValueError("剖切线的两个端点不能重合。")
        return self


class PlanCoordinateSystem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="world", min_length=1, max_length=40)
    view: str = Field(default="view", min_length=1, max_length=40)
    sheet: str = Field(default="paper", min_length=1, max_length=40)
    model_origin: PlanPoint = [0, 0]
    view_origin: PlanPoint = [0, 0]
    sheet_origin: PlanPoint = [0, 0]
    model_axes: list[PlanPoint] = Field(default_factory=list, max_length=2)
    view_axes: list[PlanPoint] = Field(default_factory=list, max_length=2)
    sheet_axes: list[PlanPoint] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def validate_axes(self):
        for name in ("model", "view", "sheet"):
            axes = getattr(self, f"{name}_axes")
            if axes and len(axes) != 2:
                raise ValueError(f"coordinate_system.{name}_axes 必须为空或按 x、y 顺序提供两个二维向量。")
            if axes:
                for axis in axes:
                    length = math.sqrt(sum(value * value for value in axis))
                    if not math.isclose(length, 1.0, abs_tol=1e-6):
                        raise ValueError(f"coordinate_system.{name}_axes 必须使用单位向量。")
                dot = sum(axes[0][index] * axes[1][index] for index in range(2))
                if not math.isclose(dot, 0.0, abs_tol=1e-6):
                    raise ValueError(f"coordinate_system.{name}_axes 必须互相垂直。")
        return self


class PlanFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    kind: str = Field(min_length=1, max_length=80, json_schema_extra={"enum": sorted(
        _CIRCLE_FEATURE_KINDS | _POLYLINE_FEATURE_KINDS | HOSTED_OPENING_KINDS |
        {"line", "edge", "rectangle", "rectangular_plate", "rounded_rectangle", "notched_plate",
         "hole_pattern", "slot_pattern", "obround_slot_pattern", "region", "wall", "block", "reference", "feature_group"}
    )})
    view: str | None = Field(default=None, max_length=100)
    geometry: dict[str, Any] = Field(default_factory=dict, max_length=40)
    properties: dict[str, Any] = Field(default_factory=dict, max_length=40)

    @model_validator(mode="after")
    def validate_geometry_values(self):
        _validate_nested_numbers(self.geometry, f"特征 {self.id} 的 geometry")
        _validate_nested_numbers(self.properties, f"特征 {self.id} 的 properties")
        kind = self.kind.casefold()
        if kind in {"line", "edge"}:
            points = self.geometry.get("points") or [self.geometry.get("start"), self.geometry.get("end")]
            if len(points) != 2 or not all(_finite_point(point) for point in points):
                raise ValueError(f"特征 {self.id} 的直线必须提供两个有限坐标点。")
        elif kind in _CIRCLE_FEATURE_KINDS:
            allowed = {"center", "radius", "radius_from", "points", "layer", "hatch_pattern", "line_style"}
            unknown = self.geometry.keys() - allowed
            if unknown:
                raise ValueError(f"二维圆形特征 {self.id} 不支持字段：{', '.join(sorted(unknown))}。")
            center = self.geometry.get("center") or (self.geometry.get("points") or [None])[0]
            radius = self.geometry.get("radius")
            if "radius_from" in self.geometry:
                source = self.geometry["radius_from"]
                if not isinstance(source, str) or not source or "radius" in self.geometry or not _finite_point(center):
                    raise ValueError(f"详图圆 {self.id} 需要独立圆心和唯一半径来源 radius_from，不可同时填写 radius。")
                return self
            if not _finite_point(center) or not isinstance(radius, (int, float)) or isinstance(radius, bool) or not math.isfinite(radius) or radius <= 0:
                raise ValueError(f"特征 {self.id} 的圆形几何必须提供有效 center 和正 radius。")
        elif kind in _POLYLINE_FEATURE_KINDS:
            points = self.geometry.get("points") or self.geometry.get("vertices")
            if not isinstance(points, list) or len(points) < 2 or not all(_finite_point(point) for point in points):
                raise ValueError(f"特征 {self.id} 的折线必须提供至少两个有限坐标点。")
            if any(len(point) != 2 for point in points):
                raise ValueError(f"特征 {self.id} 只接受二维顶点 [x, y]。")
            closed = self.geometry.get("closed", kind != "polyline")
            if closed and len(points) < 3:
                raise ValueError(f"闭合特征 {self.id} 至少需要三个顶点。")
            bulges = self.geometry.get("bulges")
            if bulges is not None:
                ends = points[1:] + (points[:1] if closed else [])
                if not isinstance(bulges, list) or len(bulges) != len(ends):
                    count = f"当前有 {len(bulges)} 项" if isinstance(bulges, list) else "当前值不是列表"
                    raise ValueError(f"特征 {self.id} 需要 {len(ends)} 项 bulges，每段一项；{count}。")
                if (not all(_finite_point([value, 0]) for value in bulges)
                        or any(bulge and start == end for start, end, bulge in zip(points, ends, bulges))):
                    raise ValueError(f"特征 {self.id} 的 bulges 必须为每段提供有限凸度，非零凸度须连接不同顶点。")
            if "circular_reliefs" in self.geometry:
                reliefs = self.geometry["circular_reliefs"]
                if not isinstance(reliefs, list) or len(reliefs) > 100:
                    raise ValueError(f"特征 {self.id} 的 circular_reliefs 必须是圆形避让列表。")
                for item in reliefs:
                    if (not isinstance(item, dict) or item.keys() - {"circle", "segment", "clearance", "side"}
                            or not isinstance(item.get("circle"), str)
                            or ("segment" in item and (type(item["segment"]) is not int or item["segment"] < 0))
                            or not _finite_point([item.get("clearance", 0), 0]) or item.get("clearance", 0) < 0
                            or item.get("side", "inside") not in ("inside", "left", "right")):
                        raise ValueError(f"特征 {self.id} 的圆形避让须给出 circle 和有效间隙与方向，选填的 segment 须为非负整数。")
        elif kind in HOSTED_OPENING_KINDS:
            # Keep one authoritative definition for geometry consumed by the compiler.
            fields = ["dimension", "leaf_count"] if kind == "door_opening" else ["dimension"]
            for field in fields:
                if field not in self.properties:
                    continue
                value = self.properties.pop(field)
                if field in self.geometry and (type(value) is not type(self.geometry[field])
                                               or value != self.geometry[field]):
                    raise ValueError(f"开口 {self.id} 的 geometry 和 properties 中 {field} 不一致。")
                self.geometry[field] = value
            if kind == "window_opening" and "sill_height" in self.geometry:
                height = self.geometry.pop("sill_height")
                if not _finite_point([height, 0]) or self.properties.get("sill_height", height) != height:
                    raise ValueError(f"窗 {self.id} 的窗台高度无效或冲突。")
                self.properties["sill_height"] = height
        elif kind == "region":
            points = self.geometry.get("points")
            if (self.geometry.keys() - {"points", "closed"} or self.geometry.get("closed", True) is not True
                    or not isinstance(points, list) or not 3 <= len(points) <= 200
                    or not all(_finite_point(point) for point in points) or len({tuple(point) for point in points}) != len(points)):
                raise ValueError(f"区域 {self.id} 需要 3 至 200 个不同的二维边界顶点，按轮廓顺序给出，不重复首点。")
            x, y = points[0]
            area = math.fsum((a[0] - x) * (b[1] - y) - (b[0] - x) * (a[1] - y)
                             for a, b in zip(points, points[1:] + points[:1]))
            if abs(area) <= 1e-9:
                raise ValueError(f"区域 {self.id} 的边界须围成有效面积。")
            if not simple_polygon(points):
                raise ValueError(f"区域 {self.id} 的边界不能自交。")
        elif kind == "block":
            position = self.geometry.get("position") or self.geometry.get("insertion_point") or (self.geometry.get("points") or [None])[0]
            component_id = self.geometry.get("component_id") or self.properties.get("component_id")
            if not _finite_point(position) or not isinstance(component_id, str) or not component_id:
                raise ValueError(f"特征 {self.id} 的图块必须提供有效插入点和 component_id。")
        elif kind == "reference":
            segments = self.geometry.get("hidden_segments")
            if not isinstance(segments, list) or not segments:
                raise ValueError(f"二维 reference 特征 {self.id} 必须提供 hidden_segments。")
            for segment in segments:
                if not isinstance(segment, list) or len(segment) != 2 or not all(_finite_point(point) for point in segment):
                    raise ValueError(f"reference 特征 {self.id} 的 hidden_segments 必须是二维线段数组。")
        elif kind == "feature_group":
            pass
        return self


class PlanView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    kind: str = Field(min_length=1, max_length=80)
    name: str | None = Field(default=None, max_length=80)
    parent_view: str | None = Field(default=None, max_length=100)
    origin: PlanPoint | None = None
    direction: PlanPoint | ViewDirection | None = None
    coordinate_space: Literal["view", "sheet"] = "view"
    scale: float = Field(default=1, gt=0, le=1e6)
    section: PlanSection | None = None
    _outline_view: str | None = PrivateAttr(default=None)
    _layout_origin: list[float] | None = PrivateAttr(default=None)

    @property
    def parent_view_id(self):
        return self.parent_view or self._outline_view

    @property
    def origin_point(self):
        return self.origin if self.origin is not None else self._layout_origin

    @property
    def edge_direction(self):
        kind = self.kind.casefold()
        if self.direction is None and kind == "orthographic":
            return "top"
        return self.direction if isinstance(self.direction, str) else kind

    @property
    def edge_span_axis(self):
        return int(self.edge_direction in {"left", "right"})

    @model_validator(mode="after")
    def validate_view_values(self):
        if isinstance(self.direction, list) and math.sqrt(sum(value * value for value in self.direction)) == 0:
            raise ValueError(f"视图 {self.id} 的 direction 不能为零向量。")
        if self.kind.casefold() in {"section", "partial_section"} and self.section is None:
            raise ValueError(f"剖视图 {self.id} 必须提供 section.label、cutting_line 和 viewing_direction。")
        if self.coordinate_space == "sheet" and (self.origin is not None or self.scale != 1):
            raise ValueError(f"图纸坐标视图 {self.id} 不应再指定 origin 或 scale。")
        return self


class PlanOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    kind: str = Field(min_length=1, max_length=80, json_schema_extra={"enum": sorted(SUPPORTED_OPERATION_KINDS)})
    inputs: dict[str, Any] = Field(default_factory=dict, max_length=40)
    outputs: list[str] = Field(default_factory=list, max_length=40)
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=60)
    depends_on: list[str] = Field(default_factory=list, max_length=40)
    _reference_view: str | None = PrivateAttr(default=None)

    @property
    def view_id(self):
        return self.inputs.get("view") or self._reference_view

    @model_validator(mode="after")
    def validate_operation_shape(self):
        _validate_nested_numbers(self.inputs, f"操作 {self.id} 的 inputs")
        _validate_nested_numbers(self.parameters, f"操作 {self.id} 的 parameters")
        kind = self.kind.casefold()
        contract = OPERATION_CONTRACTS.get(kind)
        if contract:
            unknown_inputs = self.inputs.keys() - contract.inputs
            unknown_parameters = self.parameters.keys() - contract.parameters
            if unknown_inputs:
                raise ValueError(f"操作 {self.id} 不支持 inputs 字段：{', '.join(sorted(unknown_inputs))}。")
            if unknown_parameters:
                raise ValueError(f"操作 {self.id} 不支持 parameters 字段：{', '.join(sorted(unknown_parameters))}。")
        if "text_position" in self.parameters and not _finite_point(self.parameters["text_position"]):
            raise ValueError(f"操作 {self.id} 的 text_position 必须是有效二维坐标。")
        if kind in _TEXT_KINDS and "angle_anchors" in self.inputs:
            anchors = self.inputs["angle_anchors"]
            content = self.parameters.get("content")
            if (not isinstance(anchors, list) or len(anchors) != 2
                    or not isinstance(content, str) or "{angle}" not in content):
                raise ValueError(f"文字操作 {self.id} 的角度说明需要两个 angle_anchors 和 {{angle}} 占位符。")
            for anchor in anchors:
                parse_anchor(anchor)
        if kind == "hatch":
            boundaries = _reference_list(self.inputs.get("boundaries", []))
            if not boundaries or not all(isinstance(value, str) and value for value in boundaries):
                raise ValueError(f"填充操作 {self.id} 必须提供非空 boundaries 引用。")
            if not isinstance(self.parameters.get("pattern", "ANSI31"), str) or not self.parameters.get("pattern", "ANSI31"):
                raise ValueError(f"填充操作 {self.id} 的 pattern 必须是非空字符串。")
        elif kind in _CENTERLINE_KINDS:
            segments = self.parameters.get("segments")
            if segments and "overhang" in self.parameters:
                raise ValueError("显式中心线已指定端点，请去掉 overhang。")
            if segments is not None and (
                not isinstance(segments, list) or any(
                    not isinstance(segment, (list, tuple)) or len(segment) != 2
                    or not all(_finite_point(point) for point in segment)
                    or tuple(segment[0]) == tuple(segment[1])
                    for segment in segments
                )
            ):
                raise ValueError(f"中心线操作 {self.id} 的 segments 必须由端点不同的二维线段组成。")
            refs = _reference_list(self.inputs.get("feature_refs", []))
            if not segments and (not refs or not all(isinstance(value, str) and value for value in refs)):
                raise ValueError(f"中心线操作 {self.id} 必须提供 segments 或非空 feature_refs 引用。")
        elif kind in _DIMENSION_KINDS:
            if "points" not in self.parameters:
                raise ValueError(f"尺寸操作 {self.id} 必须提供 points。")
        elif kind == "anchored_dimension":
            anchors = self.inputs.get("anchors")
            if not isinstance(anchors, list) or len(anchors) != 2:
                raise ValueError(f"尺寸操作 {self.id} 必须提供两个 inputs.anchors。")
            for anchor in anchors:
                parse_anchor(anchor)
            if "axis" in self.parameters and self.parameters["axis"] not in LINEAR_AXES:
                raise ValueError(f"尺寸操作 {self.id} 的 axis 须为 x、y 或 aligned。")
            position = self.parameters.get("position")
            if position is not None and position not in DIMENSION_PLACEMENT and not _finite_point(position):
                raise ValueError(f"尺寸操作 {self.id} 的 position 须为二维坐标或 auto、top、bottom、left、right。")
        elif kind == "component_insert":
            anchors = self.inputs.get("anchors")
            position = self.parameters.get("position")
            region = self.inputs.get("region")
            component_id = self.parameters.get("component_id")
            if not isinstance(component_id, str) or not re.fullmatch(r"[a-f0-9]{24}", component_id):
                raise ValueError(f"组件操作 {self.id} 须填写 search_components 返回的 component_id。")
            if (anchors is None) == (position is None):
                raise ValueError(f"组件操作 {self.id} 须二选一：inputs.anchors 引用几何，或 parameters.position 给出视图内二维坐标。")
            if anchors is not None:
                if not isinstance(anchors, list) or not 1 <= len(anchors) <= 40:
                    raise ValueError(f"组件操作 {self.id} 需要 1 至 40 个插入锚点。")
                for anchor in anchors:
                    parse_anchor(anchor)
                if len(set(anchors)) != len(anchors):
                    raise ValueError(f"组件操作 {self.id} 的插入锚点不能重复。")
            elif not _finite_point(position):
                raise ValueError(f"组件操作 {self.id} 的 parameters.position 须为视图内有效二维坐标。")
            if region is not None and (not isinstance(region, str) or not region):
                raise ValueError(f"组件操作 {self.id} 的 inputs.region 需要一个设计区域或闭合边界 ID。")
            scale, angle = (self.parameters.get("scale", 1), self.parameters.get("angle", 0))
            if not _finite_point([scale, angle]) or scale <= 0:
                raise ValueError(f"组件操作 {self.id} 需要正比例和有限旋转角。")
        elif kind in _HOLE_DIMENSION_KINDS:
            if len(_reference_list(self.inputs.get("feature_refs"))) != 1:
                raise ValueError(f"尺寸操作 {self.id} 必须引用一个圆孔。")
            if kind == "hole_location_dimension" and (
                self.parameters.get("axis") not in ("x", "y")
                or not all(_finite_point(self.parameters.get(key)) for key in ("datum", "position"))
            ):
                raise ValueError(f"尺寸操作 {self.id} 必须提供 axis（x 或 y）、二维 datum 和 position。")
        elif kind == "plate_edge_view":
            outline = self.inputs.get("outline")
            thickness = self.parameters.get("thickness")
            if not isinstance(outline, str) or not outline or not self.inputs.get("view"):
                raise ValueError(f"板件俯视操作 {self.id} 必须指定 outline 和目标 view。")
            if not _finite_point([thickness, 0]) or thickness <= 0:
                raise ValueError(f"板件俯视操作 {self.id} 的 thickness 必须为正数。")
        elif kind == "plate_section_view":
            source = self.inputs.get("source")
            if not isinstance(source, str) or not source or not self.inputs.get("view"):
                raise ValueError(f"板件剖视操作 {self.id} 必须指定 source 和目标 view。")
            pattern = self.parameters.get("pattern", "ANSI31")
            if not isinstance(pattern, str) or not pattern.strip():
                raise ValueError(f"板件剖视操作 {self.id} 的 pattern 必须是非空字符串。")
            if self.outputs:
                raise ValueError(f"板件剖视操作 {self.id} 的 outputs 由编译器按材料区域生成。")
        elif kind in {"text", "view_label", "technical_note", "title_block"}:
            required = {"content"} if kind == "view_label" and self.inputs.get("view") else {"content", "insertion_point", "height"}
            missing = required - self.parameters.keys()
            if missing:
                raise ValueError(f"文字操作 {self.id} 缺少：{', '.join(sorted(missing))}。")
        elif kind in {"hidden_line", "hidden_lines", "section_mark"}:
            if not self.parameters.get("lines") and not (self.parameters.get("start") and self.parameters.get("end")):
                refs = _reference_list(self.inputs.get("feature_refs", []))
                if not refs or not all(isinstance(value, str) and value for value in refs):
                    raise ValueError(f"操作 {self.id} 必须提供 lines、start/end 或 feature_refs。")
        return self


class PlanAnnotation(PlanOperation):
    """Annotations share the operation envelope so they can be compiled later."""


def collect_requirement_fields(value):
    data = dict(value)
    expected = dict(data.get("expected") or {})
    for key in ("center", "circles", "entity_type", "layer", "minimum", "value", "diameter", "tolerance",
                "content", "name", "axis", "count", "unit"):
        if key in data:
            if key in expected and expected[key] != data[key]:
                raise ValueError(f"验收规则 {data.get('id', '')} 的 {key} 与 expected.{key} 不一致。")
            expected[key] = data.pop(key)
    data["expected"] = expected
    return data


class PlanRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="", max_length=100)
    kind: str = Field(min_length=1, max_length=80, json_schema_extra={"enum": sorted(
        DECLARED_RELATIONS | SPATIAL_RULES.keys() | {"entity_exists", "text", "dimension", "layer_exists", "view_exists", "deferred"}
    )})
    target: str | None = Field(default=None, max_length=100)
    view: str | None = Field(default=None, max_length=100)
    expected: dict[str, Any] = Field(default_factory=dict, max_length=40)
    severity: Literal["error", "warning"] = "error"
    request_quote: str | None = Field(default=None, max_length=500, exclude_if=lambda value: value is None)

    @model_validator(mode="before")
    @classmethod
    def collect_expected_fields(cls, value):
        if not isinstance(value, dict):
            return value
        return collect_requirement_fields(value)


class HolePatternCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100)
    outline: str = Field(min_length=1, max_length=100)
    holes: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=MAX_PLAN_FEATURES)
    count: int | None = Field(default=None, ge=1, le=MAX_PLAN_FEATURES)
    pitch_x: float | None = Field(default=None, gt=0, le=1e8)
    pitch_y: float | None = Field(default=None, gt=0, le=1e8)


class CadPlanV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_version: Literal[2] = 2
    unit: Literal["mm", "cm", "m", "in", "ft"] = "mm"
    features: list[PlanFeature] = Field(default_factory=list, max_length=MAX_DRAWING_FEATURES,
        description="每视图最多 200 个特征，整图最多 400 个，阵列按展开后计。")
    views: list[PlanView] = Field(default_factory=list, max_length=50)
    operations: list[PlanOperation] = Field(default_factory=list, max_length=MAX_PLAN_OPERATIONS)
    annotations: list[PlanAnnotation] = Field(default_factory=list, max_length=200)
    coordinate_system: PlanCoordinateSystem = Field(default_factory=PlanCoordinateSystem)
    presentation: dict[str, Any] = Field(default_factory=dict, max_length=80)
    requirements: list[PlanRequirement] = Field(default_factory=list, max_length=300)
    hole_patterns: list[HolePatternCheck] = Field(default_factory=list, max_length=50,
        description="同一视图内的安装孔验收。outline 引用闭合轮廓，holes 引用圆或 hole_pattern。可校验数量和 X/Y 孔距。")
    point_links: list[PlanPointLink] = Field(default_factory=list, max_length=150)
    stages: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=30)
    output_title: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_references(self):
        if not isinstance(self, CadExecutionPlan) and len(self.features) > MAX_PLAN_FEATURES:
            counts = {}
            for feature in self.features:
                view = feature.view if self.views else None
                counts[view] = counts.get(view, 0) + 1
                if counts[view] > MAX_PLAN_FEATURES:
                    raise ValueError(f"视图 {view or '默认'} 超过 {MAX_PLAN_FEATURES} 个特征，请合并连续轮廓。")
        feature_ids = {feature.id for feature in self.features}
        view_ids = {view.id for view in self.views}
        operation_ids = {operation.id for operation in [*self.operations, *self.annotations]}
        if len(feature_ids) != len(self.features):
            raise ValueError("v2 计划中的 feature id 不能重复。")
        if len(view_ids) != len(self.views):
            raise ValueError("v2 计划中的 view id 不能重复。")
        feature_by_id = {feature.id: feature for feature in self.features}
        view_by_id = {view.id: view for view in self.views}
        if len(operation_ids) != len(self.operations) + len(self.annotations):
            raise ValueError("v2 计划中的 operation id 不能重复。")
        entity_ids = [*feature_ids, *view_ids, *operation_ids]
        if len(set(entity_ids)) != len(entity_ids):
            raise ValueError("v2 计划中的 feature、view 和 operation id 必须全局唯一。")
        if view_ids:
            for feature in self.features:
                if not feature.view:
                    raise ValueError(f"多视图计划中的特征 {feature.id} 必须指定 view。")
                if feature.view not in view_ids:
                    raise ValueError(f"特征 {feature.id} 引用了不存在的视图 {feature.view}。")
        for feature in self.features:
            if feature.kind.casefold() not in _CIRCLE_FEATURE_KINDS or "radius_from" not in feature.geometry:
                continue
            parent = feature_by_id.get(feature.geometry["radius_from"])
            view = view_by_id.get(feature.view)
            if (not view or view.kind.casefold() != "detail" or view.coordinate_space != "view"
                    or not parent or parent.kind.casefold() not in _CIRCLE_FEATURE_KINDS
                    or parent.view != view.parent_view or parent.view == feature.view
                    or "radius" not in parent.geometry or view_by_id[parent.view].coordinate_space != "view"):
                raise ValueError(f"详图圆 {feature.id} 的 radius_from 必须引用父视图内直接定义半径的圆。")
        operations = [*self.operations, *self.annotations]
        output_pairs = _operation_outputs(operations)
        output_ids = [output for output, _ in output_pairs]
        output_owner = dict(output_pairs)
        if len(set(output_ids)) != len(output_ids):
            raise ValueError("v2 计划中的 operation output id 不能重复。")
        if set(output_ids) & (feature_ids | view_ids | operation_ids):
            raise ValueError("v2 计划中的 feature、view、operation 和 output id 必须全局唯一。")
        requirement_ids = [item.id for item in self.requirements if item.id]
        if len(set(requirement_ids)) != len(requirement_ids):
            raise ValueError("v2 计划中的 requirement id 不能重复。")
        known = feature_ids | view_ids | operation_ids | set(output_ids)
        for group, members in pattern_members(self.features).items():
            if group not in known:
                continue
            parent = feature_by_id.get(group)
            if not parent or parent.kind.casefold() != "feature_group":
                raise ValueError(f"阵列 {group} 与已有实体或操作重名。")
            for key in members:
                member = feature_by_id[key]
                if member.kind.casefold() == "feature_group" or member.view != parent.view:
                    raise ValueError(f"阵列 {group} 的成员 {key} 必须是同一视图中的独立特征。")
        operation_by_id = {operation.id: operation for operation in operations}
        for operation in operations:
            if operation.kind.casefold() not in SUPPORTED_OPERATION_KINDS:
                raise ValueError(f"暂未注册的 v2 操作类型：{operation.kind}。")
            for output in operation.outputs:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", output):
                    raise ValueError(f"操作 {operation.id} 的 output id 无效：{output}。")
            missing = [item for item in operation.depends_on if item not in known]
            if missing:
                raise ValueError(f"操作 {operation.id} 引用了不存在的依赖：{', '.join(missing)}。")
            if len(set(operation.depends_on)) != len(operation.depends_on):
                raise ValueError(f"操作 {operation.id} 的 depends_on 不能重复。")
            for key in ("view", "parent_view"):
                value = operation.inputs.get(key)
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"操作 {operation.id} 的 {key} 必须是单个视图 ID。")
                if value and value not in view_ids:
                    raise ValueError(f"操作 {operation.id} 引用了不存在的视图 {value}。")

        view_by_id = _resolve_projection_parents(view_by_id, feature_by_id, operations)
        for view in view_by_id.values():
            if view.parent_view_id and view.parent_view_id not in view_ids:
                raise ValueError(f"视图 {view.id} 引用了不存在的父视图 {view.parent_view_id}。")
            if view.kind.casefold() in {"section", "partial_section"} and not view.parent_view:
                raise ValueError(f"剖视图 {view.id} 必须指定 parent_view。")
        _validate_view_graph(view_by_id)
        _validate_operation_graph(operation_by_id, output_owner)
        measurement_features = {**feature_by_id,
            **{f"{feature.id}.{edge}": feature for feature in self.features
               for edge in HOSTED_MEASUREMENT_EDGES.get(feature.kind.casefold(), ())}}
        known.update(measurement_features)
        resolved_operations = _resolve_operation_views(operations, measurement_features, output_owner)
        self.views = list(view_by_id.values())
        self.operations = [resolved_operations[op.id] for op in self.operations]
        self.annotations = [resolved_operations[op.id] for op in self.annotations]

        derived_sections = set()
        for operation in resolved_operations.values():
            if view_ids and operation.kind.casefold() in VIEW_BOUND_OPERATION_KINDS and not operation.view_id:
                raise ValueError(f"操作 {operation.id} 在多视图计划中必须指定 inputs.view。")
            feature_view = operation.view_id
            if operation.kind.casefold() == "anchored_dimension" and "diameter_source" in operation.inputs:
                source = operation.inputs["diameter_source"]
                circle = feature_by_id.get(source) if isinstance(source, str) else None
                section = view_by_id.get(feature_view)
                if (not section or not section.section or section.kind.casefold() not in {"section", "partial_section"}
                        or not circle or circle.view != section.parent_view_id
                        or circle.kind.casefold() not in _CIRCLE_FEATURE_KINDS):
                    raise ValueError(f"操作 {operation.id} 的 diameter_source 必须是剖视图母视图中的圆。")
                if any(parse_anchor(ref)[1] in {"center", "bounds_center", "insertion_point"}
                       for ref in operation.inputs["anchors"]):
                    raise ValueError(f"剖面直径 {operation.id} 必须引用轮廓端点或极值。")
                if operation.parameters.get("axis") not in ("x", "y"):
                    raise ValueError(f"剖面直径 {operation.id} 必须指定与剖切线平行的 axis。")
            if operation.kind.casefold() == "plate_edge_view":
                outline = feature_by_id.get(operation.inputs["outline"])
                edge = view_by_id[operation.inputs["view"]]
                front = view_by_id.get(edge.parent_view_id)
                if front is None or outline is None or outline.view != front.id:
                    raise ValueError(f"板件边视操作 {operation.id} 的 outline 必须属于目标视图的父视图。")
                if not (front.kind.casefold() == "front" or front.direction == "front"
                        or (front.kind.casefold() == "orthographic" and front.direction is None)):
                    raise ValueError(f"板件边视操作 {operation.id} 的轮廓视图 {front.id} 应设为 front。")
                if edge.edge_direction not in {"top", "bottom", "left", "right"}:
                    raise ValueError(f"板件边视操作 {operation.id} 的目标方向须为 top、bottom、left 或 right。")
                axis = edge.edge_span_axis
                if front.scale != edge.scale or (front.origin is not None and edge.origin is not None
                                                 and front.origin[axis] != edge.origin[axis]):
                    raise ValueError(f"板件边视操作 {operation.id} 的两个视图必须使用相同的 {'XY'[axis]} 原点和比例。")
                feature_view = front.id
            elif operation.kind.casefold() == "plate_section_view":
                view = view_by_id[operation.inputs["view"]]
                source = operation_by_id.get(operation.inputs["source"])
                if source is None or source.kind.casefold() != "plate_edge_view":
                    raise ValueError(f"板件剖视操作 {operation.id} 的 source 必须引用 plate_edge_view 操作。")
                top = view_by_id.get(source.inputs["view"])
                if (view.kind.casefold() not in {"section", "partial_section"}
                        or top is None or view.parent_view_id != top.parent_view_id):
                    raise ValueError(f"板件剖视操作 {operation.id} 的目标剖视与来源俯视必须共用父正视图。")
                if view.id in derived_sections:
                    raise ValueError(f"视图 {view.id} 只能有一个板件剖视派生操作。")
                derived_sections.add(view.id)
            for key in ("feature_refs", "boundaries", "features"):
                values = operation.inputs.get(key, [])
                values = _reference_list(values)
                if not all(isinstance(item, str) and item for item in values):
                    raise ValueError(f"操作 {operation.id} 的 {key} 必须是非空字符串引用列表。")
                allowed = feature_ids if key in {"feature_refs", "features"} else feature_ids | set(output_ids)
                wrong_type = [item for item in values if item in known and item not in allowed]
                if wrong_type:
                    raise ValueError(f"操作 {operation.id} 的 {key} 引用了不兼容的对象：{', '.join(wrong_type)}。")
                missing = [item for item in values if item not in known]
                if missing:
                    raise ValueError(f"操作 {operation.id} 引用了不存在的对象：{', '.join(missing)}。")
                if view_ids and feature_view:
                    mismatched = [item for item in values
                                  if item in feature_by_id and feature_by_id[item].view != feature_view]
                    if mismatched:
                        raise ValueError(f"操作 {operation.id} 引用的对象不属于视图 {feature_view}：{', '.join(mismatched)}。")
        for requirement in self.requirements:
            expected = requirement.expected
            if requirement.kind in {"entity_exists", "text", "dimension"}:
                minimum = expected.get("minimum", 1)
                if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 0:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 minimum 必须是非负整数。")
            if requirement.kind == "text":
                if not isinstance(expected.get("content"), str):
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须提供 expected.content。")
            elif requirement.kind == "dimension":
                value = expected.get("value", expected.get("diameter"))
                tolerance = expected.get("tolerance", 1e-7)
                if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须提供有限尺寸值。")
                if not isinstance(tolerance, (int, float)) or isinstance(tolerance, bool) or not math.isfinite(tolerance) or tolerance < 0:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 tolerance 无效。")
            elif requirement.kind == "feature_geometry":
                if not requirement.target:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须指定目标特征。")
                if not {"center", "diameter"}.intersection(expected):
                    raise ValueError(f"验收规则 {requirement.id} 必须提供圆心 center 或直径 diameter。")
                if "center" in expected and not _finite_point(expected["center"]):
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 center 无效。")
                if "diameter" in expected and (type(expected["diameter"]) not in (int, float)
                                               or not math.isfinite(expected["diameter"]) or expected["diameter"] <= 0):
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 diameter 无效。")
            elif requirement.kind == "layer_exists":
                if not isinstance(expected.get("name"), str) or not expected["name"]:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须提供图层 name。")
            elif requirement.kind == "view_exists":
                if not requirement.view and not requirement.target:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须提供 view 或 target。")
            elif requirement.kind == "projection_alignment":
                if not requirement.view and not requirement.target:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 必须提供 view 或 target。")
            elif requirement.kind in {"entity_exists", "deferred"} or requirement.kind in SPATIAL_RULES:
                pass
            elif requirement.kind in DECLARED_RELATIONS:
                if not requirement.target:
                    raise ValueError(f"验收规则 {requirement.id} 必须指定 target。")
            else:
                raise ValueError(f"暂未注册的 v2 验收规则：{requirement.kind}。")
            if requirement.target and requirement.target not in known:
                raise ValueError(f"验收规则 {requirement.id or requirement.kind} 引用了不存在的对象 {requirement.target}。")
            if requirement.view and requirement.view not in view_ids:
                raise ValueError(f"验收规则 {requirement.id or requirement.kind} 引用了不存在的视图 {requirement.view}。")
        return self


class CadExecutionPlan(CadPlanV2):
    """Internal plan after semantic features are expanded into drawable geometry."""

    # A hosted opening can add two wall edges, two jambs, two symbol edges
    # and one width annotation. Keep validation, with a budget for the expansion.
    features: list[PlanFeature] = Field(default_factory=list, max_length=MAX_PLAN_FEATURES * 6)
    operations: list[PlanOperation] = Field(default_factory=list, max_length=MAX_PLAN_OPERATIONS + MAX_PLAN_FEATURES)


def primary_geometry_output(operation):
    if operation.outputs:
        return operation.outputs[0]
    contract = OPERATION_CONTRACTS.get(operation.kind.casefold())
    if contract and contract.primary_geometry_role:
        return f"{operation.id}.{contract.primary_geometry_role}"
    return None


def _operation_outputs(operations):
    return [(output, operation.id) for operation in operations
            for output in operation.outputs or [primary_geometry_output(operation)] if output is not None]


def _same_view_references(operation):
    if operation.kind.casefold() == "component_insert":
        anchors = [parse_anchor(ref)[0] for ref in operation.inputs.get("anchors") or []]
        region = operation.inputs.get("region")
        return [*anchors, region] if region else anchors
    contract = OPERATION_CONTRACTS.get(operation.kind.casefold())
    if not contract or not contract.same_view_refs:
        return []
    refs = _reference_list(operation.inputs.get(contract.same_view_refs))
    if contract.same_view_refs == "anchors":
        return [parse_anchor(ref)[0] for ref in refs]
    return [ref for ref in refs if isinstance(ref, str)]


def _operation_dependencies(operation, output_owner):
    yield from operation.depends_on
    yield from (ref for ref in _same_view_references(operation) if ref in output_owner)
    if operation.kind.casefold() == "plate_section_view":
        yield operation.inputs["source"]


def _resolve_projection_parents(views, features, operations):
    parents = {}
    for operation in operations:
        if operation.kind.casefold() != "plate_edge_view":
            continue
        target = views.get(operation.inputs["view"])
        outline = features.get(operation.inputs["outline"])
        if target and target.parent_view is None and outline and outline.view in views and outline.view != target.id:
            if parents.setdefault(target.id, outline.view) != outline.view:
                raise ValueError(f"板件俯视 {target.id} 引用了不同的来源视图。")
    for view_id, view in views.items():
        inferred = parents.get(view_id)
        if view._outline_view != inferred:
            views[view_id] = view.model_copy()
            views[view_id]._outline_view = inferred
    return views


def _resolve_operation_views(operations, features, output_owner):
    resolved = {operation.id: operation for operation in operations}
    for operation in _ordered_operations(operations, output_owner):
        refs = _same_view_references(operation)
        owners = {ref: features[ref].view if ref in features else resolved[output_owner[ref]].view_id
                  for ref in refs if ref in features or ref in output_owner}
        views = {view for view in owners.values() if view is not None}
        explicit = operation.inputs.get("view")
        if len(views) > 1 or (explicit and views - {explicit}):
            details = "、".join(f"{ref}（{view}）" for ref, view in owners.items() if view is not None)
            raise ValueError(f"操作 {operation.id} 的引用必须属于同一视图，与操作视图 {explicit or '未指定'} 核对：{details}。")
        inferred = None
        if explicit is None and len(views) == 1 and all(owners.get(ref) for ref in refs):
            inferred = next(iter(views))
        if operation._reference_view != inferred:
            resolved[operation.id] = operation.model_copy()
            resolved[operation.id]._reference_view = inferred
    return resolved


def _validate_operation_graph(operation_by_id, output_owner):
    visiting = set()
    visited = set()

    def visit(operation_id):
        if operation_id in visiting:
            raise ValueError(f"操作依赖中存在循环：{operation_id}。")
        if operation_id in visited:
            return
        visiting.add(operation_id)
        for dependency in _operation_dependencies(operation_by_id[operation_id], output_owner):
            owner = dependency if dependency in operation_by_id else output_owner.get(dependency)
            if owner:
                visit(owner)
        visiting.remove(operation_id)
        visited.add(operation_id)

    for operation_id in operation_by_id:
        visit(operation_id)


def _validate_view_graph(view_by_id):
    visiting = set()
    visited = set()

    def visit(view_id):
        if view_id in visiting:
            raise ValueError(f"视图父子关系中存在循环：{view_id}。")
        if view_id in visited:
            return
        visiting.add(view_id)
        parent = view_by_id[view_id].parent_view_id
        if parent:
            visit(parent)
        visiting.remove(view_id)
        visited.add(view_id)

    for view_id in view_by_id:
        visit(view_id)


def _ordered_operations(operations, output_owner=None):
    operation_by_id = {operation.id: operation for operation in operations}
    if output_owner is None:
        output_owner = dict(_operation_outputs(operations))
    ordered = []
    visited = set()

    def visit(operation):
        if operation.id in visited:
            return
        for dependency in _operation_dependencies(operation, output_owner):
            owner_id = dependency if dependency in operation_by_id else output_owner.get(dependency)
            if owner_id:
                visit(operation_by_id[owner_id])
        visited.add(operation.id)
        ordered.append(operation)

    for operation in operations:
        visit(operation)
    return ordered


def _finite_point(point):
    return isinstance(point, (list, tuple)) and len(point) == 2 and all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and abs(value) <= 1e8 for value in point
    )


def _require_line(line, operation_id):
    if not isinstance(line, dict) or not _finite_point(line.get("start")) or not _finite_point(line.get("end")):
        raise ValueError(f"操作 {operation_id} 的线段坐标无效。")


def pattern_members(features):
    """Index declared membership, never infer it from an output name or a shared dimension."""
    groups = {}
    for feature in features:
        if isinstance(feature, dict):
            key, properties = feature["id"], feature.get("properties", {})
        else:
            key, properties = feature.id, feature.properties
        group = properties.get("pattern")
        if isinstance(group, str) and group:
            groups.setdefault(group, []).append(key)
    return groups


def _reference_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        return [value]
    return value


def _validate_nested_numbers(value, label):
    if isinstance(value, dict):
        for item in value.values():
            _validate_nested_numbers(item, label)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _validate_nested_numbers(item, label)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value) or abs(value) > 1e8:
            raise ValueError(f"{label} 包含超范围或非有限数值。")


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]
