"""Entry points for version 2 CAD plans and legacy geometry."""

from cad_plan_compile import compile_plan, complete_plate_annotations
from cad_plan_contract import (
    MAX_PLAN_FEATURES, MAX_STAGE_ENTITIES, OPERATION_CONTRACTS, SUPPORTED_OPERATION_KINDS,
    VIEW_BOUND_OPERATION_KINDS, CadPlanV2, OperationContract, PlanAnnotation, PlanCoordinateSystem,
    PlanFeature, PlanOperation, PlanRequirement, PlanSection, PlanView, _TEXT_KIND_BY_ROLE,
)
from cad_plan_normalize import normalize_plan_payload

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


def normalize_plan(geometry, plan=None, *, include_title_block=True):
    if plan is None:
        plan = legacy_to_plan(geometry)
    elif not isinstance(plan, CadPlanV2):
        plan = CadPlanV2.model_validate(normalize_plan_payload(plan))
        plan = complete_plate_annotations(plan, include_title_block)
    return plan, compile_plan(plan)
