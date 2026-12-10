"""Feature relationships evaluated on both the compiled plan and DWG geometry."""

from collections import defaultdict
import math

from cad_geometry_checks import (
    DECLARED_RELATIONS, FEATURE_ENTITY_TYPES, LINEAR_AXES, anchor_point, arc_parameters, compiled_geometry,
    linear_distance, obround_profile, parse_anchor, profile_extrema,
)
from cad_plan_contract import _reference_list
from engineering_parameters import FACTORS, source_unit

TOLERANCE = 1e-6
FEATURE_SIGNATURES = {"line": {"start", "end"}, "polyline": {"vertices"}, "circle": {"center", "radius"}}


def _edge_clearance(point, first, second):
    dx, dy = second[0] - first[0], second[1] - first[1]
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return math.dist(point, first)
    fraction = ((point[0] - first[0]) * dx + (point[1] - first[1]) * dy) / length_squared
    fraction = max(0, min(1, fraction))
    return math.dist(point, (first[0] + dx * fraction, first[1] + dy * fraction))


def _arc_crossings(first, second, bulge, x, y):
    cx, cy, radius, start, sweep = arc_parameters(first, second, bulge)
    if not radius:
        return math.dist((x, y), first), 0
    sign = 1 if sweep > 0 else -1
    length = abs(sweep)
    radial = (sign * (math.atan2(y - cy, x - cx) - start)) % math.tau
    distance = (abs(math.hypot(x - cx, y - cy) - radius) if radial <= length + 1e-12
                else min(math.dist((x, y), first), math.dist((x, y), second)))
    # Split at horizontal tangents so each piece crosses the ray at most once.
    extrema = [(sign * (angle - start)) % math.tau for angle in (-math.pi / 2, math.pi / 2)]
    cuts = [0, *sorted(cut for cut in extrema if 1e-12 < cut < length - 1e-12), length]
    heights = [first[1], *[cy + radius * math.sin(start + sign * cut) for cut in cuts[1:-1]], second[1]]
    crossings = 0
    for index, (low, high) in enumerate(zip(heights, heights[1:])):
        if (low > y) != (high > y):
            half = math.sqrt(max(0, radius * radius - (y - cy) ** 2))
            side = math.cos(start + sign * (cuts[index] + cuts[index + 1]) / 2)
            crossings += cx + math.copysign(half, side) > x
    return distance, crossings


def _circle_fits(circle, boundary):
    center = circle["center"]
    if "radius" in boundary:
        return math.dist(center, boundary["center"]) + circle["radius"] <= boundary["radius"] + TOLERANCE
    x, y = center
    vertices = boundary["vertices"]
    bulges = boundary.get("bulges") or [0] * len(vertices)
    crossings = 0
    clearance = math.inf
    for first, second, bulge in zip(vertices, vertices[1:] + vertices[:1], bulges):
        if abs(bulge) * math.dist(first, second) > TOLERANCE:
            distance, count = _arc_crossings(first, second, bulge, x, y)
            crossings += count
        else:
            distance = _edge_clearance(center, first, second)
            if (first[1] > y) != (second[1] > y):
                crossings += first[0] + (second[0] - first[0]) * (y - first[1]) / (second[1] - first[1]) > x
        clearance = min(clearance, distance)
    return crossings % 2 == 1 and clearance + TOLERANCE >= circle["radius"]


def _pitch_values(circles, axis):
    positions = []
    for coordinate in sorted(circle["center"][axis] for circle in circles):
        if not positions or coordinate - positions[-1] > TOLERANCE:
            positions.append(coordinate)
    return [right - left for left, right in zip(positions, positions[1:])]


def evaluate_relation(rule, facts):
    expected = rule["expected"]
    if rule["kind"] == "generated_geometry":
        different = []
        for item in expected["entities"]:
            key, shape = item["id"], item["geometry"]
            actual = facts.get(key, {})
            layer_matches = str(actual.get("layer")).casefold() == str(shape.get("layer")).casefold()
            if "vertices" in shape:
                vertices = actual.get("vertices", [])
                bulges = actual.get("bulges", [])[:len(shape["bulges"])]
                matches = (len(vertices) == len(shape["vertices"]) and actual.get("closed") == shape["closed"]
                           and all(math.dist(a, b) <= TOLERANCE for a, b in zip(vertices, shape["vertices"]))
                           and len(bulges) == len(shape["bulges"])
                           and all(abs(a - b) <= TOLERANCE for a, b in zip(bulges, shape["bulges"])))
            else:
                matches = all(field in actual and math.dist(actual[field], shape[field]) <= TOLERANCE
                              for field in ("start", "end"))
            if not matches or not layer_matches:
                different.append(key)
        return not different, (f"图元不符合几何定义：{', '.join(different)}" if different
                               else f"已核对 {len(expected['entities'])} 个关联图元")
    if rule["kind"] == "obround_revision":
        actual = obround_profile(facts.get(rule["target"], {}))
        if actual is None:
            return False, f"缺少闭合圆头槽 {rule['target']}。"
        passed = (actual["axis"] == expected["axis"]
                  and math.dist(actual["center"], expected["center"]) <= TOLERANCE
                  and all(math.isclose(actual[key], expected[key], rel_tol=0, abs_tol=TOLERANCE) for key in ("length", "width")))
        return passed, (f"槽长 {actual['length']:g} × 槽宽 {actual['width']:g} {expected['unit']}，"
                        f"槽心 [{actual['center'][0]:g}, {actual['center'][1]:g}]")
    if rule["kind"] in {"feature_presence_relation", "feature_count"}:
        entity_type = expected["entity_type"]
        signature = FEATURE_SIGNATURES[entity_type]
        if "members" in expected:
            actual = sum(signature <= facts.get(key, {}).keys() for key in expected["members"])
            return actual == expected["count"] == len(expected["members"]), f"要求 {expected['count']} 个 {entity_type}，实测 {actual} 个"
        passed = signature <= facts.get(rule["target"], {}).keys()
        return passed, f"已核对 {rule['target']}（{entity_type}）" if passed else f"缺少 {rule['target']} 的 {entity_type} 几何"

    if rule["kind"] in {"feature_diameter", "feature_dimension"}:
        target = facts.get(rule["target"], {})
        if "radius" in target:
            actual = 2 * target["radius"]
        elif rule["kind"] == "feature_dimension":
            points = [target["start"], target["end"]] if "start" in target else profile_extrema(target)
            if not points:
                return False, f"缺少可测量的轮廓或线段 {rule['target']}。"
            axis = "xy".index(expected["axis"])
            span = [point[axis] for point in points]
            actual = max(span) - min(span)
        else:
            return False, f"缺少圆 {rule['target']} 的实测直径。"
        actual /= expected["view_scale"]
        value = expected["value"]
        passed = math.isclose(actual, value, rel_tol=0, abs_tol=expected["tolerance"])
        return passed, f"要求 {value:g}，实测 {actual:g} {expected['unit']}"

    if rule["kind"] == "linear_dimension_relation":
        try:
            first, second = (anchor_point(anchor, facts) for anchor in expected["anchors"])
        except ValueError as exc:
            return False, str(exc)
        dimension = facts.get(rule["target"], {})
        witnesses = dimension.get("witnesses", [])
        if len(witnesses) != 2:
            return False, f"缺少原生线性尺寸 {rule['target']} 的测量点"
        if not any(all(math.dist(point, anchor) <= TOLERANCE for point, anchor in zip(order, (first, second)))
                   for order in (witnesses, witnesses[::-1])):
            return False, f"尺寸 {rule['target']} 的测量点没有落在 {'、'.join(expected['anchors'])} 上"
        axis = expected["axis"]
        if dimension.get("axis") != axis:
            return False, f"尺寸 {rule['target']} 的测量方向应为 {axis}"
        actual = dimension["measurement"]
        target = expected.get("value", linear_distance(first, second, axis))
        passed = math.isclose(actual, target, rel_tol=0, abs_tol=TOLERANCE)
        return passed, f"要求 {target:g}，实测 {actual:g} {expected.get('unit', '')}".rstrip()

    if rule["kind"] == "diameter_relation":
        circle = facts.get(expected["circle"], {})
        dimension = facts.get(rule["target"], {})
        if "radius" not in circle or "measurement" not in dimension:
            return False, f"缺少圆 {expected['circle']} 或尺寸 {rule['target']} 的实测数据"
        diameter, measurement = circle["radius"] * 2, dimension["measurement"]
        detail = f"圆直径 {diameter:g}，标注实测 {measurement:g}"
        if not math.isclose(diameter, measurement, rel_tol=0, abs_tol=TOLERANCE):
            return False, detail
        points = dimension.get("witnesses", [])
        if len(points) != 2 or any(abs(math.dist(point, circle["center"]) - circle["radius"]) > TOLERANCE for point in points):
            return False, f"尺寸 {rule['target']} 的测量点未落在关联圆 {expected['circle']} 上"
        return True, detail

    outline = facts.get(expected["outline"], {})
    vertices, bulges = outline.get("vertices", ()), outline.get("bulges") or ()
    polygon = (outline.get("closed", True) and (len(vertices) >= 3 or (len(vertices) == 2 and any(bulges)))
               and (not bulges or len(bulges) == len(vertices)))
    if not polygon and not {"radius", "center"} <= outline.keys():
        return False, f"缺少闭合轮廓 {expected['outline']}"
    count = expected.get("count")
    if count is not None and len(expected["holes"]) != count:
        return False, f"要求 {count} 个圆孔，计划声明 {len(expected['holes'])} 个"
    circles = []
    for output in expected["holes"]:
        circle = facts.get(output, {})
        if "radius" not in circle or "center" not in circle:
            return False, f"缺少圆孔 {output} 的实测数据"
        if not _circle_fits(circle, outline):
            return False, f"圆孔 {output} 的完整孔边未落在轮廓 {expected['outline']} 内"
        circles.append(circle)
    for axis, key in enumerate(("pitch_x", "pitch_y")):
        pitch = expected.get(key)
        if pitch is not None:
            values = _pitch_values(circles, axis)
            if not values or any(abs(value - pitch) > TOLERANCE for value in values):
                actual = "、".join(f"{value:g}" for value in values) or "无间距"
                return False, f"{key[-1].upper()} 向孔距要求 {pitch:g}，实际 {actual}"
    return True, f"已核对 {len(circles)} 个孔的围合及已声明的孔距"


RELATION_KINDS = {"diameter_relation", "hole_pattern_relation", "obround_revision", "generated_geometry"} | DECLARED_RELATIONS


def _plan_length(value, source, unit, *, allow_zero=False):
    if (source not in FACTORS or type(value) not in (float, int) or not math.isfinite(value)
            or value < 0 or (value == 0 and not allow_zero)):
        raise ValueError("尺寸验收需要有效的长度数值和单位。")
    converted = value * FACTORS[source] / FACTORS[unit]
    if not math.isfinite(converted):
        raise ValueError("换算后的数值超出表示范围。")
    return converted


def bind_reference_rule(rule, owners, views, unit):
    expected = dict(rule["expected"])
    target, kind = rule["target"], rule["kind"]
    if target not in owners:
        raise ValueError(f"缺少对象 {target}。")
    owner = owners[target]
    view_id = rule.get("view") or owner
    if view_id != owner:
        raise ValueError(f"对象 {target} 不在视图 {view_id} 中。")
    if kind == "feature_presence_relation":
        if expected.get("entity_type") not in FEATURE_ENTITY_TYPES:
            raise ValueError("必画图元需要 entity_type（line、polyline 或 circle）。")
    elif kind in {"feature_diameter", "feature_dimension"}:
        if kind == "feature_dimension" and expected.get("axis") not in ("x", "y"):
            raise ValueError("外廓尺寸验收需要 axis（x 或 y）。")
        source = source_unit(expected.get("unit", unit))
        expected["value"] = _plan_length(expected.get("value", expected.get("diameter")), source, unit)
        expected["tolerance"] = (_plan_length(expected["tolerance"], source, unit, allow_zero=True)
                                 if "tolerance" in expected else TOLERANCE)
        expected["unit"] = unit
        expected["view_scale"] = views[view_id].scale if view_id else 1
    else:
        anchors = expected.get("anchors")
        if not isinstance(anchors, list) or len(anchors) != 2 or expected.get("axis") not in LINEAR_AXES:
            raise ValueError("线性尺寸验收需要两个 anchors 和 axis（x、y 或 aligned）。")
        for anchor in anchors:
            ref, _ = parse_anchor(anchor)
            if ref not in owners or owners[ref] != view_id:
                raise ValueError(f"视图 {view_id} 缺少对象 {ref}，测量点为 {anchor}。")
        if view_id and views[view_id].scale != 1:
            raise ValueError("关联尺寸验收需要 1:1 模型视图。")
        if "value" in expected:
            source = source_unit(expected.get("unit", unit))
            expected["value"] = _plan_length(expected["value"], source, unit)
        expected["unit"] = unit
    return {**rule, "view": view_id, "expected": expected}


def compile_relations(plan, compiled):
    calls = compiled["calls"]
    outputs = compiled["call_outputs"]
    owners = dict(zip(outputs, compiled["call_views"]))
    facts = compiled_geometry(calls, outputs)
    circles_by_view = defaultdict(list)
    for output, fact in facts.items():
        if "radius" in fact:
            circles_by_view[owners[output]].append(output)
    views = {view.id: view for view in plan.views}
    dimensions = {op.outputs[0] if op.outputs else op.id: op for op in [*plan.operations, *plan.annotations]
                  if op.kind.casefold() == "anchored_dimension"}
    groups = defaultdict(list)
    for feature in plan.features:
        group = feature.properties.get("pattern")
        if isinstance(group, str) and group and feature.id in facts:
            groups[group].append(feature.id)
    rules = []
    for item in plan.requirements:
        if item.kind in DECLARED_RELATIONS:
            try:
                rule = item.model_dump(mode="json")
                expected = rule["expected"]
                if item.kind == "linear_dimension_relation" and facts.get(item.target, {}).get("axis") not in LINEAR_AXES:
                    view_id = item.view or owners.get(item.target)
                    dimension_ids = [key for key, fact in facts.items() if fact.get("axis") in LINEAR_AXES and owners[key] == view_id]
                    available = "、".join(dimension_ids[:12]) or "当前视图尚无线性标注"
                    raise ValueError(f"target {item.target} 必须填写原生线性尺寸的输出 ID。可用尺寸：{available}。"
                                     "轮廓和孔放在 expected.anchors 中。用 anchored_dimension 可同步生成标注和验收。")
                if item.kind == "linear_dimension_relation" and (dimension := dimensions.get(item.target)):
                    expected.setdefault("anchors", dimension.inputs["anchors"])
                    expected.setdefault("axis", facts[item.target]["axis"])
                if item.kind == "feature_count" or (item.kind == "feature_presence_relation" and item.target in groups):
                    members = groups.get(item.target) or ([item.target] if item.target in facts else [])
                    if not members:
                        raise ValueError(f"缺少可计数的对象或阵列 {item.target}。")
                    view_id = item.view or owners[members[0]]
                    if any(owners[key] != view_id for key in members):
                        raise ValueError(f"阵列 {item.target} 必须属于同一视图。")
                    types = [kind for kind, signature in FEATURE_SIGNATURES.items()
                             if all(signature <= facts[key].keys() for key in members)]
                    entity_type = expected.get("entity_type") or (types[0] if len(types) == 1 else None)
                    count = expected.get("count", len(members) if item.kind == "feature_presence_relation" else None)
                    if entity_type not in FEATURE_SIGNATURES or type(count) is not int or count <= 0:
                        raise ValueError("阵列验收需要有效的图元类型和正整数数量。")
                    rules.append({**rule, "view": view_id, "expected": {"entity_type": entity_type, "count": count, "members": members}})
                else:
                    rules.append(bind_reference_rule(rule, owners, views, plan.unit))
            except ValueError as exc:
                raise ValueError(f"验收规则 {item.id}：{exc}") from exc
    associated = {}
    for operation in [*plan.operations, *plan.annotations]:
        kind = operation.kind.casefold()
        if kind == "hole_diameter_dimension":
            target = operation.outputs[0] if operation.outputs else operation.id
            associated[target] = _reference_list(operation.inputs["feature_refs"])[0]
        elif kind == "anchored_dimension":
            target = operation.outputs[0] if operation.outputs else operation.id
            rules.append({"id": f"anchors:{target}", "kind": "linear_dimension_relation", "target": target,
                          "view": owners[target], "expected": {"anchors": operation.inputs["anchors"],
                                                                 "axis": facts[target]["axis"], "unit": plan.unit},
                          "severity": "error"})

    for output, (tool, args) in zip(outputs, calls):
        if tool != "dimension_create" or args["kind"] != "diametric":
            continue
        circle = associated.get(output)
        if circle is not None and owners.get(circle) != owners[output]:
            raise ValueError(f"尺寸 {output} 与关联圆 {circle} 必须在同一视图。")
        if circle is None:
            first, second = args["points"]
            midpoint = tuple((a + b) / 2 for a, b in zip(first, second))
            candidates = [key for key in circles_by_view[owners[output]]
                          if math.dist(midpoint, facts[key]["center"]) <= TOLERANCE]
            circle = candidates[0] if len(candidates) == 1 else None
        if circle:
            rules.append({"id": f"diameter:{output}", "kind": "diameter_relation", "target": output,
                          "view": owners[output], "expected": {"circle": circle}, "severity": "error"})

    members = defaultdict(list)
    for feature in plan.features:
        pattern = feature.properties.get("pattern")
        if isinstance(pattern, str) and feature.id in facts and "radius" in facts[feature.id]:
            members[pattern].append(feature.id)
    pattern_ids = set()
    for pattern in plan.hole_patterns:
        if pattern.id in pattern_ids:
            raise ValueError(f"孔阵列验收 ID 重复：{pattern.id}。")
        pattern_ids.add(pattern.id)
        holes = [member for key in pattern.holes for member in members.get(key, [key])]
        view_id = owners.get(pattern.outline)
        if len(set(holes)) != len(holes) or any(key not in owners or owners[key] != view_id for key in holes):
            raise ValueError(f"孔阵列 {pattern.id} 必须引用同一视图内不同的圆孔和轮廓。")
        view = views.get(view_id)
        scale = view.scale if view else 1
        expected = {"outline": pattern.outline, "holes": holes}
        if pattern.count is not None:
            expected["count"] = pattern.count
        for field in ("pitch_x", "pitch_y"):
            if (pitch := getattr(pattern, field)) is not None:
                expected[field] = pitch * scale
        rules.append({"id": f"hole_pattern:{pattern.id}", "kind": "hole_pattern_relation", "target": pattern.outline,
                      "view": view_id, "expected": expected, "severity": "error"})
    errors = []
    for rule in rules:
        passed, detail = evaluate_relation(rule, facts)
        if not passed and rule["severity"] == "error":
            suffix = "。直径标注可用 hole_diameter_dimension 引用该圆" if rule["kind"] == "diameter_relation" else ""
            errors.append(f"{rule['view'] or '全图'} · {rule['id']}：{detail}{suffix}")
    if errors:
        raise ValueError("几何关系验收未通过：\n" + "\n".join(errors))
    return rules


def relation_outputs(rule):
    expected = rule["expected"]
    if rule["kind"] == "generated_geometry":
        return [item["id"] for item in expected["entities"]]
    if rule["kind"] in {"obround_revision", "feature_diameter", "feature_dimension"}:
        return [rule["target"]]
    if rule["kind"] == "diameter_relation":
        return [rule["target"], expected["circle"]]
    if rule["kind"] == "linear_dimension_relation":
        return [rule["target"], *(parse_anchor(anchor)[0] for anchor in expected["anchors"])]
    if rule["kind"] in {"feature_presence_relation", "feature_count"}:
        return expected.get("members", [rule["target"]])
    return [expected["outline"], *expected["holes"]]
