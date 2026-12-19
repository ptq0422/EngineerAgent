"""Feature relationships evaluated on both the compiled plan and DWG geometry."""

from collections import defaultdict
import math

from cad_geometry_checks import (
    DECLARED_RELATIONS, LINEAR_AXES, anchor_point, arc_parameters, compiled_geometry, diameter_witnesses_match,
    linear_distance, obround_profile, parse_anchor, profile_extrema, _frame, _local,
)
from cad_plan_contract import _reference_list, pattern_members
from cad_spatial_relations import SPATIAL_RULES, bind_spatial_rule, evaluate_spatial, spatial_outputs
from engineering_parameters import FACTORS, source_unit

TOLERANCE = 1e-6
FEATURE_SIGNATURES = {"line": {"start", "end"}, "polyline": {"vertices"}, "circle": {"center", "radius"},
                      "block": {"insertion_point"}}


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


def profile_clearance(point, boundary):
    x, y = point
    vertices = boundary["vertices"]
    bulges = boundary.get("bulges") or [0] * len(vertices)
    crossings = 0
    clearance = math.inf
    for first, second, bulge in zip(vertices, vertices[1:] + vertices[:1], bulges):
        if abs(bulge) * math.dist(first, second) > TOLERANCE:
            distance, count = _arc_crossings(first, second, bulge, x, y)
            crossings += count
        else:
            distance = _edge_clearance(point, first, second)
            if (first[1] > y) != (second[1] > y):
                crossings += first[0] + (second[0] - first[0]) * (y - first[1]) / (second[1] - first[1]) > x
        clearance = min(clearance, distance)
    return bool(crossings % 2), clearance


def _circle_fits(circle, boundary):
    if "radius" in boundary:
        return math.dist(circle["center"], boundary["center"]) + circle["radius"] <= boundary["radius"] + TOLERANCE
    inside, clearance = profile_clearance(circle["center"], boundary)
    return inside and clearance + TOLERANCE >= circle["radius"]


def circle_overlaps_opening(circle, opening):
    if "radius" in opening:
        return (math.dist(circle["center"], opening["center"])
                < circle["radius"] + opening["radius"] - TOLERANCE)
    if opening.get("closed") and opening.get("vertices"):
        inside, clearance = profile_clearance(circle["center"], opening)
        return inside or clearance < circle["radius"] - TOLERANCE
    return False


def _pitch_values(circles, axis):
    positions = []
    for coordinate in sorted(circle["center"][axis] for circle in circles):
        if not positions or coordinate - positions[-1] > TOLERANCE:
            positions.append(coordinate)
    return [right - left for left, right in zip(positions, positions[1:])]


MEMBER_MEASUREMENTS = {"feature_geometry", "feature_diameter", "feature_dimension"}


def _measure_axis(expected, facts):
    """Read actual host extent and directed stations, independently of the solver."""
    ids, scale = expected["ids"], expected["scale"]
    if any(key not in facts for key in ids):
        return False, "缺少轴向定位图元"
    if columns := expected["columns"]:
        vertices = facts[ids[0]].get("vertices", [])
        if not vertices or any("center" not in facts[k] for k in ids[1:]):
            return False, "缺少板边或孔心"
        lo, hi = min(p[0] for p in vertices), max(p[0] for p in vertices)
        stations = [(facts[k]["center"][0]-lo)/scale for k in ids[1:]]
        total = (hi-lo)/scale
        repeats = columns-1
    else:
        if any(not {"start", "end"} <= facts[k].keys() for k in ids):
            return False, "缺少墙端或洞口边线"
        a, *jambs, b = [[(x+y)/2 for x,y in zip(facts[k]["start"], facts[k]["end"])] for k in ids]
        length = math.dist(a,b)
        if length <= TOLERANCE:
            return False, "墙段长度无效"
        direction = [(y-x)/length for x,y in zip(a,b)]
        stations = []
        for point in jambs:
            dx, dy = point[0]-a[0], point[1]-a[1]
            if abs(dx*direction[1]-dy*direction[0])/scale > TOLERANCE:
                return False, "开口偏离墙轴"
            stations.append((dx*direction[0]+dy*direction[1])/scale)
        total, repeats, columns = length/scale, 1, 2
    first, last = stations[0], total-stations[columns-1]
    step = (stations[columns-1]-first)/repeats
    ok = all(abs(actual-expected[key]) <= TOLERANCE for key, actual in
             (("total",total), ("first",first), ("step",step), ("last",last)))
    ok = ok and all(abs(pos-first-(i%columns)*step) <= TOLERANCE for i,pos in enumerate(stations))
    return ok, f"轴向实测 {total:.12g} = {first:.12g} + {repeats} × {step:.12g} + {last:.12g}"


def _section_diameter_error(link, axis, points, facts):
    circle, cut = facts.get(link["circle"], {}), facts.get(link["cut"], {})
    if not {"radius", "center"} <= circle.keys() or not {"start", "end"} <= cut.keys():
        return "缺少母视圆或剖切线"
    parent = link["parent"]
    center = _local(circle["center"], parent)
    radius = circle["radius"] / parent["scale"]
    i = "xy".index(axis)
    ends = [_local(cut[key], parent) for key in ("start", "end")]
    if any(abs(p[1-i] - center[1-i]) > TOLERANCE for p in ends):
        return "剖切线须穿过母视圆心且与标注方向平行"
    low, high = center[i] - radius, center[i] + radius
    start, end = sorted(p[i] for p in ends)
    if start > low + TOLERANCE or end < high - TOLERANCE:
        return "剖切范围未覆盖母视圆全径"
    actual = sorted(_local(p, link["section"])[i] for p in points)
    if abs(actual[0] - low) > TOLERANCE or abs(actual[1] - high) > TOLERANCE:
        return f"剖面两端 {actual} 与母视圆 {link['circle']} 的投影 [{low:g}, {high:g}] 不一致"


def evaluate_relation(rule, facts):
    expected = rule["expected"]
    if references := rule.get("reference_geometry"):
        facts = {**facts, **references}
    if rule["kind"] == "dimension_chain_relation":
        from cad_derivations import verify
        return verify(expected, facts)
    if rule["kind"] == "request_measurement_relation":
        from cad_request_dimensions import verify
        return verify(expected, facts)
    if rule["kind"] == "plate_metrics_relation":
        from cad_plate_concepts import verify_metrics
        return verify_metrics(expected,facts)
    if rule["kind"] == "room_access_relation":
        from cad_layout_refinement import verify
        return verify(expected,facts)
    if rule["kind"] == "equipment_access_relation":
        from cad_equipment_concepts import verify
        return verify(expected,facts)
    if rule["kind"] == "outline_area_relation":
        shape = facts.get(rule["target"], {})
        pts = shape.get("vertices", [])
        if len(pts) != 4 or not shape.get("closed") or any(shape.get("bulges") or []):
            return False, "缺少闭合直边外轮廓"
        area = abs(sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(pts,pts[1:]+pts[:1])))/2e6/expected["scale"]**2
        return math.isclose(area, expected["area"], rel_tol=0, abs_tol=1e-7), f"外轮廓实测 {area:g} m²"
    if rule["kind"] == "axis_layout_relation":
        return _measure_axis(expected, facts)
    if rule["kind"] in MEMBER_MEASUREMENTS and "members" in expected:
        single = dict(expected)
        members = single.pop("members")
        if not members or len(set(members)) != len(members):
            return False, "阵列成员为空或重复。"
        failures = []
        for key in members:
            passed, detail = evaluate_relation({**rule, "target": key, "expected": single}, facts)
            if not passed:
                failures.append(f"{key}（{detail}）")
        return (not failures, f"阵列 {rule['target']} 共 {len(members)} 项，"
                + ("未通过：" + "、".join(failures) if failures else "逐项实测通过"))
    if rule["kind"] in SPATIAL_RULES:
        return evaluate_spatial(rule, facts, profile_clearance)
    if rule["kind"] == "section_hatch_relation":
        failed = []
        for item in expected["hatches"]:
            fill = facts.get(item["target"], {})
            boundary = facts.get(item["boundary"], {})
            vertices, loops = boundary.get("vertices", []), fill.get("loops", [])
            segments = loops[0] if len(loops) == 1 and loops[0] else []
            if (str(fill.get("pattern", "")).casefold() != item["pattern"].casefold()
                    or not boundary.get("closed") or any(boundary.get("bulges", []))
                    or len(vertices) < 3 or len(vertices) != len(segments)
                    or any(not any(
                        (math.dist(start, a) <= TOLERANCE and math.dist(end, b) <= TOLERANCE)
                        or (math.dist(start, b) <= TOLERANCE and math.dist(end, a) <= TOLERANCE)
                        for start, end in segments
                    ) for a, b in zip(vertices, vertices[1:] + vertices[:1]))):
                failed.append(item["target"])
        return not failed, ("填充边界与剖面轮廓不符：" + "、".join(failed) if failed
                            else f"已核对 {len(expected['hatches'])} 处剖面填充的实际边界")
    if rule["kind"] == "detail_diameter_relation":
        source, target = expected["source"], rule["target"]
        if any("radius" not in facts.get(key, {}) for key in (source, target)):
            return False, f"缺少主图圆 {source} 或详图圆 {target}"
        actual = facts[target]["radius"] * 2 / expected["detail_scale"]
        master = facts[source]["radius"] * 2 / expected["source_scale"]
        return abs(actual - master) <= TOLERANCE, f"主图 {source} Ø{master:g}，详图 {target} 折算 Ø{actual:g}"
    if rule["kind"] == "generated_geometry":
        different = []
        for item in expected["entities"]:
            key, shape = item["id"], item["geometry"]
            actual = facts.get(key, {})
            layer_matches = (shape.get("layer") is None
                             or str(actual.get("layer")).casefold() == str(shape["layer"]).casefold())
            if "radius" in shape:
                layer_matches = True
                matches = ("center" in actual and "radius" in actual
                           and math.dist(actual["center"], shape["center"]) <= TOLERANCE
                           and abs(actual["radius"] - shape["radius"]) <= TOLERANCE)
            elif "vertices" in shape:
                vertices = actual.get("vertices", [])
                edge_count = len(shape["vertices"]) if shape["closed"] else len(shape["vertices"]) - 1
                curves = shape.get("bulges") or [0] * edge_count
                bulges = (actual.get("bulges") or [0] * edge_count)[:edge_count]
                matches = (len(vertices) == len(shape["vertices"]) and actual.get("closed") == shape["closed"]
                           and all(math.dist(a, b) <= TOLERANCE for a, b in zip(vertices, shape["vertices"]))
                           and len(bulges) == len(curves) == edge_count
                           and all(abs(a - b) <= TOLERANCE for a, b in zip(bulges, curves)))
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
            missing = [key for key in expected["members"] if not signature <= facts.get(key, {}).keys()]
            actual = len(expected["members"]) - len(missing)
            detail = f"要求 {expected['count']} 个 {entity_type}，实测 {actual} 个"
            return not missing and actual == expected["count"], detail + ("，缺失或类型不符：" + "、".join(missing) if missing else "")
        passed = signature <= facts.get(rule["target"], {}).keys()
        return passed, f"已核对 {rule['target']}（{entity_type}）" if passed else f"缺少 {rule['target']} 的 {entity_type} 几何"

    if rule["kind"] == "feature_geometry":
        circle = facts.get(rule["target"], {})
        if not FEATURE_SIGNATURES["circle"] <= circle.keys():
            return False, f"缺少圆 {rule['target']}。"
        if "view_origin" not in expected:
            return False, "旧任务缺少圆心坐标系，请重新编译图纸计划。"
        scale, origin = expected["view_scale"], expected["view_origin"]
        center = [(v - offset) / scale for v, offset in zip(circle["center"], origin)]
        diameter = 2 * circle["radius"] / scale
        passed = (math.dist(center, expected.get("center", center)) <= expected["tolerance"]
                  and abs(diameter - expected.get("diameter", diameter)) <= expected["tolerance"])
        requested = {key: expected[key] for key in ("center", "diameter") if key in expected}
        return passed, f"实测圆心 {center}，直径 {diameter:g} {expected['unit']}，要求 {requested}，允许偏差 {expected['tolerance']:g}"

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
        detail = f"要求 {value:g}，实测 {actual:.10g} {expected['unit']}"
        if not passed:
            detail += f"，偏差 {abs(actual - value):.6g}，允许偏差 {expected['tolerance']:.6g}"
        return passed, detail

    if rule["kind"] in {"linear_dimension_relation", "hole_location_relation", "native_linear_dimension"}:
        try:
            if rule["kind"] == "native_linear_dimension":
                first, second = expected["witnesses"]
            elif rule["kind"] == "hole_location_relation":
                first, second = expected["datum"], anchor_point(expected["anchors"][0], facts)
            else:
                first, second = (anchor_point(anchor, facts) for anchor in expected["anchors"])
        except ValueError as exc:
            return False, str(exc)
        dimension = facts.get(rule["target"], {})
        if link := expected.get("section_diameter"):
            if issue := _section_diameter_error(link, expected["axis"], (first, second), facts):
                return False, issue
            if not dimension.get("diameter_prefix"):
                return False, "剖面直径缺少原生直径前缀"
        if dimension.get("text_override") not in (None, "", "<>"):
            return False, f"尺寸 {rule['target']} 的标注文字被覆盖，无法确认显示值"
        if dimension.get("plane_z", 0) != 0:
            return False, f"尺寸 {rule['target']} 的测量点不在图纸平面"
        witnesses = dimension.get("witnesses", [])
        if len(witnesses) != 2:
            return False, f"缺少原生线性尺寸 {rule['target']} 的测量点"
        if not any(all(math.dist(point, anchor) <= TOLERANCE for point, anchor in zip(order, (first, second)))
                   for order in (witnesses, witnesses[::-1])):
            if rule["kind"] == "native_linear_dimension":
                return False, f"尺寸 {rule['target']} 的测量点与计划不一致"
            return False, f"尺寸 {rule['target']} 的测量点没有落在 {'、'.join(expected['anchors'])} 上"
        axis = expected["axis"]
        if dimension.get("axis") != axis:
            return False, f"尺寸 {rule['target']} 的测量方向应为 {axis}"
        view_scale = expected.get("view_scale", 1)
        if dimension.get("measurement") is None:
            return False, f"缺少尺寸 {rule['target']} 的实测值"
        actual = dimension["measurement"]
        target = expected.get("value", linear_distance(first, second, axis) / view_scale)
        passed = math.isclose(actual, target, rel_tol=0, abs_tol=expected.get("tolerance", TOLERANCE))
        return passed, f"要求 {target:g}，实测 {actual:g} {expected.get('unit', '')}".rstrip()

    if rule["kind"] == "diameter_relation":
        circle = facts.get(expected["circle"], {})
        dimension = facts.get(rule["target"], {})
        if "radius" not in circle or "measurement" not in dimension:
            return False, f"缺少圆 {expected['circle']} 或尺寸 {rule['target']} 的实测数据"
        diameter, measurement = circle["radius"] * 2 / expected.get("view_scale", 1), dimension["measurement"]
        detail = f"圆直径 {diameter:g}，标注实测 {measurement:g}"
        if not math.isclose(diameter, measurement, rel_tol=0, abs_tol=TOLERANCE):
            return False, detail
        if not diameter_witnesses_match(circle, dimension):
            return False, f"尺寸 {rule['target']} 的测量点未落在关联圆 {expected['circle']} 的直径两端"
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


RELATION_KINDS = {"dimension_chain_relation", "request_measurement_relation", "plate_metrics_relation", "room_access_relation", "equipment_access_relation", "outline_area_relation", "axis_layout_relation", "native_linear_dimension", "detail_diameter_relation", "hole_location_relation", "diameter_relation", "hole_pattern_relation", "obround_revision", "generated_geometry",
                  "section_hatch_relation"} | DECLARED_RELATIONS | SPATIAL_RULES.keys()


def _plan_length(value, source, unit, *, allow_zero=False):
    if (source not in FACTORS or type(value) not in (float, int) or not math.isfinite(value)
            or value < 0 or (value == 0 and not allow_zero)):
        raise ValueError("尺寸验收需要有效的长度数值和单位。")
    converted = value * FACTORS[source] / FACTORS[unit]
    if not math.isfinite(converted):
        raise ValueError("换算后的数值超出表示范围。")
    return converted


def bind_reference_rule(rule, owners, views, unit, *, groups=None, facts=None):
    expected = dict(rule["expected"])
    target, kind = rule["target"], rule["kind"]
    if "members" in expected:
        raise ValueError("验收成员由系统根据 target 解析，不能手填 members。")
    grouped = target in (groups or {}) and kind != "linear_dimension_relation"
    outputs = groups[target] if grouped else [target]
    missing = [key for key in outputs if key not in owners]
    if not outputs or missing:
        raise ValueError(f"缺少对象 {'、'.join(missing) or target}。")
    view_id = rule.get("view") or owners[outputs[0]]
    if any(owners[key] != view_id for key in outputs):
        raise ValueError(f"对象 {target} 及其成员必须属于同一视图 {view_id}。")
    if kind == "feature_count" or (grouped and kind == "feature_presence_relation"):
        types = [name for name, signature in FEATURE_SIGNATURES.items()
                 if all(signature <= (facts or {}).get(key, {}).keys() for key in outputs)]
        entity_type = expected.get("entity_type") or (types[0] if len(types) == 1 else None)
        count = expected.get("count", len(outputs) if kind == "feature_presence_relation" else None)
        if entity_type not in FEATURE_SIGNATURES or type(count) is not int or count <= 0:
            raise ValueError("阵列验收需要有效的图元类型和正整数数量。")
        expected = {"entity_type": entity_type, "count": count, "members": list(outputs)}
    elif kind == "feature_presence_relation":
        if expected.get("entity_type") not in FEATURE_SIGNATURES:
            raise ValueError("必画图元需要 entity_type（line、polyline、circle 或 block）。")
    elif kind == "feature_geometry":
        view = views.get(view_id)
        source = source_unit(expected.get("unit", unit))
        factor = _plan_length(1, source, unit)
        if "center" in expected:
            expected["center"] = [value * factor for value in expected["center"]]
        if "diameter" in expected:
            expected["diameter"] = _plan_length(expected["diameter"], source, unit)
        expected["tolerance"] = (_plan_length(expected["tolerance"], source, unit, allow_zero=True)
                                 if "tolerance" in expected else TOLERANCE)
        expected.update(unit=unit, view_scale=view.scale if view else 1,
                        view_origin=(view.origin_point if view else None) or [0, 0])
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
        expected["view_scale"] = views[view_id].scale if view_id else 1
        if "value" in expected:
            source = source_unit(expected.get("unit", unit))
            expected["value"] = _plan_length(expected["value"], source, unit)
            if "tolerance" in expected:
                expected["tolerance"] = _plan_length(expected["tolerance"], source, unit, allow_zero=True)
        expected["unit"] = unit
    if grouped and kind in MEMBER_MEASUREMENTS:
        if kind == "feature_geometry" and "center" in expected:
            raise ValueError(f"阵列 {target} 的成员各有圆心，请按成员 ID 验收 center。")
        expected["members"] = list(outputs)
    return {**rule, "view": view_id, "expected": expected}


def native_dimension_checks(facts, owners, rules, unit):
    """Preserve the compiled witness points where no associative dimension rule exists."""
    linked = {r["target"] for r in rules if r["kind"] in {
        "linear_dimension_relation", "hole_location_relation", "native_linear_dimension"}
        and r.get("severity", "error") == "error"}
    for key, fact in facts.items():
        if key and key not in linked and fact.get("axis") in LINEAR_AXES and "witnesses" in fact:
            yield {"id": f"native:{key}", "kind": "native_linear_dimension", "severity": "error",
                   "view": owners.get(key), "target": key,
                   "expected": {"witnesses": [list(point) for point in fact["witnesses"]],
                                "axis": fact["axis"], "value": fact["measurement"], "unit": unit}}


def compile_relations(plan, compiled, linked_requirements=()):
    calls = compiled["calls"]
    outputs = compiled["call_outputs"]
    owners = dict(zip(outputs, compiled["call_views"]))
    regions = compiled.get("region_facts", {})
    owners.update({feature.id: feature.view for feature in plan.features if feature.id in regions})
    facts = {**compiled_geometry(calls, outputs), **regions}
    circles_by_view = defaultdict(list)
    for output, fact in facts.items():
        if "radius" in fact:
            circles_by_view[owners[output]].append(output)
    views = {view.id: view for view in plan.views}
    dimensions = {op.outputs[0] if op.outputs else op.id: op for op in [*plan.operations, *plan.annotations]
                  if op.kind.casefold() == "anchored_dimension"}
    patterns = compiled.get("pattern_members")
    if patterns is None:
        patterns = pattern_members(plan.features)
    groups = {**patterns, **compiled.get("component_outputs", {})}
    rules = []

    for item in plan.requirements:
        if item.kind in SPATIAL_RULES:
            try:
                rules.append(bind_spatial_rule(item.model_dump(mode="json"), owners, views, facts))
            except ValueError as exc:
                raise ValueError(f"验收规则 {item.id}：{exc}") from exc
        elif item.kind in DECLARED_RELATIONS:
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
                rules.append(bind_reference_rule(rule, owners, views, plan.unit, groups=groups, facts=facts))
            except ValueError as exc:
                raise ValueError(f"验收规则 {item.id}：{exc}") from exc
    # Preserve exact center coincidences from the compiled view even without a declared check.
    declared = {frozenset(rule["expected"]["circles"]) for rule in rules
                if rule["kind"] == "concentric_relation"}
    for owner, circles in circles_by_view.items():
        groups_by_center = defaultdict(list)
        for key in circles:
            groups_by_center[tuple(facts[key]["center"])].append(key)
        for members in groups_by_center.values():
            if len(members) > 1 and frozenset(members) not in declared:
                rules.append(bind_spatial_rule({
                    "id": f"concentric:{members[0]}", "kind": "concentric_relation", "view": owner,
                    "expected": {"circles": members}, "severity": "error",
                }, owners, views, facts))
    for feature in plan.features:
        source = feature.geometry.get("radius_from")
        if source and feature.id in circles_by_view[feature.view]:
            rules.append({"id": f"detail:{feature.id}", "kind": "detail_diameter_relation",
                          "target": feature.id, "view": feature.view, "severity": "error",
                          "expected": {"source": source, "source_scale": views[owners[source]].scale,
                                       "detail_scale": views[feature.view].scale}})
    declared_containment = {(rule["view"], rule["expected"]["anchor"], rule["expected"]["boundary"])
                            for rule in rules if rule["kind"] == "anchor_containment_relation" and rule["severity"] == "error"}
    for draft in (*compiled.get("placement_requirements", ()), *linked_requirements):
        rule = bind_spatial_rule(draft, owners, views, facts)
        key = (rule["view"], rule["expected"]["anchor"], rule["expected"]["boundary"])
        if key not in declared_containment:
            rules.append(rule)
            declared_containment.add(key)
    associated = {}
    for operation in [*plan.operations, *plan.annotations]:
        kind = operation.kind.casefold()
        if kind == "hole_diameter_dimension":
            target = operation.outputs[0] if operation.outputs else operation.id
            associated[target] = _reference_list(operation.inputs["feature_refs"])[0]
        elif kind == "hole_location_dimension":
            target = operation.outputs[0] if operation.outputs else operation.id
            circle = _reference_list(operation.inputs["feature_refs"])[0]
            view = views.get(owners[target])
            rules.append({"id": f"location:{target}", "kind": "hole_location_relation", "target": target,
                          "view": owners[target], "severity": "error",
                          "expected": {"anchors": [f"{circle}:center"], "axis": operation.parameters["axis"],
                                       "datum": facts[target]["witnesses"][0], "unit": plan.unit,
                                       "view_scale": view.scale if view else 1}})
        elif kind == "anchored_dimension":
            target = operation.outputs[0] if operation.outputs else operation.id
            view = views.get(owners[target])
            rules.append({"id": f"anchors:{target}", "kind": "linear_dimension_relation", "target": target,
                          "view": owners[target], "expected": {"anchors": operation.inputs["anchors"],
                                                                 "axis": facts[target]["axis"], "unit": plan.unit,
                                                                 "view_scale": view.scale if view else 1},
                          "severity": "error"})

            if source := operation.inputs.get("diameter_source"):
                rules[-1]["expected"]["section_diameter"] = {
                    "circle": source, "cut": f"{view.id}.cut_line",
                    "parent": _frame(views[view.parent_view_id]), "section": _frame(view),
                }

    rules.extend(native_dimension_checks(facts, owners, rules, plan.unit))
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
            if len(candidates) > 1:
                radius = math.dist(first, second) / 2
                candidates = [key for key in candidates if abs(facts[key]["radius"] - radius) <= TOLERANCE]
            circle = candidates[0] if len(candidates) == 1 else None
        if circle:
            view = views.get(owners[output])
            rules.append({"id": f"diameter:{output}", "kind": "diameter_relation", "target": output,
                          "view": owners[output], "expected": {"circle": circle, "view_scale": view.scale if view else 1},
                          "severity": "error"})

    pattern_ids = set()
    for pattern in plan.hole_patterns:
        if pattern.id in pattern_ids:
            raise ValueError(f"孔阵列验收 ID 重复：{pattern.id}。")
        pattern_ids.add(pattern.id)
        holes = [member for key in pattern.holes for member in patterns.get(key, [key])]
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
        if rule["kind"] in SPATIAL_RULES or rule["kind"] == "linear_dimension_relation":
            if references := {ref: regions[ref] for ref in relation_outputs(rule) if ref in regions}:
                rule["reference_geometry"] = references
        passed, detail = evaluate_relation(rule, facts)
        if not passed and rule["severity"] == "error":
            suffix = "。直径标注可用 hole_diameter_dimension 引用该圆" if rule["kind"] == "diameter_relation" else ""
            if rule["kind"] == "projected_offset_relation":
                spans = [" → ".join(span["anchors"]) + f"（{span['axis']} 轴）"
                         for span in rule["expected"]["spans"]]
                suffix = f"。当前测量点为 {' 与 '.join(spans)}。核对两组起点是否代表同一个实际基准，方向是否一致"
                if rule["expected"].get("compare_extent"):
                    suffix += "，并核对两图中对应构件的外廓尺寸"
            if rule["kind"] == "feature_dimension":
                axis, value = rule["expected"]["axis"], rule["expected"]["value"]
                matches = [
                    key for key, dimension in dimensions.items()
                    if owners[key] == rule["view"] and facts[key].get("axis") == axis
                    and math.isclose(facts[key]["measurement"], value, rel_tol=0, abs_tol=TOLERANCE)
                    and any(parse_anchor(anchor)[0] == rule["target"] for anchor in dimension.inputs["anchors"])
                ]
                if matches:
                    suffix = (
                        f"。当前规则量的是单个轮廓自身的跨度。已有尺寸 {'、'.join(matches[:3])} "
                        f"实测 {value:g}。若给定值指该尺寸两端的距离，"
                        "把本条 kind 改为 linear_dimension_relation，target 指向该原生尺寸，保留 expected.value"
                    )
            errors.append(f"{rule['view'] or '全图'} · {rule['id']}：{detail}{suffix}")
    if errors:
        raise ValueError("几何关系验收未通过：\n" + "\n".join(errors))
    from cad_derivations import derive
    derived = [r for r in derive(rules, facts, owners) if evaluate_relation(r, facts)[0]]
    rules.extend(derived)
    return rules


def relation_outputs(rule):
    expected = rule["expected"]
    if rule["kind"] == "outline_area_relation":
        return [rule["target"]]
    if rule["kind"] in {"dimension_chain_relation","request_measurement_relation","plate_metrics_relation","room_access_relation","equipment_access_relation","axis_layout_relation"}:
        return expected["ids"]
    if rule["kind"] in SPATIAL_RULES:
        return spatial_outputs(rule["kind"], expected)
    if rule["kind"] == "section_hatch_relation":
        return [key for item in expected["hatches"] for key in (item["target"], item["boundary"])]
    if rule["kind"] == "detail_diameter_relation":
        return [expected["source"], rule["target"]]
    if rule["kind"] == "generated_geometry":
        return [item["id"] for item in expected["entities"]]
    if rule["kind"] in MEMBER_MEASUREMENTS:
        return expected.get("members", [rule["target"]])
    if rule["kind"] == "obround_revision":
        return [rule["target"]]
    if rule["kind"] == "native_linear_dimension":
        return [rule["target"]]
    if rule["kind"] == "diameter_relation":
        return [rule["target"], expected["circle"]]
    if rule["kind"] in {"linear_dimension_relation", "hole_location_relation"}:
        refs = [rule["target"], *(parse_anchor(anchor)[0] for anchor in expected["anchors"])]
        if link := expected.get("section_diameter"):
            refs.extend([link["circle"], link["cut"]])
        return refs
    if rule["kind"] in {"feature_presence_relation", "feature_count"}:
        return expected.get("members", [rule["target"]])
    return [expected["outline"], *expected["holes"]]
