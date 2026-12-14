"""Schema and reference validation for version 2 CAD plans."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SUPPORTED_OPERATION_KINDS = frozenset({
    "dimension", "aligned_dimension", "rotated_dimension", "angular_dimension", "radial_dimension", "diametric_dimension",
    "hole_diameter_dimension", "hole_location_dimension", "plate_edge_view", "plate_section_view",
    "text", "view_label", "technical_note", "title_block", "centerline", "center_line",
    "hidden_line", "hidden_lines", "section_mark", "hatch", "feature_group",
})
@dataclass(frozen=True)
class OperationContract:
    inputs: frozenset[str]
    parameters: frozenset[str]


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
_SECTION_DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "up": (0, 1), "down": (0, -1)}
_SECTION_TOLERANCE = 1e-9
MAX_STAGE_ENTITIES = 60
MAX_PLAN_FEATURES = 200
OPERATION_CONTRACTS = {
    **{kind: OperationContract(frozenset({"view"}), frozenset({"kind", "points", "leader_length", "layer", "rotation"}))
       for kind in _DIMENSION_KINDS},
    "hole_diameter_dimension": OperationContract(frozenset({"view", "feature_refs"}), frozenset({"leader_length", "layer"})),
    "hole_location_dimension": OperationContract(frozenset({"view", "feature_refs"}), frozenset({"axis", "datum", "position", "layer"})),
    "plate_edge_view": OperationContract(frozenset({"view", "outline", "feature_refs"}), frozenset({"thickness", "layer", "hidden_layer"})),
    "plate_section_view": OperationContract(frozenset({"view", "source"}), frozenset({"pattern"})),
    **{kind: OperationContract(frozenset({"view"}), frozenset({"content", "insertion_point", "height", "layer", "style"}))
       for kind in _TEXT_KINDS},
    **{kind: OperationContract(frozenset({"view", "feature_refs"}), frozenset({"extension", "segments", "layer", "linetype"}))
       for kind in _CENTERLINE_KINDS},
    **{kind: OperationContract(frozenset({"view", "feature_refs"}), frozenset({"lines", "segments", "layer", "linetype"}))
       for kind in _HIDDEN_LINE_KINDS},
    "section_mark": OperationContract(
        frozenset({"view", "section_view"}),
        frozenset({"lines", "start", "end", "cutting_line", "display_segments", "layer", "label", "label_start", "label_end", "end_labels", "text_height", "style", "direction", "viewing_direction"}),
    ),
    "hatch": OperationContract(frozenset({"view", "boundaries"}), frozenset({"pattern", "layer", "scale", "angle", "separate_outer_loops", "exclude_voids"})),
    "feature_group": OperationContract(frozenset({"view", "features"}), frozenset({"layer", "linetype"})),
    "cutting_line": OperationContract(frozenset({"view", "section_view", "feature_refs"}), frozenset({"cutting_line", "display_segments", "viewing_direction", "label", "end_labels", "layer", "text_height", "avoid_overlay_with_centerline"})),
}
VIEW_BOUND_OPERATION_KINDS = frozenset({
    "dimension", "aligned_dimension", "rotated_dimension", "angular_dimension", "radial_dimension", "diametric_dimension",
    "hole_diameter_dimension", "hole_location_dimension", "plate_edge_view", "plate_section_view",
    "text", "view_label", "technical_note", "centerline", "center_line", "hidden_line",
    "hidden_lines", "section_mark", "hatch",
})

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
    kind: str = Field(min_length=1, max_length=80)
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
            allowed = {"center", "radius", "points", "layer", "hatch_pattern", "line_style"}
            unknown = self.geometry.keys() - allowed
            if unknown:
                raise ValueError(f"二维圆形特征 {self.id} 不支持字段：{', '.join(sorted(unknown))}。")
            center = self.geometry.get("center") or (self.geometry.get("points") or [None])[0]
            radius = self.geometry.get("radius")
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
    kind: str = Field(min_length=1, max_length=80)
    inputs: dict[str, Any] = Field(default_factory=dict, max_length=40)
    outputs: list[str] = Field(default_factory=list, max_length=40)
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=60)
    depends_on: list[str] = Field(default_factory=list, max_length=40)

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
        if kind == "hatch":
            boundaries = _reference_list(self.inputs.get("boundaries", []))
            if not boundaries or not all(isinstance(value, str) and value for value in boundaries):
                raise ValueError(f"填充操作 {self.id} 必须提供非空 boundaries 引用。")
            if not isinstance(self.parameters.get("pattern", "ANSI31"), str) or not self.parameters.get("pattern", "ANSI31"):
                raise ValueError(f"填充操作 {self.id} 的 pattern 必须是非空字符串。")
        elif kind in _CENTERLINE_KINDS:
            segments = self.parameters.get("segments")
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
            missing = {"content", "insertion_point", "height"} - self.parameters.keys()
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


class PlanRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="", max_length=100)
    kind: str = Field(min_length=1, max_length=80)
    target: str | None = Field(default=None, max_length=100)
    view: str | None = Field(default=None, max_length=100)
    expected: dict[str, Any] = Field(default_factory=dict, max_length=40)
    severity: Literal["error", "warning"] = "error"

    @model_validator(mode="before")
    @classmethod
    def collect_expected_fields(cls, value):
        if not isinstance(value, dict):
            return value
        data = dict(value)
        expected = dict(data.get("expected") or {})
        for key in ("entity_type", "layer", "minimum", "value", "diameter", "tolerance", "content", "name"):
            if key in data:
                expected.setdefault(key, data.pop(key))
        data["expected"] = expected
        return data


class CadPlanV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_version: Literal[2] = 2
    unit: Literal["mm", "cm", "m", "in", "ft"] = "mm"
    features: list[PlanFeature] = Field(default_factory=list, max_length=MAX_PLAN_FEATURES)
    views: list[PlanView] = Field(default_factory=list, max_length=50)
    operations: list[PlanOperation] = Field(default_factory=list, max_length=300)
    annotations: list[PlanAnnotation] = Field(default_factory=list, max_length=200)
    coordinate_system: PlanCoordinateSystem = Field(default_factory=PlanCoordinateSystem)
    presentation: dict[str, Any] = Field(default_factory=dict, max_length=80)
    requirements: list[PlanRequirement] = Field(default_factory=list, max_length=300)
    stages: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=30)
    output_title: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_references(self):
        feature_ids = {feature.id for feature in self.features}
        view_ids = {view.id for view in self.views}
        operation_ids = {operation.id for operation in [*self.operations, *self.annotations]}
        if len(feature_ids) != len(self.features):
            raise ValueError("v2 计划中的 feature id 不能重复。")
        if len(view_ids) != len(self.views):
            raise ValueError("v2 计划中的 view id 不能重复。")
        feature_by_id = {feature.id: feature for feature in self.features}
        view_by_id = {view.id: view for view in self.views}
        if len(view_ids) > 1:
            missing_origins = [view.id for view in self.views
                               if view.coordinate_space == "view" and view.origin is None]
            if missing_origins:
                raise ValueError(f"多视图计划中的每个 view 都必须提供图纸 origin：{', '.join(missing_origins)}。")
        if len(operation_ids) != len(self.operations) + len(self.annotations):
            raise ValueError("v2 计划中的 operation id 不能重复。")
        entity_ids = [*feature_ids, *view_ids, *operation_ids]
        if len(set(entity_ids)) != len(entity_ids):
            raise ValueError("v2 计划中的 feature、view 和 operation id 必须全局唯一。")
        for view in self.views:
            if view.parent_view and view.parent_view not in view_ids:
                raise ValueError(f"视图 {view.id} 引用了不存在的父视图 {view.parent_view}。")
            if view.kind.casefold() in {"section", "partial_section"} and not view.parent_view:
                raise ValueError(f"剖视图 {view.id} 必须指定 parent_view。")
        _validate_view_graph({view.id: view for view in self.views})
        if view_ids:
            for feature in self.features:
                if not feature.view:
                    raise ValueError(f"多视图计划中的特征 {feature.id} 必须指定 view。")
                if feature.view not in view_ids:
                    raise ValueError(f"特征 {feature.id} 引用了不存在的视图 {feature.view}。")
        output_ids = [output for operation in [*self.operations, *self.annotations]
                      for output in operation.outputs]
        if len(set(output_ids)) != len(output_ids):
            raise ValueError("v2 计划中的 operation output id 不能重复。")
        if set(output_ids) & (feature_ids | view_ids | operation_ids):
            raise ValueError("v2 计划中的 feature、view、operation 和 output id 必须全局唯一。")
        requirement_ids = [item.id for item in self.requirements if item.id]
        if len(set(requirement_ids)) != len(requirement_ids):
            raise ValueError("v2 计划中的 requirement id 不能重复。")
        known = feature_ids | view_ids | operation_ids | set(output_ids)
        operation_by_id = {operation.id: operation for operation in [*self.operations, *self.annotations]}
        derived_sections = set()
        for operation in [*self.operations, *self.annotations]:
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
            if view_ids and operation.kind.casefold() in VIEW_BOUND_OPERATION_KINDS and not operation.inputs.get("view"):
                raise ValueError(f"操作 {operation.id} 在多视图计划中必须指定 inputs.view。")
            feature_view = operation.inputs.get("view")
            if operation.kind.casefold() == "plate_edge_view":
                outline = feature_by_id.get(operation.inputs["outline"])
                top = view_by_id[operation.inputs["view"]]
                front = view_by_id.get(top.parent_view)
                if front is None or outline is None or outline.view != front.id:
                    raise ValueError(f"板件俯视操作 {operation.id} 的 outline 必须属于目标视图的父视图。")
                if not (front.kind.casefold() == "front" or front.direction == "front") or not (
                    top.kind.casefold() == "top" or top.direction == "top"
                ):
                    raise ValueError(f"板件俯视操作 {operation.id} 必须从正视图生成俯视图。")
                if front.scale != top.scale or (front.origin or [0, 0])[0] != (top.origin or [0, 0])[0]:
                    raise ValueError(f"板件俯视操作 {operation.id} 的两个视图必须使用相同的 X 原点和比例。")
                feature_view = front.id
            elif operation.kind.casefold() == "plate_section_view":
                view = view_by_id[operation.inputs["view"]]
                source = operation_by_id.get(operation.inputs["source"])
                if source is None or source.kind.casefold() != "plate_edge_view":
                    raise ValueError(f"板件剖视操作 {operation.id} 的 source 必须引用 plate_edge_view 操作。")
                top = view_by_id.get(source.inputs["view"])
                if (view.kind.casefold() not in {"section", "partial_section"}
                        or top is None or view.parent_view != top.parent_view):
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
                                  if item in feature_ids and feature_by_id[item].view != feature_view]
                    if mismatched:
                        raise ValueError(f"操作 {operation.id} 引用的对象不属于视图 {feature_view}：{', '.join(mismatched)}。")
        output_owner = {output: operation.id for operation in [*self.operations, *self.annotations]
                        for output in operation.outputs}
        _validate_operation_graph(operation_by_id, output_owner)
        for requirement in self.requirements:
            expected = requirement.expected
            if requirement.kind == "entity_exists":
                minimum = expected.get("minimum", 1)
                if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 0:
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 minimum 必须是非负整数。")
            elif requirement.kind == "text":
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
                if "center" in expected and not _finite_point(expected["center"]):
                    raise ValueError(f"验收规则 {requirement.id or requirement.kind} 的 center 无效。")
                if "diameter" in expected and (not isinstance(expected["diameter"], (int, float))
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
            elif requirement.kind == "deferred":
                pass
            else:
                raise ValueError(f"暂未注册的 v2 验收规则：{requirement.kind}。")
            if requirement.target and requirement.target not in known:
                raise ValueError(f"验收规则 {requirement.id or requirement.kind} 引用了不存在的对象 {requirement.target}。")
            if requirement.view and requirement.view not in view_ids:
                raise ValueError(f"验收规则 {requirement.id or requirement.kind} 引用了不存在的视图 {requirement.view}。")
        return self


def _validate_operation_graph(operation_by_id, output_owner):
    visiting = set()
    visited = set()

    def visit(operation_id):
        if operation_id in visiting:
            raise ValueError(f"操作依赖中存在循环：{operation_id}。")
        if operation_id in visited:
            return
        visiting.add(operation_id)
        for dependency in operation_by_id[operation_id].depends_on:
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
        parent = view_by_id[view_id].parent_view
        if parent:
            visit(parent)
        visiting.remove(view_id)
        visited.add(view_id)

    for view_id in view_by_id:
        visit(view_id)


def _ordered_operations(operations):
    operation_by_id = {operation.id: operation for operation in operations}
    output_owner = {output: operation.id for operation in operations for output in operation.outputs}
    ordered = []
    visited = set()

    def visit(operation):
        if operation.id in visited:
            return
        for dependency in operation.depends_on:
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
