"""Build an installed face view locally from a confirmed part plan."""

from cad_geometry_checks import parse_anchor
from cad_plan_contract import CadPlanV2, _CIRCLE_FEATURE_KINDS, _finite_point, _reference_list


def mounting_patterns(source):
    features = {feature["id"]: feature for feature in source.get("features", [])}
    groups = {}
    for feature in features.values():
        group = feature.get("properties", {}).get("pattern")
        if isinstance(group, str):
            groups.setdefault(group, []).append(feature)
    result = {}
    for pattern in source.get("hole_patterns", []):
        outline = features.get(pattern["outline"])
        if not outline or not outline.get("view"):
            continue
        holes = [feature for key in pattern["holes"] for feature in groups.get(key, [features.get(key)])]
        if holes and all(hole and hole["kind"].casefold() in _CIRCLE_FEATURE_KINDS
                         and hole.get("view") == outline["view"] for hole in holes):
            result[pattern["id"]] = (pattern, outline["view"], [hole["id"] for hole in holes])
    return result


def installed_face_plan(source, pattern_id, component_id, diameter):
    if not _finite_point([diameter, 0]) or diameter <= 0:
        raise ValueError("安装孔径需要正数，单位沿用来源零件图。")
    patterns = mounting_patterns(source)
    if pattern_id not in patterns:
        raise ValueError("请选择任务单提供的来源安装孔组。")
    pattern, view_id, holes = patterns[pattern_id]
    part = CadPlanV2.model_validate(source)
    view = next((view for view in part.views if view.id == view_id), None)
    if not view or view.coordinate_space != "view":
        raise ValueError("来源孔组需要有可复用的局部视图。")
    features = [feature.model_dump(mode="json") for feature in part.features
                if feature.view == view_id and feature.kind != "block"]
    ids = {feature["id"] for feature in features}
    for feature in features:
        if feature["id"] in holes:
            feature["geometry"]["radius"] = diameter / 2
    operations = []
    for operation in [*part.operations, *part.annotations]:
        if operation.view_id != view_id or operation.kind not in {"anchored_dimension", "hole_diameter_dimension", "centerline", "view_label"}:
            continue
        refs = [*_reference_list(operation.inputs.get("feature_refs")),
                *(parse_anchor(ref)[0] for ref in operation.inputs.get("anchors", []))]
        if all(ref in ids for ref in refs):
            operations.append({**operation.model_dump(mode="json"), "depends_on": []})
    used_ids = ids | {view_id, *(operation["id"] for operation in operations),
                     *(output for operation in operations for output in operation["outputs"])}
    hardware_id = "catalog_hardware"
    while hardware_id in used_ids or any(f"{hardware_id}.{i}" in used_ids for i in range(1, len(holes) + 1)):
        hardware_id += "_assembly"
    operations.append({"id": hardware_id, "kind": "component_insert", "inputs": {"anchors": [f"{hole}:center" for hole in holes]},
                       "parameters": {"component_id": component_id}})
    if not any(op["kind"] == "hole_diameter_dimension" and op["inputs"].get("feature_refs", [None])[0] in holes for op in operations):
        operations.append({"id": f"{hardware_id}.hole_diameter", "kind": "hole_diameter_dimension",
                           "inputs": {"feature_refs": [holes[0]]}})
    requirements = [{"id": f"mount_diameter:{hole}", "kind": "feature_diameter", "target": hole,
                     "expected": {"value": diameter}} for hole in holes]
    return {"unit": part.unit, "views": [{**view.model_dump(mode="json"), "origin": [0, 0], "scale": 1, "parent_view": None}],
            "features": features, "operations": operations, "hole_patterns": [pattern], "requirements": requirements}
