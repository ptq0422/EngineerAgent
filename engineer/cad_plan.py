"""Entry points for version 2 CAD plans and legacy geometry."""

from cad_plan_compile import compile_plan, complete_plate_annotations, resolve_view_layout
from cad_plan_contract import (
    MAX_PLAN_FEATURES, MAX_STAGE_ENTITIES, OPERATION_CONTRACTS, SUPPORTED_OPERATION_KINDS,
    VIEW_BOUND_OPERATION_KINDS, CadPlanV2, OperationContract, PlanAnnotation, PlanCoordinateSystem, require_executable_checks,
    PlanFeature, PlanOperation, PlanRequirement, PlanSection, PlanView, _TEXT_KIND_BY_ROLE,
)
from cad_plan_normalize import normalize_plan_payload
from cad_hosted_openings import expand_hosted_openings
from cad_geometry_checks import compiled_geometry
from cad_presentation import arrange_annotations, validate_geometry_relationships
from cad_relations import compile_relations
from cad_sheet import add_sheet_annotations

__all__ = [
    "MAX_PLAN_FEATURES", "MAX_STAGE_ENTITIES", "OPERATION_CONTRACTS", "SUPPORTED_OPERATION_KINDS",
    "VIEW_BOUND_OPERATION_KINDS", "CadPlanV2", "OperationContract", "PlanAnnotation", "PlanCoordinateSystem",
    "PlanFeature", "PlanOperation", "PlanRequirement", "PlanSection", "PlanView", "compile_plan",
    "legacy_to_plan", "normalize_plan", "normalize_plan_payload",
]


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
            geometry_data.update(scale=entity.get("scale", 1), angle=entity.get("angle", 0))
        for key in ("hatch_pattern", "line_style"):
            if entity.get(key):
                geometry_data[key] = entity[key]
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


def normalize_plan(geometry, plan=None, *, include_title_block=True, layout_annotations=False,
                   sheet=None, template_profile=None, sheet_area=None, sheet_layout=False):
    if plan is None:
        plan = legacy_to_plan(geometry)
    elif not isinstance(plan, CadPlanV2):
        plan = CadPlanV2.model_validate(normalize_plan_payload(plan))
        plan = complete_plate_annotations(plan, include_title_block and sheet is None)
    previous_annotations = len(plan.annotations)
    plan, fields = add_sheet_annotations(plan, sheet, template_profile, getattr(geometry, "output_title", None))
    execution_plan, hosted_outputs = expand_hosted_openings(plan)
    execution_plan = resolve_view_layout(execution_plan, sheet_area)
    plan = plan.model_copy(update={"views": execution_plan.views})
    compiled = compile_plan(execution_plan)
    compiled["title_fields"] = fields
    validate_geometry_relationships(execution_plan, compiled)
    compiled["requirements"].extend(compile_relations(execution_plan, compiled))
    if hosted_outputs:
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        compiled["requirements"].extend({"id": f"hosted:{group}", "kind": "generated_geometry",
            "view": view, "expected": {"entities": [{"id": key, "geometry": facts[key]} for key in outputs]},
            "severity": "error"}
            for group, (view, outputs) in hosted_outputs.items())
    require_executable_checks(compiled["requirements"])
    layout = plan.presentation.get("layout")
    if layout_annotations:
        views = [view for view in plan.views if view.kind != "sheet"]
        if layout == "manual":
            generated = {op.id for op in plan.annotations[previous_annotations:]}
            if generated:
                arrange_annotations(compiled, multiple_views=len(views) > 1, sheet_area=sheet_area,
                                    generated_only=generated)
        elif len(views) > 1:
            arrange_annotations(compiled, multiple_views=True, sheet_area=sheet_area)
        elif not plan.views or layout == "auto" or sheet is not None or sheet_layout or hosted_outputs:
            arrange_annotations(compiled, sheet_area=sheet_area, sheet_layout=sheet is not None or sheet_layout)
    return plan, compiled
