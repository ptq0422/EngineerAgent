"""Check the physical meaning of parameter bindings after CAD normalization."""
import math

from cad_geometry_checks import profile_extrema, rectangular_plate
from cad_plan_contract import pattern_members
from cad_relations import TOLERANCE
from engineering_parameters import binding_paths, binding_target


def parameter_constraints(plan):
    """Keep the cell and converted value together, including older saved plans."""
    constraints = {}
    for fact in plan.get("drawingParameters", []):
        origins = [" · ".join(filter(None, (item.get("path"), item.get("location"))))
                   + ("!" + item["cell"] if item.get("cell") else "")
                   for item in fact.get("evidence", [])]
        source = "、".join(filter(None, origins)) or "资料参数"
        if fact.get("origin") in {"confirmed", "design", "derived", "relation"}:
            source = f"{fact['originLabel']} · {source}"
        for binding in fact.get("bindings", []):
            constraints[binding["path"]] = {**binding, "label": fact.get("label") or fact["id"],
                                             "origin": "document", "source": source}
    for path, name in binding_paths(plan.get("geometry", {}).get("parameter_bindings") or {}).items():
        if path.startswith(("entities.", "edits.", "additions.")):
            continue
        constraints.setdefault(path, {"path": path, "label": name, "origin": "shared", "source": "共享参数"})
    return list(constraints.values())


def _get(item, field):
    for part in field.split("."):
        item = item[int(part)] if isinstance(item, (tuple, list)) else item[part]
    return item


def _measure(item, field):
    if not field.startswith("geometry."):
        return _get(item, field)
    geometry = item["geometry"]
    name = field.removeprefix("geometry.")
    if name == "diameter":
        return 2 * geometry["radius"]
    if name == "radius" and geometry.get("points") and geometry.get("closed"):
        # Normalization replaces the rectangle's corner radius with tangent arcs.
        plate = rectangular_plate(geometry["points"], geometry.get("bulges"))
        if plate is None:
            raise ValueError("无法从轮廓确认矩形圆角半径")
        return plate[-1]
    # A normalized rectangle can retain its input width even after a vertex edit.
    if geometry.get("points") and geometry.get("closed") and name in {"width", "height", "origin.0", "origin.1"}:
        axis = int(name in {"height", "origin.1"})
        points = profile_extrema({**geometry, "vertices": geometry["points"]})
        values = [point[axis] for point in points]
        return min(values) if name.startswith("origin.") else max(values) - min(values)
    return _get(geometry, name)


def _resolve(index, groups, path, pinned):
    section, key, field = binding_target(path)
    members = groups.get(key) if section == "features" else None
    if not members:
        return [key], field
    if field.startswith("geometry.centers."):
        _, _, position, axis = field.split(".")
        return [members[int(position)]], "geometry.center." + axis
    if field.startswith("geometry.grid."):
        _, _, direction, position = field.split(".")
        axis = "xy".index(direction)
        first = index[section][members[0]]["geometry"]
        field = ("geometry.center." if "center" in first else "geometry.origin.") + str(axis)
        # Once rows move, equal coordinates no longer identify the original members.
        if pinned:
            if not set(pinned) <= set(members):
                raise ValueError("阵列成员已变化")
            return pinned, field
        coords = {k: _measure(index[section][k], field) for k in members}
        selected = list(dict.fromkeys(coords.values()))[int(position)]
        return [k for k, value in coords.items() if value == selected], field
    return members, field


def _index(plan):
    return {key: {row.get("id"): row for row in plan.get(key, [])}
            for key in ("features", "annotations", "operations", "requirements", "hole_patterns")}


def _explicit_angles(model):
    for section in ("operations", "annotations"):
        for op in model.get(section, []):
            if op.get("kind") != "angular_dimension":
                continue
            points = op.get("parameters", {}).get("points")
            if not isinstance(points, list) or len(points) != 4:
                continue
            center, a, b, arc = points
            if not all(isinstance(p, (list, tuple)) and len(p) >= 2
                       and all(type(n) in (int, float) for n in p[:2]) for p in points):
                continue
            if any(p[:2] == center[:2] for p in (a, b, arc)):
                continue
            start, end, marker = [math.atan2(p[1]-center[1], p[0]-center[0]) for p in (a, b, arc)]
            span = (end - start) % math.tau
            yield math.degrees(span if (marker - start) % math.tau <= span else math.tau - span)


def _check_unbound_angles(original, revised):
    # Numerical coincidence is not a binding. Flag loss of the final matching
    # measurement for review, without assigning an object or moving its rays.
    for fact in original.get("drawingParameters", []):
        if (fact.get("bindings") or fact.get("unit") != "deg" or fact.get("status") != "resolved"
                or type(fact.get("value")) not in (int, float)):
            continue
        source = next((e for e in fact.get("evidence", []) if e.get("method") == "excel_cell"
                       and e.get("qualifier") == "exact"), None)
        if not source:
            continue
        def matches(model):
            return any(math.isclose(a, fact["value"], abs_tol=TOLERANCE) for a in _explicit_angles(model))
        if matches(original.get("planV2", {})) and not matches(revised):
            raise ValueError(f"{source.get('location')}!{source.get('cell')} 的 {fact['value']:g}° 未绑定，"
                             "修订后找不到相符的角度标注，请核对来源并重新规划。")


def check_parameter_revision(original, revised):
    """Check expanded members against the recorded value, or the shared parameter's original value."""
    _check_unbound_angles(original, revised)
    constraints = parameter_constraints(original)
    if not constraints:
        return {}
    before = original["planV2"]
    old, new = _index(before), _index(revised)
    groups = pattern_members(before["features"])
    new_groups = pattern_members(revised["features"])
    targets = {}
    for constraint in constraints:
        path = constraint["path"]
        context = f"{constraint['label']}（{constraint['source']}，{path}）"
        try:
            section, _, _ = binding_target(path)
            pinned = original.get("parameterTargets", {}).get(path)
            keys, field = _resolve(old, groups, path, pinned)
            if (pinned and keys != pinned) or _resolve(new, new_groups, path, keys) != (keys, field):
                raise ValueError("绑定对象已改变")
            targets[path] = list(keys)
            for key in keys:
                previous = old[section][key]
                current = new[section][key]
                values = [_measure(item, field) for item in (previous, current)]
                expected = constraint.get("value", values[0])
                unit = constraint.get("unit", before["unit"])
                if section == "requirements":
                    unit = previous["expected"].get("unit", unit)
                    if unit != current["expected"].get("unit", constraint.get("unit", revised["unit"])):
                        raise ValueError("验收单位已改变")
                if any(type(v) not in (int, float) or not math.isfinite(v) for v in [expected, *values]):
                    raise ValueError("缺少有效数值")
                for item, value in zip((previous, current), values):
                    if not math.isclose(value, expected, abs_tol=TOLERANCE, rel_tol=0):
                        raise ValueError(f"{key} 要求 {expected:g} {unit}，实际 {value:g} {unit}")
                    if field in {"geometry.width", "geometry.height"} and field.removeprefix("geometry.") in item["geometry"]:
                        if not math.isclose(_get(item, field), expected, abs_tol=TOLERANCE, rel_tol=0):
                            raise ValueError(f"{key} 的参数与轮廓不一致")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"修订与参数绑定冲突：{context}。{exc}。请核对参数来源后再修订。") from exc
    return targets


def check_shared_snapshot(task, snapshot):
    """An unrelated change in the shared table need not invalidate an existing binding."""
    old = {row["name"]: row for row in task.get("parameters", [])}
    new = {row["name"]: row for row in snapshot["rows"]}
    for constraint in parameter_constraints(task["plan"]):
        if constraint["origin"] != "shared":
            continue
        name = constraint["label"]
        if name not in old or name not in new or any(
                old[name].get(key) != new[name].get(key) for key in ("unit", "value")):
            raise ValueError(f"共享参数 {name} 已变更或缺失，请先按最新参数重新核对来源图纸。")


def guard_handle_edits(task, edits):
    """Keep edits of known, constrained geometry on the checked revision path."""
    if not task or not task["plan"].get("planV2"):
        return
    plan = task["plan"]
    if not parameter_constraints(plan) and not any(
            (rule.get("id") or "").startswith("source_acceptance:") for rule in plan.get("requirements", [])):
        return
    handles = dict(task["result"].get("geometryHandles") or [])
    tracked = {str(handle).upper() for handle in handles.values()}
    for edit in edits:
        if edit.operation in {"radius", "move", "line_endpoints", "polyline_vertices", "dimension_witnesses"}:
            if not tracked or edit.handle.upper() in tracked:
                raise ValueError(f"图元 #{edit.handle} 涉及带资料约束的计划，请通过关联修订工具重新核对参数和验收。")
