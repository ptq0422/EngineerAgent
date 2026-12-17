"""Entry points for version 2 CAD plans and legacy geometry."""

from copy import deepcopy

from cad_plan_compile import compile_plan, complete_plate_annotations, resolve_view_layout
from cad_plan_contract import (
    MAX_PLAN_FEATURES, MAX_STAGE_ENTITIES, OPERATION_CONTRACTS, SUPPORTED_OPERATION_KINDS,
    VIEW_BOUND_OPERATION_KINDS, CadPlanV2, OperationContract, PlanAnnotation, PlanCoordinateSystem, require_executable_checks,
    PlanFeature, PlanOperation, PlanRequirement, PlanSection, PlanView, _CIRCLE_FEATURE_KINDS, _POLYLINE_FEATURE_KINDS, _TEXT_KIND_BY_ROLE,
)
from cad_plan_normalize import normalize_plan_payload
from cad_hosted_openings import expand_hosted_openings
from cad_geometry_checks import compiled_geometry
from cad_presentation import annotated_view_footprints, arrange_annotations, sheet_fit_scale, validate_geometry_relationships
from cad_relations import compile_relations, evaluate_relation
from cad_sheet import add_sheet_annotations
from cad_point_links import resolve_point_links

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
        for key in ("layer", "hatch_pattern", "line_style"):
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
    axis_checks = []
    if plan is None:
        plan = legacy_to_plan(geometry)
    elif not isinstance(plan, CadPlanV2):
        plan = CadPlanV2.model_validate(normalize_plan_payload(plan, axis_checks=axis_checks))
        plan = complete_plate_annotations(plan, include_title_block and sheet is None)
    plan = resolve_point_links(plan)
    previous_annotations = len(plan.annotations)
    plan, fields = add_sheet_annotations(plan, sheet, template_profile, getattr(geometry, "output_title", None))
    execution_plan, hosted_outputs, hosted_requirements = expand_hosted_openings(plan)
    layout = plan.presentation.get("layout")
    movable = bool(sheet_area and layout != "manual" and all(
        v.coordinate_space == "view" and v.origin is None for v in execution_plan.views if v.kind != "sheet"))
    execution_plan = resolve_view_layout(execution_plan, None if movable and len(execution_plan.views) > 1 else sheet_area)
    auto_leaders = layout_annotations and layout != "manual" and (template_profile is None or movable)
    compiled = compile_plan(execution_plan, auto_leaders=auto_leaders)
    views = [view for view in execution_plan.views if view.kind != "sheet"]
    text_size = None
    if movable and views:
        footprints, text_size = annotated_view_footprints(compiled, views)
        reason = ''
        for below in (False, True):
            if below and not any(v.kind.casefold() in {"section", "partial_section"} for v in views):
                continue
            try:
                placed = resolve_view_layout(execution_plan, sheet_area, footprints=footprints or None,
                                             clearance=text_size * 2 if text_size else None, section_below=below)
                candidate = compile_plan(placed, auto_leaders=auto_leaders)
                preview = {**candidate, "calls": list(candidate["calls"]), "requirements": []}
                arrange_annotations(preview, multiple_views=len(views) > 1, sheet_area=sheet_area,
                                    text_size=text_size, allow_note_columns=False, fit_dimensions=True)
                execution_plan, compiled = placed, candidate
                break
            except ValueError as exc:
                reason = str(exc)
        else:
            raise ValueError(f"模板可用空间不足或布局不匹配，请更换图幅或调整视图。{reason}")
    elif (auto_leaders
            and len(views) > 1 and all(view.coordinate_space == "view" and view.origin is None for view in views)):
        footprints, text_size = annotated_view_footprints(compiled, views)
        if footprints:
            execution_plan = resolve_view_layout(execution_plan, footprints=footprints, clearance=text_size * 2)
            compiled = compile_plan(execution_plan, auto_leaders=True)
            if any(view.kind.casefold() in {"section", "partial_section"} and view.direction in (None, "section")
                   for view in views):
                alternate = resolve_view_layout(execution_plan, footprints=footprints,
                                                clearance=text_size * 2, section_below=True)
                candidate = compile_plan(alternate, auto_leaders=True)
                if sheet_fit_scale(candidate, text_size) < sheet_fit_scale(compiled, text_size) * 0.94:
                    execution_plan, compiled = alternate, candidate
    plan = plan.model_copy(update={"views": execution_plan.views})
    from cad_geometry_checks import _frame
    compiled["view_frames"] = {view.id: _frame(view) for view in plan.views}
    compiled["title_fields"] = fields
    validate_geometry_relationships(execution_plan, compiled)
    compiled["requirements"].extend(compile_relations(execution_plan, compiled, hosted_requirements))
    generated = {**hosted_outputs, **compiled["projected_outputs"]}
    # A pattern's editable members must survive the DWG round trip even without a size rule.
    features = {feature.id: feature for feature in execution_plan.features}
    for group, members in compiled["pattern_members"].items():
        if group in features and all(features[key].kind.casefold() in _CIRCLE_FEATURE_KINDS | _POLYLINE_FEATURE_KINDS
                                     for key in members):
            generated[f"pattern:{group}"] = (features[group].view, members)
    for feature in execution_plan.features:
        if feature.kind.casefold() in _POLYLINE_FEATURE_KINDS and feature.geometry.get("circular_reliefs"):
            circles = dict.fromkeys(item["circle"] for item in feature.geometry["circular_reliefs"])
            generated[f"relief:{feature.id}"] = (feature.view, [feature.id, *circles])
    # Verify the remaining design features per view, without duplicating derived groups.
    covered = {key for _, members in generated.values() for key in members}
    by_view = {}
    for output, view, (name, _) in zip(compiled["call_outputs"], compiled["call_views"], compiled["calls"]):
        if output in features and output not in covered and name in {"draw_circle", "draw_line", "draw_polyline"}:
            by_view.setdefault(view, []).append(output)
    for view, members in by_view.items():
        generated[f"design:{members[0]}"] = (view, members)
    if generated:
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        compiled["requirements"].extend({"id": check_id, "kind": "generated_geometry",
            "view": view, "expected": {"entities": [{"id": key, "geometry": deepcopy(facts[key])} for key in outputs]},
            "severity": "error"}
            for check_id, (view, outputs) in generated.items())
    if axis_checks:
        views = {f.id: f.view for f in plan.features}
        geometry_facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        for rule in axis_checks:
            view = rule["view"] = views[rule["target"]]
            rule["expected"]["scale"] = compiled["view_frames"].get(view, {}).get("scale", 1)
            passed, detail = evaluate_relation(rule, geometry_facts)
            if not passed:
                raise ValueError(f"{rule['id']} 编译定位不符，{detail}")
            compiled["requirements"].append(rule)
    require_executable_checks(compiled["requirements"])
    if layout_annotations:
        auto_sheet = (template_profile is None and not sheet_area) or movable
        if layout == "manual":
            generated = {op.id for op in plan.annotations[previous_annotations:]}
            if generated:
                arrange_annotations(compiled, multiple_views=len(views) > 1, sheet_area=sheet_area,
                                    generated_only=generated)
        elif len(views) > 1:
            arrange_annotations(compiled, multiple_views=True, sheet_area=sheet_area, text_size=text_size,
                                repair_saved_dimensions=auto_sheet, allow_note_columns=auto_sheet,
                                fit_dimensions=movable)
        elif auto_sheet or not plan.views or layout == "auto" or sheet is not None or sheet_layout or hosted_outputs:
            arrange_annotations(compiled, sheet_area=sheet_area, sheet_layout=sheet is not None or sheet_layout,
                                repair_saved_dimensions=auto_sheet, allow_note_columns=auto_sheet,
                                text_size=text_size, fit_dimensions=movable)
    return plan, compiled
