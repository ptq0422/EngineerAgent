"""Versioned, extensible CAD plans and their first operation compiler."""

from __future__ import annotations

import math
import re
from copy import deepcopy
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
            allowed = {"center", "radius", "points", "layer"}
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
            if self.geometry.get("closed", kind != "polyline") and len(points) < 3:
                raise ValueError(f"闭合特征 {self.id} 至少需要三个顶点。")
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


def legacy_to_plan(geometry) -> CadPlanV2:
    """Convert the existing Geometry contract without changing its callers."""
    data = geometry.model_dump(mode="json")
    features = []
    for index, entity in enumerate(data.get("entities", [])):
        kind = entity["kind"]
        geometry_data = {"points": entity.get("points", [])}
        if kind == "polyline" and "closed" in entity:
            geometry_data["closed"] = entity["closed"]
        if entity.get("radius") is not None:
            geometry_data["radius"] = entity["radius"]
        if entity.get("component_id"):
            geometry_data["component_id"] = entity["component_id"]
        features.append({"id": f"feature_{index + 1}", "kind": kind, "geometry": geometry_data})
    operations = []
    for index, dimension in enumerate(data.get("dimensions", []), 1):
        operations.append({"id": f"dimension_{index}", "kind": "dimension",
                           "inputs": {}, "parameters": dimension})
    for index, text in enumerate(data.get("texts", []), 1):
        operations.append({"id": f"text_{index}", "kind": _TEXT_KIND_BY_ROLE.get(text.get("role"), "text"),
                           "inputs": {}, "parameters": {key: value for key, value in text.items() if key != "role"}})
    return CadPlanV2(unit=data.get("unit") or "mm", features=features, operations=operations,
                     stages=[stage for stage in data.get("stages", [])],
                     assumptions=data.get("assumptions", []), output_title=data.get("output_title"))


def _transform_point(point, view):
    point = list(point)
    if view is None or view.coordinate_space == "sheet":
        return point
    origin = view.origin or [0, 0]
    return [origin[0] + view.scale * point[0], origin[1] + view.scale * point[1]]


def _transform_length(value, view):
    if view is None or view.coordinate_space == "sheet":
        return value
    return value * view.scale


def _view_for(plan: CadPlanV2, view_id):
    if not view_id:
        return None
    return next((view for view in plan.views if view.id == view_id), None)


def _labeled_view_ids(operations, views):
    labeled = set()
    for operation in operations:
        view = views.get(operation.inputs.get("view"))
        kind = operation.kind.casefold()
        if view is None or kind not in _TEXT_KINDS:
            continue
        layer = str(operation.parameters.get("layer", "")).strip().upper()
        if (kind == "view_label" or layer == "VIEW_LABEL"
                or (view.name and operation.parameters.get("content") == view.name)):
            labeled.add(view.id)
    return labeled


def _section_mark_calls(view, parent_view):
    section = view.section
    first, second = section.cutting_line
    direction = _SECTION_DIRECTIONS[section.viewing_direction]
    perpendicular = [-direction[1], direction[0]]
    label = section.label.split("-", 1)[0]
    calls = []
    outputs = []
    calls.append(("draw_line", {"start": _transform_point(first, parent_view),
                                 "end": _transform_point(second, parent_view), "layer": section.layer}))
    outputs.append(f"{view.id}.cut_line")
    for index, endpoint in enumerate((first, second), 1):
        base = [endpoint[0] - direction[0] * 3, endpoint[1] - direction[1] * 3]
        for side in (-1, 1):
            wing = [base[0] + perpendicular[0] * side * 1.2,
                    base[1] + perpendicular[1] * side * 1.2]
            calls.append(("draw_line", {"start": _transform_point(wing, parent_view),
                                         "end": _transform_point(endpoint, parent_view), "layer": section.layer}))
            outputs.append(f"{view.id}.arrow_{index}_{side}")
        label_point = [endpoint[0] + perpendicular[0] * 2.5,
                       endpoint[1] + perpendicular[1] * 2.5]
        calls.append(("text_create", {"content": label,
                                      "insertion_point": _transform_point(label_point, parent_view),
                                      "height": _transform_length(section.text_height, parent_view),
                                      "layer": section.layer, "style": "ENGINEER_CN"}))
        outputs.append(f"{view.id}.label_{index}")
    return calls, outputs


def _feature_call(feature: PlanFeature, view=None):
    geometry = feature.geometry
    layer = geometry.get("layer") or feature.properties.get("layer")
    kind = feature.kind.casefold()
    points = geometry.get("points") or geometry.get("vertices")
    if kind in {"line", "edge"}:
        points = points or [geometry.get("start"), geometry.get("end")]
        if not points or len(points) != 2 or not all(_finite_point(point) for point in points):
            raise ValueError(f"特征 {feature.id} 的直线几何无效。")
        return "draw_line", {"start": _transform_point(points[0], view),
                              "end": _transform_point(points[1], view), "layer": layer}, feature.id
    if kind in _CIRCLE_FEATURE_KINDS:
        center = geometry.get("center") or (points[0] if points and len(points) == 1 else None)
        radius = geometry.get("radius")
        if not _finite_point(center) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
            raise ValueError(f"特征 {feature.id} 的圆形几何无效。")
        return "draw_circle", {"center": _transform_point(center, view),
                                "radius": _transform_length(radius, view), "layer": layer}, feature.id
    if kind in _POLYLINE_FEATURE_KINDS:
        if not isinstance(points, list) or len(points) < 2 or not all(_finite_point(point) for point in points):
            raise ValueError(f"特征 {feature.id} 的折线几何无效。")
        closed = bool(geometry.get("closed", kind != "polyline"))
        return "draw_polyline", {"vertices": [_transform_point(point, view) for point in points],
                                  "closed": closed, "layer": layer}, feature.id
    if kind == "block":
        position = geometry.get("position") or geometry.get("insertion_point") or (points[0] if points else None)
        component_id = geometry.get("component_id") or feature.properties.get("component_id")
        if not _finite_point(position) or not component_id:
            raise ValueError(f"特征 {feature.id} 的图块引用无效。")
        return "component_insert", {"component_id": component_id, "position": _transform_point(position, view),
                                      "layer": layer}, feature.id
    raise ValueError(f"暂不支持的 v2 特征类型：{feature.kind}。")


def _closed_profile_points(feature):
    kind = feature.kind.casefold()
    points = feature.geometry.get("points") or feature.geometry.get("vertices")
    if kind not in _POLYLINE_FEATURE_KINDS or not feature.geometry.get("closed", kind != "polyline"):
        raise ValueError(f"板件特征 {feature.id} 必须使用闭合二维轮廓。")
    if points[0] == points[-1]:
        points = points[:-1]
    return points


def _orthogonal_profile_edges(outline):
    points = _closed_profile_points(outline)
    edges = list(zip(points, points[1:] + points[:1]))
    if len(points) < 4 or any((a[0] == b[0]) == (a[1] == b[1]) for a, b in edges):
        raise ValueError(f"板件特征 {outline.id} 的正视轮廓必须由水平和垂直边组成。")
    return edges


def _plate_openings(operation, outline, feature_by_id):
    for ref in _reference_list(operation.inputs.get("feature_refs")):
        feature = feature_by_id[ref]
        members = [feature]
        if feature.kind.casefold() == "feature_group":
            members = [item for item in feature_by_id.values() if item.properties.get("pattern") == ref]
            if not members:
                raise ValueError(f"板件操作 {operation.id} 引用的阵列 {ref} 没有二维实体。")
        for member in members:
            if member.view != outline.view:
                raise ValueError(f"板件开孔 {member.id} 不属于正视图。")
            yield member


def _rectangular_opening_extents(opening):
    edges = _orthogonal_profile_edges(opening)
    points = [start for start, _ in edges]
    xs, ys = sorted({x for x, _ in points}), sorted({y for _, y in points})
    if len(points) != 4 or len(xs) != 2 or len(ys) != 2 or len({tuple(point) for point in points}) != 4:
        raise ValueError(f"板件开孔 {opening.id} 必须是圆孔或轴对齐的矩形槽。")
    return xs, ys


def _plate_edge_calls(operation, view, feature_by_id):
    parameters = operation.parameters
    thickness = parameters["thickness"]
    layer = parameters.get("layer", "0")
    hidden_layer = parameters.get("hidden_layer", "HIDDEN")
    outline = feature_by_id[operation.inputs["outline"]]
    edges = _orthogonal_profile_edges(outline)

    xs = sorted({a[0] for a, _ in edges})
    horizontal_edges = [(min(a[0], b[0]), max(a[0], b[0]), a[1])
                        for a, b in edges if a[1] == b[1]]
    exposed_edges = []
    for left, right in zip(xs, xs[1:]):
        midpoint = (left + right) / 2
        visible_y = max((y for start, end, y in horizontal_edges if start < midpoint < end), default=None)
        if visible_y is None:
            raise ValueError(f"板件俯视操作 {operation.id} 的轮廓在 X 方向不连续。")
        exposed_edges.append(visible_y)
    left, right = xs[0], xs[-1]
    steps = [x for x, a, b in zip(xs[1:-1], exposed_edges, exposed_edges[1:]) if a != b]
    visible_xs = {left, right, *steps}
    hidden_xs = set()
    for member in _plate_openings(operation, outline, feature_by_id):
        if member.kind.casefold() in _CIRCLE_FEATURE_KINDS:
            center = member.geometry.get("center") or member.geometry["points"][0]
            radius = member.geometry["radius"]
            limits = [center[0] - radius, center[0] + radius]
        else:
            limits, _ = _rectangular_opening_extents(member)
        if not left < limits[0] < limits[1] < right:
            raise ValueError(f"板件俯视操作 {operation.id} 的开孔 {member.id} 超出板轮廓。")
        hidden_xs.update(limits)

    corners = [[left, 0], [right, 0], [right, thickness], [left, thickness]]
    calls = [("draw_polyline", {"vertices": [_transform_point(point, view) for point in corners],
                                "closed": True, "layer": layer})]
    outputs = [f"{operation.id}.outline"]
    for label, positions, line_layer in (("step", steps, layer), ("hidden", sorted(hidden_xs - visible_xs), hidden_layer)):
        for index, x in enumerate(positions, 1):
            calls.append(("draw_line", {"start": _transform_point([x, 0], view),
                                        "end": _transform_point([x, thickness], view), "layer": line_layer}))
            outputs.append(f"{operation.id}.{label}_{index}")
    if operation.outputs and len(operation.outputs) != len(outputs):
        raise ValueError(f"板件俯视操作 {operation.id} 的 outputs 数量必须与生成实体数一致。")
    return calls, operation.outputs or outputs


def _plate_section_intervals(section, source, feature_by_id):
    first, second = section.cutting_line
    direction = _SECTION_DIRECTIONS[section.viewing_direction]
    normal_axis = 1 if direction[1] else 0
    span_axis = 1 - normal_axis
    station = first[normal_axis]
    if station != second[normal_axis]:
        raise ValueError("板件剖切线必须水平或垂直，观察方向必须垂直于剖切线。")
    cut_start, cut_end = sorted((first[span_axis], second[span_axis]))
    normal_sign = direction[normal_axis]

    def crosses(a, b):
        low, high = sorted((a, b))
        # At an edge, use the material on the side the arrows point towards.
        return low <= station < high if normal_sign > 0 else low < station <= high

    outline = feature_by_id[source.inputs["outline"]]
    crossings = sorted(a[span_axis] for a, b in _orthogonal_profile_edges(outline)
                       if a[span_axis] == b[span_axis] and crosses(a[normal_axis], b[normal_axis]))
    if len(crossings) % 2:
        raise ValueError(f"板件轮廓 {outline.id} 的剖切交点无法配对。")

    openings = []
    for opening in _plate_openings(source, outline, feature_by_id):
        if opening.kind.casefold() in _CIRCLE_FEATURE_KINDS:
            center = opening.geometry.get("center") or opening.geometry["points"][0]
            radius = opening.geometry["radius"]
            distance = abs(center[normal_axis] - station)
            if distance < radius:
                half_chord = math.sqrt((radius - distance) * (radius + distance))
                openings.append((center[span_axis] - half_chord, center[span_axis] + half_chord))
        else:
            extents = _rectangular_opening_extents(opening)
            if crosses(*extents[normal_axis]):
                openings.append(tuple(extents[span_axis]))
    openings.sort()

    material = []
    for start, end in zip(crossings[::2], crossings[1::2]):
        cursor, end = max(start, cut_start), min(end, cut_end)
        for left, right in openings:
            if left >= end:
                break
            if right <= cursor:
                continue
            if left - cursor > _SECTION_TOLERANCE:
                material.append((cursor, left))
            cursor = max(cursor, right)
        if end - cursor > _SECTION_TOLERANCE:
            material.append((cursor, end))
    if not material:
        raise ValueError(f"剖切线 {section.label} 的指定范围内没有可绘制的板件材料。")
    # Section-local x grows to the viewer's right. Preserve the source coordinate datum.
    if direction[1] < 0 or direction[0] > 0:
        material = [(-end, -start) for start, end in reversed(material)]
    return material


def _plate_section_calls(operation, view, source, feature_by_id, include_label):
    intervals = _plate_section_intervals(view.section, source, feature_by_id)
    thickness = source.parameters["thickness"]
    layer = view.section.layer
    pattern = operation.parameters.get("pattern", "ANSI31")
    calls, outputs, hatches = [], [], []
    for index, (left, right) in enumerate(intervals, 1):
        boundary = f"{operation.id}.material_{index}"
        hatch = f"{operation.id}.hatch_{index}"
        corners = [[left, 0], [right, 0], [right, thickness], [left, thickness]]
        calls.append(("draw_polyline", {"vertices": [_transform_point(point, view) for point in corners],
                                        "closed": True, "layer": layer}))
        outputs.append(boundary)
        hatches.append({"id": hatch, "kind": "hatch", "boundary_refs": [boundary], "view": view.id,
                        "pattern": pattern, "layer": layer, "outputs": [hatch]})
    if include_label:
        midpoint = (intervals[0][0] + intervals[-1][1]) / 2
        height = view.section.text_height
        calls.append(("text_create", {"content": view.name or f"{view.section.label} 剖视",
                                      "insertion_point": _transform_point([midpoint, -3 * height], view),
                                      "height": _transform_length(height, view), "layer": "VIEW_LABEL",
                                      "style": "ENGINEER_CN"}))
        outputs.append(f"{operation.id}.caption")
    return calls, outputs, hatches


def _hole_dimension_call(operation, view, feature_by_id):
    if len(operation.outputs) > 1 or (view and view.scale != 1):
        raise ValueError(f"关联尺寸操作 {operation.id} 使用 1:1 视图，且最多声明一个 output。")
    feature = feature_by_id[_reference_list(operation.inputs["feature_refs"])[0]]
    if feature.kind.casefold() not in _CIRCLE_FEATURE_KINDS:
        raise ValueError(f"尺寸操作 {operation.id} 必须引用一个圆孔实体。")
    center = feature.geometry.get("center") or feature.geometry["points"][0]
    parameters = operation.parameters
    arguments = {"layer": parameters.get("layer", "DIM")}
    if operation.kind.casefold() == "hole_diameter_dimension":
        leader_length = parameters.get("leader_length", 0)
        if not _finite_point([leader_length, 0]) or leader_length < 0:
            raise ValueError(f"尺寸操作 {operation.id} 的 leader_length 必须为非负数。")
        x, y = center
        radius = feature.geometry["radius"]
        points = [[x - radius, y], [x + radius, y]]
        arguments.update(kind="diametric", leader_length=leader_length)
    else:
        datum = parameters["datum"]
        horizontal = parameters["axis"] == "x"
        coordinate = 0 if horizontal else 1
        if datum[coordinate] == center[coordinate]:
            raise ValueError(f"尺寸操作 {operation.id} 的孔心与基准在标注方向上重合。")
        points = [datum, center, parameters["position"]]
        arguments.update(kind="rotated", rotation=0 if horizontal else math.pi / 2)
    arguments["points"] = [_transform_point(point, view) for point in points]
    return "dimension_create", arguments


def compile_plan(plan: CadPlanV2):
    """Compile the first operation slice while preserving logical references."""
    coordinates = plan.coordinate_system
    if (coordinates.model_origin != [0, 0] or coordinates.view_origin != [0, 0]
            or coordinates.sheet_origin != [0, 0]
            or coordinates.model_axes or coordinates.view_axes or coordinates.sheet_axes):
        raise ValueError("当前执行器只支持默认 WCS/图纸坐标，非默认 coordinate_system 尚未接入变换编译。")
    calls = []
    call_outputs = []
    runtime_operations = []
    section_requirements = []
    feature_by_id = {feature.id: feature for feature in plan.features}

    views = {view.id: view for view in plan.views}
    for feature in plan.features:
        if feature.kind.casefold() in {"reference", "hole_projection", "feature_group"}:
            continue
        name, arguments, output = _feature_call(feature, views.get(feature.view))
        calls.append((name, arguments))
        call_outputs.append(output)

    output_views = {feature.id: feature.view for feature in plan.features}
    for view in plan.views:
        if view.kind.casefold() not in {"section", "partial_section"}:
            continue
        parent_view = views[view.parent_view]
        section_calls, section_outputs = _section_mark_calls(view, parent_view)
        calls.extend(section_calls)
        call_outputs.extend(section_outputs)
        output_views.update({output: parent_view.id for output in section_outputs})

    operations = _ordered_operations([*plan.operations, *plan.annotations])
    operation_by_id = {operation.id: operation for operation in operations}
    labeled_views = _labeled_view_ids(operations, views)
    include_labels = "view_labels" not in _as_list(plan.presentation.get("omit_annotations"))
    for operation in operations:
        kind = operation.kind.casefold()
        parameters = dict(operation.parameters)
        view = _view_for(plan, operation.inputs.get("view"))
        if kind == "plate_edge_view":
            edge_calls, edge_outputs = _plate_edge_calls(operation, view, feature_by_id)
            calls.extend(edge_calls)
            call_outputs.extend(edge_outputs)
        elif kind == "plate_section_view":
            source = operation_by_id[operation.inputs["source"]]
            section_calls, section_outputs, hatches = _plate_section_calls(
                operation, view, source, feature_by_id, include_labels and view.id not in labeled_views,
            )
            calls.extend(section_calls)
            call_outputs.extend(section_outputs)
            runtime_operations.extend(hatches)
            section_requirements.append(PlanRequirement(
                id=operation.id, kind="entity_exists", view=view.id,
                expected={"entity_type": "HATCH", "layer": view.section.layer, "minimum": len(hatches)},
            ))
        elif kind in _HOLE_DIMENSION_KINDS:
            calls.append(_hole_dimension_call(operation, view, feature_by_id))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in _DIMENSION_KINDS:
            if len(operation.outputs) > 1:
                raise ValueError(f"尺寸操作 {operation.id} 最多只能声明一个 output。")
            annotation_kind = parameters.pop("kind", kind.removesuffix("_dimension") or "aligned")
            points = parameters.pop("points", None)
            expected_points = {"aligned": 3, "rotated": 3, "angular": 4, "radial": 2, "diametric": 2}
            if annotation_kind not in expected_points or not isinstance(points, list) or len(points) != expected_points[annotation_kind] or not all(_finite_point(point) for point in points):
                raise ValueError(f"尺寸操作 {operation.id} 必须提供 points。")
            leader_length = parameters.pop("leader_length", 0)
            if not isinstance(leader_length, (int, float)) or not math.isfinite(leader_length) or leader_length < 0:
                raise ValueError(f"尺寸操作 {operation.id} 的 leader_length 无效。")
            arguments = {"kind": annotation_kind, "points": [_transform_point(point, view) for point in points],
                         "leader_length": _transform_length(leader_length, view), "layer": parameters.pop("layer", None)}
            if annotation_kind == "rotated":
                rotation = parameters.get("rotation", 0)
                if not _finite_point([rotation, 0]):
                    raise ValueError(f"尺寸操作 {operation.id} 的 rotation 无效。")
                arguments["rotation"] = rotation
            calls.append(("dimension_create", arguments))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"text", "view_label", "technical_note", "title_block"}:
            if len(operation.outputs) > 1:
                raise ValueError(f"文字操作 {operation.id} 最多只能声明一个 output。")
            required = {"content", "insertion_point", "height"} - parameters.keys()
            if required:
                raise ValueError(f"文字操作 {operation.id} 缺少：{', '.join(sorted(required))}。")
            parameters["insertion_point"] = _transform_point(parameters["insertion_point"], view)
            parameters["height"] = _transform_length(parameters["height"], view)
            if kind in _ANNOTATION_LAYER_BY_KIND and parameters.get("layer") is None:
                parameters["layer"] = _ANNOTATION_LAYER_BY_KIND[kind]
            calls.append(("text_create", parameters))
            call_outputs.append(operation.outputs[0] if operation.outputs else operation.id)
        elif kind in {"centerline", "center_line"}:
            refs = _reference_list(operation.inputs.get("feature_refs", []))
            generated_outputs = []
            explicit_segments = parameters.get("segments")
            if explicit_segments:
                for index, segment in enumerate(explicit_segments, 1):
                    _require_line({"start": segment[0], "end": segment[1]}, operation.id)
                    calls.append(("draw_line", {"start": _transform_point(segment[0], view),
                                                  "end": _transform_point(segment[1], view),
                                                  "layer": parameters.get("layer", "CENTER")}))
                    generated_outputs.append(f"{operation.id}.segment_{index}")
                if operation.outputs and len(operation.outputs) != len(generated_outputs):
                    raise ValueError(f"中心线操作 {operation.id} 的 outputs 数量必须与生成线段数一致。")
                call_outputs.extend(operation.outputs or generated_outputs)
                continue
            for ref in refs:
                feature = feature_by_id.get(ref)
                if not feature or feature.kind.casefold() not in {"circle", "cylindrical_bore", "hole", "shaft"}:
                    raise ValueError(f"中心线操作 {operation.id} 需要圆形特征引用。")
                center = feature.geometry.get("center")
                radius = feature.geometry.get("radius")
                extension = parameters.get("extension", 1.2)
                if not _finite_point(center) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
                    raise ValueError(f"中心线操作 {operation.id} 引用的圆形特征几何无效。")
                if not isinstance(extension, (int, float)) or not math.isfinite(extension) or extension <= 0:
                    raise ValueError(f"中心线操作 {operation.id} 的 extension 必须是正有限数。")
                center = _transform_point(center, view)
                radius = _transform_length(radius * extension, view)
                layer = parameters.get("layer", "CENTER")
                calls.extend([( "draw_line", {"start": [center[0] - radius, center[1]], "end": [center[0] + radius, center[1]], "layer": layer}),
                              ("draw_line", {"start": [center[0], center[1] - radius], "end": [center[0], center[1] + radius], "layer": layer})])
                generated_outputs.extend([f"{operation.id}.{ref}.x", f"{operation.id}.{ref}.y"])
            if operation.outputs and len(operation.outputs) != len(generated_outputs):
                raise ValueError(f"中心线操作 {operation.id} 的 outputs 数量必须与生成线段数一致。")
            call_outputs.extend(operation.outputs or generated_outputs)
        elif kind in {"hidden_line", "hidden_lines", "section_mark"}:
            lines = parameters.get("lines", [])
            if kind == "section_mark" and not lines:
                start, end = parameters.get("start"), parameters.get("end")
                if _finite_point(start) and _finite_point(end):
                    lines = [{"start": start, "end": end}]
            if operation.inputs.get("feature_refs") and not lines:
                raise ValueError(f"操作 {operation.id} 的 feature_refs 投影尚未实现，请暂用显式 lines。")
            if not lines:
                raise ValueError(f"操作 {operation.id} 必须提供 lines 或 start/end。")
            for line in lines:
                _require_line(line, operation.id)
            layer = parameters.get("layer", "HIDDEN" if kind.startswith("hidden") else "SECTION")
            generated_outputs = []
            for index, line in enumerate(lines):
                calls.append(("draw_line", {"start": _transform_point(line["start"], view),
                                              "end": _transform_point(line["end"], view), "layer": layer}))
                generated_outputs.append(f"{operation.id}.line_{index + 1}")
            if kind == "section_mark" and parameters.get("label"):
                for label_index, point in enumerate((parameters.get("label_start"), parameters.get("label_end")), 1):
                    if _finite_point(point):
                        calls.append(("text_create", {"content": parameters["label"],
                                                       "insertion_point": _transform_point(point, view),
                                                       "height": _transform_length(parameters.get("text_height", 3.5), view), "layer": layer,
                                                       "style": parameters.get("style", "ENGINEER_CN")}))
                        generated_outputs.append(f"{operation.id}.label_{label_index}")
            if operation.outputs and len(operation.outputs) != len(generated_outputs):
                raise ValueError(f"操作 {operation.id} 的 outputs 数量必须与生成实体数一致。")
            call_outputs.extend(operation.outputs or generated_outputs)
        elif kind == "hatch":
            if len(operation.outputs) > 1:
                raise ValueError(f"填充操作 {operation.id} 最多只能声明一个 output。")
            boundaries = _reference_list(operation.inputs.get("boundaries", []))
            if not boundaries:
                raise ValueError(f"填充操作 {operation.id} 必须提供 boundaries。")
            runtime_operations.append({"id": operation.id, "kind": "hatch", "boundary_refs": boundaries,
                                       "view": operation.inputs.get("view"),
                                       "pattern": parameters.get("pattern", "ANSI31"),
                                       "layer": parameters.get("layer", "SECTION"),
                                       "outputs": operation.outputs or [operation.id]})
        elif kind == "feature_group":
            if not operation.inputs.get("features"):
                raise ValueError(f"特征组操作 {operation.id} 必须提供 features。")
        else:
            raise ValueError(f"暂不支持的 v2 操作类型：{operation.kind}。")
    stages = plan.stages
    stage_counts = [int(stage.get("entity_count", 0)) for stage in stages]
    if not stage_counts or sum(stage_counts) != len(calls) or any(
        not 1 <= count <= MAX_STAGE_ENTITIES for count in stage_counts
    ):
        if len(calls) <= MAX_STAGE_ENTITIES:
            stages = [{"title": "绘制计划", "entity_count": len(calls)}]
        else:
            stages = [
                {"title": f"绘制第 {offset + 1}–{min(offset + MAX_STAGE_ENTITIES, len(calls))} 项",
                 "entity_count": min(MAX_STAGE_ENTITIES, len(calls) - offset)}
                for offset in range(0, len(calls), MAX_STAGE_ENTITIES)
            ]
    requirements = []
    for item in [*plan.requirements, *section_requirements]:
        requirement = item.model_dump(mode="json")
        expected = requirement["expected"]
        if requirement["kind"] == "dimension" and "value" not in expected and "diameter" in expected:
            expected["value"] = expected["diameter"]
        requirements.append(requirement)
    operation_views = {}
    for operation in operations:
        view_id = operation.inputs.get("view")
        for output in call_outputs:
            if output == operation.id or output in operation.outputs or output.startswith(f"{operation.id}."):
                operation_views[output] = view_id
    output_views.update(operation_views)
    for operation in operations:
        if operation.kind.casefold() == "hatch":
            for output in operation.outputs or [operation.id]:
                output_views[output] = operation.inputs.get("view")
    for runtime_operation in runtime_operations:
        output_views.update({output: runtime_operation.get("view")
                             for output in runtime_operation["outputs"]})
    if section_requirements:
        compiled_ids = [*call_outputs, *(output for op in runtime_operations for output in op["outputs"])]
        if len(set(compiled_ids)) != len(compiled_ids):
            raise ValueError("板件剖视的输出 ID 与其他绘图图元重名。")
    return {"calls": calls, "call_outputs": call_outputs, "runtime_operations": runtime_operations,
            "call_views": [output_views.get(output) for output in call_outputs],
            "view_outputs": {view.id: [output for output, owner in output_views.items() if owner == view.id]
                             for view in plan.views},
            "requirements": requirements, "stages": stages}


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _append_unique(values, additions):
    for item in additions:
        if isinstance(item, str) and item and item not in values:
            values.append(item)


def _pattern_locations(geometry, feature_id, point_field):
    if "grid" not in geometry:
        points = geometry.get(point_field)
        if not isinstance(points, list) or not 0 < len(points) < MAX_PLAN_FEATURES or not all(map(_finite_point, points)):
            raise ValueError(f"阵列 {feature_id} 的 {point_field} 必须是有效二维坐标列表。")
        return points
    if point_field in geometry:
        raise ValueError(f"阵列 {feature_id} 只能使用 grid 或 {point_field} 中的一种定位。")
    grid = geometry["grid"]
    if not isinstance(grid, dict) or set(grid) != {"x", "y"}:
        raise ValueError(f"阵列 {feature_id} 的 grid 必须包含 x 和 y 坐标列表。")
    xs, ys = grid["x"], grid["y"]
    if any(not isinstance(axis, list) or not axis for axis in (xs, ys)):
        raise ValueError(f"阵列 {feature_id} 的 grid 坐标列表不能为空。")
    if len(xs) * len(ys) >= MAX_PLAN_FEATURES:
        raise ValueError(f"阵列 {feature_id} 的展开实体数超出计划容量。")
    for axis in (xs, ys):
        if not all(_finite_point([value, 0]) for value in axis) or len(set(axis)) != len(axis):
            raise ValueError(f"阵列 {feature_id} 的 grid 坐标必须为不重复的有限数值。")
    return [[x, y] for y in ys for x in xs]


def _notched_plate_geometry(geometry, feature_id):
    origin = geometry.get("origin", [0, 0])
    width, height = geometry.get("width"), geometry.get("height")
    if not _finite_point(origin) or not _finite_point([width, height]) or min(width, height) <= 0:
        raise ValueError(f"阶梯板 {feature_id} 必须提供有效 origin、width 和 height。")
    edges = {
        "bottom": (width, height, False, lambda s, d: (s, d)),
        "right": (height, width, False, lambda s, d: (width - d, s)),
        "top": (width, height, True, lambda s, d: (s, height - d)),
        "left": (height, width, True, lambda s, d: (d, s)),
    }
    notches = geometry.get("notches", [])
    if not isinstance(notches, list):
        raise ValueError(f"阶梯板 {feature_id} 的 notches 必须为列表。")
    cuts = {edge: [] for edge in edges}
    boxes = []
    for notch in notches:
        edge = notch.get("edge") if isinstance(notch, dict) else None
        if not isinstance(edge, str) or edge not in edges:
            raise ValueError(f"阶梯板 {feature_id} 的缺口必须指定 bottom、right、top 或 left。")
        start, span, depth = notch.get("start"), notch.get("width"), notch.get("depth")
        length, max_depth, _, point_at = edges[edge]
        if not _finite_point([start, span]) or not _finite_point([depth, 0]) or not (
            span > 0 and 0 < start < start + span < length and 0 < depth < max_depth
        ):
            raise ValueError(f"阶梯板 {feature_id} 的 {edge} 缺口必须位于边内，且深度不能穿透对边。")
        end = start + span
        x1, y1 = point_at(start, 0)
        x2, y2 = point_at(end, depth)
        left, right = sorted((x1, x2))
        bottom, top = sorted((y1, y2))
        if any(left <= r and l <= right and bottom <= t and b <= top for l, b, r, t in boxes):
            raise ValueError(f"阶梯板 {feature_id} 的缺口彼此相交或相接。")
        boxes.append((left, bottom, right, top))
        cuts[edge].append((start, end, depth))
    points = []
    for edge, (length, _, reverse, point_at) in edges.items():
        points.append(point_at(length if reverse else 0, 0))
        for start, end, depth in sorted(cuts[edge], reverse=reverse):
            first, last = (end, start) if reverse else (start, end)
            points.extend((point_at(first, 0), point_at(first, depth), point_at(last, depth), point_at(last, 0)))
    return {"points": [[origin[0] + x, origin[1] + y] for x, y in points],
            "closed": True, "layer": geometry.get("layer")}


def normalize_plan_payload(value, warnings=None):
    """Normalize common model aliases into the executable v2 vocabulary."""
    warnings = warnings if warnings is not None else []
    if isinstance(value, CadPlanV2):
        return value
    data = deepcopy(value or {})
    if not isinstance(data, dict):
        return data
    coordinates = data.get("coordinate_system") or {}
    if coordinates:
        identity_axes = coordinates.get("model_axes") in (None, [], [[1, 0], [0, 1]]) and coordinates.get("view_axes") in (None, [], [[1, 0], [0, 1]]) and coordinates.get("sheet_axes") in (None, [], [[1, 0], [0, 1]])
        zero_origins = all(coordinates.get(key, [0, 0]) == [0, 0] for key in ("model_origin", "view_origin", "sheet_origin"))
        if not identity_axes or not zero_origins:
            raise ValueError("当前仅支持默认二维坐标变换；计划包含非默认坐标系，需用户确认转换后再提交。")
        coordinates.pop("model_axes", None)
        coordinates.pop("view_axes", None)
        coordinates.pop("sheet_axes", None)
        data["coordinate_system"] = coordinates
        warnings.append("坐标系标签已保留，单位轴已归一化为默认二维图纸坐标。")
    source_operations = [*data.get("operations", []), *data.get("annotations", [])]
    if any((raw.get("inputs") or {}).get("coordinate_space") == "sheet"
            or (raw.get("parameters") or {}).get("coordinate_space") == "sheet"
            for raw in source_operations):
        if not any(view.get("coordinate_space") == "sheet" for view in data.get("views", [])):
            data.setdefault("views", []).append({"id": "sheet_space", "kind": "sheet", "coordinate_space": "sheet"})
            warnings.append("图纸坐标文字已绑定到自动补充的 sheet_space 视图，坐标值保持不变。")
    features = []
    for raw in data.get("features", []):
        item = dict(raw)
        feature_kind = str(item.get("kind", "")).casefold()
        geometry = dict(item.get("geometry") or {})
        if feature_kind == "notched_plate":
            geometry = _notched_plate_geometry(geometry, item["id"])
            item["kind"] = "plate"
        elif feature_kind == "rectangular_plate":
            vertices = geometry.pop("face_vertices", None)
            if vertices is not None:
                geometry["points"] = vertices
                geometry["closed"] = True
            else:
                origin = geometry.get("origin", [0, 0])
                width, height = geometry.get("width"), geometry.get("height")
                if _finite_point(origin) and isinstance(width, (int, float)) and isinstance(height, (int, float)):
                    x, y = origin
                    geometry["points"] = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]
                    geometry["closed"] = True
            item["kind"] = "plate"
            warnings.append(f"特征 {item.get('id', '')} 的 rectangular_plate 已映射为二维闭合多段线。")
        elif feature_kind == "through_hole":
            item["kind"] = "hole"
            warnings.append(f"特征 {item.get('id', '')} 的 through_hole 已映射为二维圆。")
        elif feature_kind in {"hole_pattern", "slot_pattern"}:
            original_id = item["id"]
            is_hole = feature_kind == "hole_pattern"
            points = _pattern_locations(geometry, original_id, "centers" if is_hole else "origins")
            properties = {**(item.get("properties") or {}), "pattern": original_id}
            layer = geometry.get("layer") or properties.get("layer")
            if is_hole:
                diameter = geometry.get("diameter")
                if not _finite_point([diameter, 0]) or diameter <= 0:
                    raise ValueError(f"孔阵列 {original_id} 的 diameter 必须为正数。")
            else:
                width, height = geometry.get("width"), geometry.get("height")
                if not _finite_point([width, height]) or min(width, height) <= 0:
                    raise ValueError(f"矩形槽阵列 {original_id} 的 width 和 height 必须为正数。")
            item["kind"] = "feature_group"
            item["geometry"] = {}
            features.append(item)
            for index, (x, y) in enumerate(points, 1):
                if is_hole:
                    member_geometry = {"center": [x, y], "radius": diameter / 2, "layer": layer}
                else:
                    member_geometry = {"points": [[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
                                       "closed": True, "layer": layer}
                features.append({
                    "id": f"{original_id}_{index}",
                    "kind": "hole" if is_hole else "polyline",
                    "view": item.get("view"),
                    "geometry": member_geometry,
                    "properties": properties if is_hole else {**properties, "role": "rectangular_slot"},
                })
            warnings.append(f"阵列特征 {original_id} 已展开为 {len(points)} 个二维实体。")
            continue
        elif feature_kind == "section_path":
            line = geometry.pop("line", None)
            item["kind"] = "reference"
            if isinstance(line, list) and len(line) == 2:
                geometry["hidden_segments"] = [line]
            warnings.append(f"剖切路径 {item.get('id', '')} 保留为参考信息，剖视轮廓未生成。")
        if "diameter" in geometry:
            diameter = geometry.pop("diameter")
            if "radius" in geometry and not math.isclose(float(geometry["radius"]) * 2, float(diameter), rel_tol=0, abs_tol=1e-7):
                raise ValueError(f"特征 {item.get('id', '')} 的 diameter 与 radius 不一致。")
            geometry.setdefault("radius", float(diameter) / 2)
            warnings.append(f"特征 {item.get('id', '')} 的 diameter 已换算为半径供二维圆编译。")
        if item.get("kind", "").casefold() == "hole_projection":
            item["kind"] = "reference"
            item.setdefault("properties", {}).setdefault("layer", "HIDDEN")
            warnings.append(f"特征 {item.get('id', '')} 的 hole_projection 已按 hidden_segments 编译为二维线段。")
        item["geometry"] = geometry
        features.append(item)
    data["features"] = features
    feature_ids = {item.get("id") for item in features}
    view_ids = [view.get("id") for view in data.get("views", []) if isinstance(view, dict) and view.get("id")]
    if len(view_ids) > 1:
        default_view = view_ids[0]
        for item in features:
            if not item.get("view"):
                item["view"] = default_view

    operations = []
    for raw in [*data.get("operations", []), *data.get("annotations", [])]:
        item = dict(raw)
        kind = str(item.get("kind", "")).casefold()
        inputs = dict(item.get("inputs") or {})
        parameters = dict(item.get("parameters") or {})
        targets = _as_list(inputs.get("targets"))
        if targets:
            refs = []
            _append_unique(refs, _as_list(inputs.get("feature")))
            _append_unique(refs, targets)
            inputs["feature_refs"] = refs
            inputs.pop("feature", None)
            inputs.pop("targets", None)
            warnings.append(f"操作 {item.get('id', '')} 的 targets 已作为引用关系保留；当前编译器不据此推导投影几何。")
        kind_aliases = {
            "aligned": "aligned_dimension", "rotated": "rotated_dimension", "angular": "angular_dimension",
            "radial": "radial_dimension", "diametric": "diametric_dimension",
        }
        if kind in kind_aliases:
            item["kind"] = kind_aliases[kind]
            kind = item["kind"]
            warnings.append(f"操作 {item.get('id', '')} 的 {raw.get('kind')} 已映射为 {kind}。")
        refs = []
        for key in ("feature_refs", "feature", "features", "related_features"):
            _append_unique(refs, _as_list(inputs.get(key)))
        if any(key in inputs for key in ("feature", "features", "related_features")):
            warnings.append(f"操作 {item.get('id', '')} 的 feature 引用字段已归一化为 feature_refs。")
        if refs and kind not in {"hatch"}:
            inputs["feature_refs"] = refs
        for key in ("feature", "features", "related_features"):
            if key in inputs and kind != "hatch":
                inputs.pop(key, None)
                warnings.append(f"操作 {item.get('id', '')} 的输入别名 {key} 已移除，引用统一保留在 feature_refs。")
        if kind == "hatch":
            boundaries = _as_list(inputs.get("boundaries"))
            _append_unique(boundaries, _as_list(inputs.get("feature")))
            _append_unique(boundaries, _as_list(inputs.get("boundary")))
            inputs["boundaries"] = boundaries
            inputs.pop("boundary", None)
        if kind == "cutting_line":
            if "source_view" in inputs and "view" not in inputs:
                inputs["view"] = inputs["source_view"]
            inputs.pop("source_view", None)
            inputs.pop("outline", None)
        if kind in {"text", "view_label", "technical_note", "title_block"}:
            inputs.pop("arrow", None)
            coordinate_space = inputs.pop("coordinate_space", None)
            if coordinate_space == "sheet":
                inputs.setdefault("view", "sheet_space")
        if kind in {"hidden_line", "hidden_lines"} and "segments" in parameters:
            parameters["lines"] = parameters.pop("segments")
            warnings.append(f"操作 {item.get('id', '')} 的 segments 已归一化为 lines。")
        if kind == "cutting_line":
            item["kind"] = "section_mark"
            kind = "section_mark"
            cutting_line = parameters.pop("cutting_line", None)
            cutting_line = cutting_line or parameters.pop("source_line", None)
            display_segments = parameters.pop("display_segments", None)
            if display_segments:
                parameters["lines"] = display_segments
            elif cutting_line and len(cutting_line) == 2:
                parameters["lines"] = [{"start": cutting_line[0], "end": cutting_line[1]}]
            if cutting_line and len(cutting_line) == 2:
                parameters["label_start"], parameters["label_end"] = cutting_line
            end_labels = parameters.pop("end_labels", None)
            parameters["label"] = parameters.get("label") or ("-".join(end_labels) if end_labels else None)
            parameters.pop("viewing_direction", None)
            parameters.pop("arrows", None)
            parameters.pop("reuse_section_definition", None)
            if item.get("outputs"):
                item["outputs"] = []
                warnings.append(f"操作 {item.get('id', '')} 的剖切符号输出由编译器生成，已忽略模型声明的扁平 output 列表。")
            warnings.append(f"操作 {item.get('id', '')} 的 cutting_line 已映射到 section_mark。")
        if kind in {"dimensions", "texts"}:
            entries = parameters.get(kind, [])
            generated = []
            for index, entry in enumerate(entries, 1):
                entry = dict(entry)
                if kind == "dimensions":
                    points = entry.get("points")
                    if entry.get("status") == "proposed":
                        warnings.append(f"标注 {item.get('id', '')}_{index} 依赖提议的孔位，保留为待确认标注。")
                    elif isinstance(points, list) and len(points) in {2, 3, 4} and all(_finite_point(point) for point in points):
                        dimension_kind = entry.get("kind", "aligned")
                        generated.append({"id": f"{item['id']}_{index}", "kind": f"{dimension_kind}_dimension",
                                          "inputs": {"view": inputs.get("view")},
                                          "parameters": {"kind": dimension_kind, "points": points,
                                                         "layer": entry.get("layer", parameters.get("layer"))}})
                    else:
                        warnings.append(f"標注 {item.get('id', '')}_{index} 缺少已確認的二维坐标，已保留为待处理标注。")
                else:
                    point = entry.get("insertion_point")
                    if _finite_point(point) and isinstance(entry.get("content"), str) and isinstance(entry.get("height"), (int, float)):
                        generated.append({"id": f"{item['id']}_{index}", "kind": _TEXT_KIND_BY_ROLE.get(entry.get("role"), "text"),
                                          "inputs": {"view": "sheet_space" if parameters.get("coordinate_space") == "sheet" else inputs.get("view")},
                                          "parameters": {key: entry[key] for key in ("content", "insertion_point", "height", "layer", "style") if key in entry}})
            operations.extend(generated)
            if kind == "dimensions" and len(generated) < len(entries):
                data.setdefault("presentation", {}).setdefault("deferred_annotations", []).append(
                    {"operation_id": item.get("id"), "kind": kind,
                     "items": [entry for entry in entries if entry.get("status") == "proposed"
                               or not isinstance(entry.get("points"), list)]}
                )
            warnings.append(f"操作 {item.get('id', '')} 的 {kind} 已拆分为可单独校验的标注操作。")
            continue
        if kind == "draw_features":
            item["kind"] = "feature_group"
            inputs = {"view": inputs.get("view"), "features": _as_list(inputs.get("features"))}
            parameters = {key: parameters[key] for key in ("layer", "linetype") if key in parameters}
            warnings.append(f"操作 {item.get('id', '')} 的 draw_features 作为任务依赖组处理，实际几何来自 features。")
        unsupported_dependency_kinds = {
            "closed_polyline", "circles_from_features", "project_outline", "section_outline", "centerlines",
            "project_visible", "project_section", "section_line",
        }
        if kind in unsupported_dependency_kinds:
            refs = []
            for key in ("feature", "features", "feature_refs"):
                _append_unique(refs, _as_list(inputs.get(key)))
            item["kind"] = "feature_group"
            kind = "feature_group"
            inputs = {"features": [ref for ref in refs if ref in feature_ids]}
            parameters = {}
            warnings.append(f"操作 {item.get('id', '')} 的 {raw.get('kind')} 暂无独立投影编译，保留为依赖记录。")
        if kind in _CENTERLINE_KINDS and "points" in parameters:
            segments = [parameters.pop("points")]
            if "segments" in parameters and parameters["segments"] != segments:
                raise ValueError(f"中心线操作 {item.get('id', '')} 的 points 与 segments 不一致。")
            parameters["segments"] = segments
            warnings.append(f"操作 {item.get('id', '')} 的 points 已按原坐标归一化为 segments。")
        if kind in _CENTERLINE_KINDS and inputs.get("feature_refs"):
            expanded_refs = []
            for ref in inputs["feature_refs"]:
                group_members = [feature["id"] for feature in features
                                 if (feature.get("properties") or {}).get("pattern") == ref]
                _append_unique(expanded_refs, group_members or [ref])
            inputs["feature_refs"] = expanded_refs
            targets = _as_list((raw.get("inputs") or {}).get("targets"))
            unresolved_refs = [ref for ref in expanded_refs if ref not in feature_ids]
            if (targets or unresolved_refs) and not parameters.get("segments"):
                item["kind"] = "feature_group"
                kind = "feature_group"
                inputs = {"features": [ref for ref in expanded_refs if ref in feature_ids]}
                parameters = {}
                warnings.append(f"操作 {item.get('id', '')} 的中心线引用已保留为依赖；未生成未验证的轴线。")
        if kind in _DIMENSION_KINDS:
            inputs = {key: value for key, value in inputs.items() if key == "view"}
            points = parameters.get("points")
            if not isinstance(points, list) or any(not _finite_point(point) for point in points):
                item["kind"] = "feature_group"
                kind = "feature_group"
                inputs = {"features": [next(iter(feature_ids))] if feature_ids else []}
                parameters = {}
                warnings.append(f"操作 {item.get('id', '')} 的尺寸坐标包含未确认参数，已延后为依赖记录。")
        if kind in _DIMENSION_KINDS:
            for key in ("expected_value", "text_prefix", "status"):
                if key in parameters:
                    parameters.pop(key)
                    warnings.append(f"操作 {item.get('id', '')} 的 {key} 不属于尺寸创建参数，验收信息保留在 requirements。")
        if kind in {"text", "view_label", "technical_note", "title_block"}:
            if "point" in parameters and "insertion_point" not in parameters:
                parameters["insertion_point"] = parameters.pop("point")
                warnings.append(f"操作 {item.get('id', '')} 的 point 已映射为 insertion_point。")
            elif "point" in parameters:
                parameters.pop("point", None)
            role = parameters.pop("role", None)
            if role:
                item["kind"] = _TEXT_KIND_BY_ROLE.get(role, kind)
                kind = item["kind"]
                warnings.append(f"操作 {item.get('id', '')} 的文字 role={role} 已映射到 {kind}。")
            if parameters.pop("alignment", None) is not None:
                warnings.append(f"操作 {item.get('id', '')} 的 alignment 暂无 AutoCAD 文字对齐编译，按 insertion_point 创建。")
        if kind in {"centerline", "center_line"}:
            if "linetype" in parameters:
                parameters.pop("linetype")
                warnings.append(f"操作 {item.get('id', '')} 的 linetype 属性尚未编译，几何仍按 layer 创建。")
        if kind in {"hidden_line", "hidden_lines"} and "linetype" in parameters:
            parameters.pop("linetype")
            warnings.append(f"操作 {item.get('id', '')} 的 linetype 属性尚未编译，几何仍按 layer 创建。")
        if kind in {"hidden_line", "hidden_lines"}:
            if inputs.get("feature_refs") and not parameters.get("lines"):
                item["kind"] = "feature_group"
                kind = "feature_group"
                inputs = {"features": [ref for ref in _reference_list(inputs.get("feature_refs", [])) if ref in feature_ids]}
                parameters = {}
                warnings.append(f"操作 {item.get('id', '')} 的 hidden_lines 暂无特征投影编译，保留为依赖记录。")

            for key in ("extent", "x_positions", "merge_coincident", "draw_above_hatch"):
                if key in parameters:
                    parameters.pop(key, None)
                    warnings.append(f"操作 {item.get('id', '')} 的 {key} 尚未接入二维线段编译。")
            inputs.pop("outline", None)
            inputs.pop("target", None)
            inputs.pop("align_with", None)
        if kind in {"aligned_dimension", "angular_dimension", "radial_dimension", "diametric_dimension"}:
            inputs = {key: value for key, value in inputs.items() if key in {"view", "feature_refs"}}
            for key in ("leader_end", "prefix", "suffix", "reference", "avoid", "measure_axis", "extension_reference", "extension_reference_projection", "defer_until_parameter_confirmed"):
                parameters.pop(key, None)

        if kind == "hatch":
            for key in ("scale", "angle", "angle_deg", "spacing", "associative", "islands", "exclude_voids"):
                if key in parameters:
                    parameters.pop(key)
                    warnings.append(f"操作 {item.get('id', '')} 的 hatch 参数 {key} 尚未接入 AutoCADMCP。")
        item["inputs"] = {key: value for key, value in inputs.items() if value is not None}
        item["parameters"] = parameters
        operations.append(item)
    data["operations"] = operations
    data["annotations"] = []

    requirements = []
    for raw in data.get("requirements", []):
        item = dict(raw)
        kind = str(item.get("kind", "")).casefold()
        expected = dict(item.get("expected") or {})
        for key in ("entity_type", "layer", "minimum", "value", "diameter", "tolerance", "content", "name"):
            if key in item:
                expected.setdefault(key, item.pop(key))
        if kind == "circle":
            if "diameter" not in expected:
                expected["diameter"] = item.get("expected_value")
            item["kind"] = "feature_geometry"
            if "expected_value" in item:
                item.pop("expected_value")
            warnings.append(f"验收规则 {item.get('id', '')} 的 circle 已转为 feature_geometry。")
        elif kind in {"centerline", "hidden_line", "cutting_line", "hatch", "projection_alignment",
                      "projection_check", "section_check", "linework_check", "annotation_check",
                      "geometry_check", "confirmation_gate"}:
            original_kind = kind
            item["kind"] = "deferred"
            item["severity"] = "warning"
            expected = {"deferred_check": original_kind, **expected}
            warnings.append(f"验收规则 {item.get('id', '')} 的 {original_kind} 尚未执行验证，已保留为待处理项。")
        elif kind == "text":
            expected.setdefault("content", expected.get("value", ""))
            item["kind"] = "text"
        elif kind not in {"entity_exists", "text", "dimension", "feature_geometry", "layer_exists", "view_exists", "projection_alignment", "deferred"}:
            original_kind = item["kind"]
            item["kind"] = "deferred"
            expected = {"deferred_check": original_kind, **expected}
            item["severity"] = "warning"
            warnings.append(f"验收规则 {item.get('id', '')} 的 {original_kind} 尚未实现，已标记为 deferred。")
        if item["kind"] == "dimension" and "value" not in expected:
            if "diameter" in expected:
                expected["value"] = expected["diameter"]
            elif "expected_value" in expected:
                expected["value"] = expected.pop("expected_value")
        if item["kind"] == "dimension" and "value" not in expected and "diameter" in expected:
            expected["value"] = expected["diameter"]
        item["expected"] = expected
        requirements.append(item)
    data["requirements"] = requirements
    if warnings:
        data.setdefault("presentation", {})["normalization_warnings"] = list(dict.fromkeys(warnings))
    return data


def _complete_plate_annotations(plan, include_title_block):
    projection = next((op for op in plan.operations if op.kind.casefold() == "plate_edge_view"), None)
    if projection is None:
        return plan
    views = {view.id: view for view in plan.views}
    top = views[projection.inputs["view"]]
    front = views[top.parent_view]
    presentation = plan.presentation
    if not any((front.name, top.name, presentation.get("title"), presentation.get("drawing_number"),
                presentation.get("technical_notes"))):
        return plan
    omitted = _as_list(presentation.get("omit_annotations"))
    source = next(feature for feature in plan.features if feature.id == projection.inputs["outline"])
    points = _closed_profile_points(source)
    left, right = min(point[0] for point in points), max(point[0] for point in points)
    bottom, upper = min(point[1] for point in points), max(point[1] for point in points)
    midpoint = (left + right) / 2
    offset = max(24, (right - left) * 0.1)
    existing = [*plan.operations, *plan.annotations]
    text_operations = [op for op in existing if op.kind.casefold() in _TEXT_KINDS]
    existing_ids = {item.id for item in [*plan.features, *plan.views, *existing]}
    existing_ids.update(output for op in existing for output in op.outputs)
    added = []

    def add(label, kind, view_id, **parameters):
        item_id = f"default_{label}"
        suffix = 2
        while item_id in existing_ids:
            item_id = f"default_{label}_{suffix}"
            suffix += 1
        existing_ids.add(item_id)
        added.append(PlanAnnotation(id=item_id, kind=kind, inputs={"view": view_id}, parameters=parameters))

    if "dimensions" not in omitted and front.scale == 1:
        def has_span(axis, low, high):
            for op in existing:
                kind = op.kind.casefold()
                if op.inputs.get("view") != front.id or kind not in _DIMENSION_KINDS:
                    continue
                dimension_kind = op.parameters.get("kind", kind.removesuffix("_dimension"))
                endpoints = op.parameters.get("points") or []
                if len(endpoints) < 2:
                    continue
                a, b = endpoints[:2]
                if not _finite_point(a) or not _finite_point(b):
                    continue
                if dimension_kind == "aligned" and a[1 - axis] != b[1 - axis]:
                    continue
                if dimension_kind == "rotated":
                    angle = op.parameters.get("rotation", 0)
                    if not _finite_point([angle, 0]) or not math.isclose(
                        (math.sin if axis == 0 else math.cos)(angle), 0, abs_tol=1e-9
                    ):
                        continue
                if dimension_kind in {"aligned", "rotated"} and sorted((a[axis], b[axis])) == [low, high]:
                    return True
            return False

        if right > left and not has_span(0, left, right):
            ends = [min((point for point in points if point[0] == x), key=lambda point: point[1])
                    for x in (left, right)]
            add("overall_width", "rotated_dimension", front.id, points=[*ends, [midpoint, bottom - offset]],
                rotation=0, layer="DIM")
        if upper > bottom and not has_span(1, bottom, upper):
            ends = [min((point for point in points if point[1] == y), key=lambda point: point[0])
                    for y in (bottom, upper)]
            add("overall_height", "rotated_dimension", front.id,
                points=[*ends, [left - offset, (bottom + upper) / 2]], rotation=math.pi / 2, layer="DIM")

    if "view_labels" not in omitted:
        labeled_views = _labeled_view_ids(text_operations, views)
        for view, y in ((front, bottom - offset - 14), (top, projection.parameters["thickness"] + 10)):
            if view.name and view.id not in labeled_views:
                add("caption", "view_label", view.id, content=view.name, insertion_point=[midpoint, y],
                    height=3.5, style="ENGINEER_CN")

    def has_text_role(kind, layers):
        return any(op.kind.casefold() == kind or str(op.parameters.get("layer", "")).upper() in layers
                   for op in text_operations)

    metadata_x, metadata_y = right + 20, upper
    if include_title_block and "title_block" not in omitted and not has_text_role("title_block", {"TITLE", "TITLE_BLOCK"}):
        title = presentation.get("title") or plan.output_title
        number = presentation.get("drawing_number")
        title_rows = [title, f"图号：{number.strip()}" if isinstance(number, str) and number.strip() else None]
        if any(isinstance(row, str) and row.strip() for row in title_rows):
            title_rows.append(f"单位：{plan.unit}")
            for row in title_rows:
                if isinstance(row, str) and row.strip():
                    add("title", "title_block", front.id, content=row.strip(), insertion_point=[metadata_x, metadata_y],
                        height=3.5, style="ENGINEER_CN")
                    metadata_y -= 9

    if "technical_notes" not in omitted and not has_text_role("technical_note", {"NOTE", "TECHNICAL_NOTE"}):
        for note in _as_list(presentation.get("technical_notes")):
            if isinstance(note, str) and note.strip():
                add("note", "technical_note", front.id, content=note.strip(),
                    insertion_point=[metadata_x, metadata_y - 5], height=3.5, style="ENGINEER_CN")
                metadata_y -= 9

    if not added:
        return plan
    return plan.model_copy(update={"annotations": [*plan.annotations, *added]})


def normalize_plan(geometry, plan=None, *, include_title_block=True):
    if plan is None:
        plan = legacy_to_plan(geometry)
    elif not isinstance(plan, CadPlanV2):
        plan = CadPlanV2.model_validate(normalize_plan_payload(plan))
        plan = _complete_plate_annotations(plan, include_title_block)
    return plan, compile_plan(plan)
