"""Compile inspection rules and evaluate saved-model facts without model-generated verdicts."""

import math
import re
from collections import defaultdict
from pathlib import Path

from engineering_parameters import FACTORS, source_unit


_EXCLUDED = re.compile(
    r"草图.*(?:完整|轮廓|曲线|方程)|(?:完整|原生).*草图|原始(?:几何|轮廓|草图|切口|增切区)|"
    r"(?:已切除|切除前|被切除|未保留|未保存|合并前|被遮蔽).*?(?:几何|边界|轮廓|参数|设计|形状)|"
    r"公式|方程|函数|设计意图|设计历史|建模意图|建模历史|放样顺序|"
    r"(?:全局|全域|整个曲面|全曲面|任意曲面).*(?:误差|偏差|最薄|最小.*厚)|"
    r"(?:误差|偏差|最小壁厚).*(?:全局|全域)|"
    r"equation|formula|design intent|original geometry|global minimum (?:wall )?thickness|full sketch", re.I)


def excluded_requirement(name, spec):
    return bool(_EXCLUDED.search(f"{name} {spec}") or re.search(
        r"[a-zα-ω]\w*\s*[(（][^()（）]+[)）]\s*[=＝±∓]|(?:^|\s)[a-wα-ω]\w*\s*[=＝].*[*/×÷]", spec, re.I)
        or (re.fullmatch(r"(?:壳体|外壳|模型)?最小壁厚", name.strip()) and not re.search(r"截面|局部|测点", spec)))


HOLE_PATTERNS = {"hole_circle_diameter", "hole_spacing_angle"}
COMPONENT_RULES = {"component_group_count", "component_origin", "component_type_count"}
COUNT_LABEL = re.compile(r"数量|数目|个数|齿数|孔数|槽数|件数|实例(?:总数|数)|种类数|种数|总数|\b(?:count|quantity)\b", re.I)
_NUMERALS = dict(zip("一二三四五六七八九十", range(1, 11))) | {"两": 2, "单": 1}


def count_number(text, name=""):
    """Normalize a single count, never extract the first number of a range or table."""
    match = re.fullmatch(r"(?:共|合计)?\s*(\d{1,6}|[单一二两三四五六七八九十])\s*(.*)", text.strip())
    if not match:
        return None
    suffix = re.sub(r"\s+", "", match[2])
    if re.search("种类数|种数", name):
        valid = re.fullmatch(r"(?:种|类|个种类)(?:零件|组件|零部件)?", suffix)
    elif "实例" in name:
        valid = re.fullmatch(r"(?:个|件)?(?:(?:零件|组件|零部件)?实例)?", suffix)
    else:
        valid = re.fullmatch(r"个|处|条|件|角|齿|片|组|根|(?:个|处)?(?:孔|槽|通孔|安装孔|零件|组件|零部件)", suffix)
    if suffix and not valid:
        return None
    return int(match[1]) if match[1].isdigit() else _NUMERALS[match[1]]


def magnitude_parameter(name):
    # Absolute coordinates (绝对坐标) still have a sign. Only the magnitude discards it.
    return bool(re.search(r"幅值|振幅|绝对值|\bmagnitude\b", name, re.I))


_NUMERIC_GLYPHS = str.maketrans("−－＋０１２３４５６７８９．", "--+0123456789.")


def numeric_glyphs(text):
    """One character in, one out so a matched excerpt can be sliced from the original."""
    return text.translate(_NUMERIC_GLYPHS)


def numeric_text(text):
    # Only join a unary sign to its number. Keep ±, ranges and units distinct.
    return re.sub(r"(?<![\d.])([+-])[ \t\u00a0\u3000]+(?=\d)", r"\1", numeric_glyphs(text))


def boundary_specification(name, axis, spec):
    # A pair of named end coordinates is distinct from a permitted scalar range.
    if axis and re.search("两侧边界|两端边界|左右边界|上下边界", name):
        explicit = f"{axis}={numeric_text(spec)}"
        if _AXIS_BOUNDS.fullmatch(explicit) or _SYMMETRIC_BOUNDARY.fullmatch(explicit):
            return explicit
    return spec


def hole_pattern_operation(name):
    if "孔" in name:
        if re.search(r"(?:分度圆|节圆).*直径|\bPCD\b", name, re.I):
            return "hole_circle_diameter"
        if "相邻" in name and re.search("夹角|角距|间隔角", name):
            return "hole_spacing_angle"


def _span_dimension(name):
    """Only external extents, never a local wall, pitch, offset or cavity."""
    if re.search(r"孔|槽|齿|壁厚|局部|截面|间隙|距|偏移|相对|标高|差|深度|总高|整模|包围盒|周长|弧长|斜长", name):
        return False
    return bool(re.search(r"[长宽厚高]度|跨度|[长宽厚高]\s*(?:$|[（(])|[XYZ]\s*(?:向|方向|轴向)\s*(?:外形)?尺寸", name, re.I))


def _measurement_type(row):
    """Interpret legacy dimensions only when no explicit method was supplied."""
    kind = row.get("measurementType") or row.get("measurement_type")
    name = row["parameter"]
    if kind:
        return kind
    if row.get("wholeModel") or re.search("整模|包围盒|外包尺寸", name):
        return "model_span"
    if _span_dimension(name):
        return "feature_height" if re.search("凸台|圆柱|轴段|台高", name + (row.get("group") or "")) else "feature_span"
    return None


def compile_rule(row, parameters=()):
    """Compile only selection and comparison instructions. Never use the nominal to select faces."""
    name = row["parameter"]
    observed = (row.get("observation") or {}).get("kind")
    method = _measurement_type(row)
    comparison = row.get("comparison") or {}
    spec = comparison.get("expected", row["specification"])
    if not re.search(r"材料|材质|牌号|material", name, re.I):
        spec = numeric_text(spec)
    role = expected_evidence(row)
    axis = row.get("axis")
    if not axis and (match := re.search(r"(?<![a-z])([xyz])(?![a-z])", name, re.I)):
        axis = match[1].upper()
    if not axis and method in {"feature_span", "feature_height"}:
        reading = (row.get("observation") or {}).get("reading", "")
        directions = set(re.findall(r"([XYZ])\s*(?:方向|向|轴)", reading.upper()))
        if len(directions) == 1:
            axis = directions.pop()
    if (bounds := boundary_specification(name, axis, spec)) != spec:
        spec, role = bounds, f"boundary_{axis}"
    if role and role.startswith(("position_", "boundary_")):
        axis = role[-1]
    if not axis and (match := re.search(r"(?:沿|向|朝)\s*[+＋−-]?\s*([XYZ])", spec, re.I)):
        axis = match[1].upper()
    group = row.get("group")
    instances = row.get("instances")
    count = bool(COUNT_LABEL.search(name)) or observed in {"component_count", "component_group_count", "component_type_count"}
    if count and (number := count_number(spec, name)) is not None:
        spec = str(number)
    count_rules = [item for item in parameters if group and item.get("group") == group
                   and item.get("target") == row.get("target") and item.get("id") != row.get("id")
                   and (item.get("comparison") or {}).get("unit") == "count"]
    # One named side of a feature group need not cover every member of that group.
    subgroup = re.search(r"左(?!右)|(?<!左)右|前(?!后)|(?<!前)后|第\s*[一二三四五六七八九十\d]+", name)
    if len(count_rules) == 1 and not instances and not count and not (subgroup and subgroup[0] not in group):
        linked = count_rules[0]
        labels = linked.get("instanceLabels", [])
        individual = any(re.search(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![A-Za-z0-9])", name, re.I)
                         for label in labels)
        value = linked["comparison"].get("expected", linked["specification"])
        if not individual and (match := re.fullmatch(r"([1-9]\d*)\s*(?:个|件|齿)?", value)):
            instances = int(match[1])
    op = "scalar"
    if row.get("directMeasurement"):
        op = "section"
    elif row.get("dimension"):
        op = "dimension"
    elif re.search(r"干涉", name + spec):
        op = "interference"
    elif re.search(r"材料|材质|牌号|material", name, re.I):
        op = "material"
    elif observed in {"component_count", "component_type_count", "component_group_count"}:
        op, instances = observed, None
    elif observed == "component_origin" and axis:
        op, role = observed, f"position_{axis}"
        if row["observation"].get("occurrence"):
            instances = row.get("instances")
    elif re.search(r"(?:零件|零部件|组件)(?:种类数|种数|种类数量)$", name):
        op, instances = "component_type_count", None
    elif re.search(r"^(?:装配体?|总装|整机|整模)?(?:中|的)?(?:零件|组件|零部件)?实例(?:总数|数量|数)$|^(?:装配体?|总装)?(?:组件|零部件)(?:数|总数|数量)$", name):
        op, instances = "component_count", None
    elif row.get("frame") == "assembly" and re.search(r"实例(?:总数|数量|数)$", name):
        op, instances = "component_group_count", None
    elif (row.get("frame") == "assembly" and "原点" in name and axis
          and not re.search(r"距离|间距|相对|偏移|端面|顶面|底面|孔心|中心|角度|方向", name)
          and (_NOMINAL.fullmatch(spec) or _AXIS_POSITION.fullmatch(spec))):
        op, role = "component_origin", f"position_{axis}"
    elif re.search(r"配合数", name):
        op = "mate_count"
    elif re.search(r"实体数", name):
        op = "solid_body_count"
    elif count:
        op = "count"
    elif re.fullmatch(r"(?:模型|整模|总装|总|零件)?(?:质量|重量|mass)", name, re.I):
        op = "mass"
    elif re.fullmatch(r"(?:模型|整模|总装|总|零件)?(?:体积|volume)", name, re.I):
        op = "volume_mm3"
    elif axis and method == "model_span" and not role and (
            row.get("wholeModel") or not (row.get("measurementType") or row.get("measurement_type"))):
        op = "bbox"
    elif role and role.startswith("boundary_"):
        op = "interval"
    elif pattern := hole_pattern_operation(name):
        op, role = pattern, None
    elif "两两组合" in spec or "孔位组合" in name or ("孔" in name and "正负组合" in spec):
        op = "grid"
    elif re.fullmatch(r"沿\s*[XYZ]\s*(?:轴|方向)?", spec, re.I):
        op, role = "axis", "axis"
    elif role == "spatial_relation":
        op = next((kind for pattern, kind in (
            ("同轴|共轴|同心", "coaxial"), ("垂直", "perpendicular"), ("平行", "parallel"),
            ("贯通|贯穿|穿透|沿.*穿", "through"), ("齐平|共面", "coplanar"),
        ) if re.search(pattern, name + spec)), "direction" if signed_direction(spec) else "relation")
    elif method in {"feature_span", "feature_height", "hole_depth", "distance"} and (
            row.get("measurementType") or row.get("measurement_type")):
        op, role = "scalar", None
    elif method == "diameter":
        op, role = "diameter", "diameter"
    elif method == "position" and axis:
        op, role = "position", f"position_{axis}"
    elif axis and (role == f"position_{axis}" or re.search(r"起点|终点|中心|坐标|下端|上端|孔位", name)) and not re.search(r"间距|中心距|角度|夹角", name):
        op = "position"
        role = f"position_{axis}"
    elif re.search("直径|孔径|外径|内径", name):
        op = "diameter"
    elif "半径" in name:
        op = "radius"
    elif role:
        op = role
    probes = []
    if op in HOLE_PATTERNS or op in {"diameter", "radius", "count", "position", "point", "interval", "through", "coaxial",
              "grid", "axis", "slot_side", "radial_extension", "angular_spacing", "direction"} or re.search(
                  "齿宽|齿.*轴向起点", name) or (
            op == "scalar" and method in {"feature_height", "hole_depth"}):
        probes += ["cylinders", "circular_edges"]
    if op in {"position", "interval", "through", "perpendicular", "parallel", "coplanar", "direction",
              "radial_extension", "slot_side"} or role == "keyway_count" or (
            op == "scalar" and (method in {"feature_span", "feature_height", "hole_depth", "distance"}
                                or re.search("厚|距|深|长|宽|高|跨度", name))):
        probes.append("planes")
    if op == "axis" and axis:
        spec = axis
    if op == "interference":
        role = "interference"
    if op in {"component_count", "solid_body_count", "mate_count", "material", "mass", "volume_mm3", "bbox"}:
        role = None
    numeric = _NOMINAL.fullmatch(spec) or _AXIS_POSITION.fullmatch(spec)
    scalar = {}
    if numeric:
        nominal, unit, deviation, deviation_unit = (numeric.groups() if numeric.re is _NOMINAL
                                                  else (*numeric.groups()[1:], None, None))
        scalar = {"value": float(nominal), "unit": unit or comparison.get("unit") or deviation_unit,
                  "tolerance": float(deviation) if deviation else comparison.get("tolerance"),
                  "toleranceUnit": deviation_unit or comparison.get("toleranceUnit") or unit or comparison.get("unit")}
    if magnitude_parameter(name) and op in {"position", "component_origin", "scalar", "dimension"}:
        scalar["magnitude"] = True
    if op in {"diameter", "position"}:
        method = op
    elif op != "bbox" and (op != "scalar" or method == "model_span"):
        method = None
    return {"op": op, "target": row.get("target", ""), "expected": spec,
            **({"measurementType": method} if method else {}),
            "unit": comparison.get("unit"), "tolerance": comparison.get("tolerance"),
            "toleranceUnit": comparison.get("toleranceUnit"), "sections": probes, "role": role,
            "axis": axis, "group": group, "instances": instances, "quantifier": "all" if instances else "single",
            "dimension": row.get("dimension"), **scalar}


_NUMBER = r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_UNIT = r"(?:mm³|mm\^3|kg|mm|cm|in|ft|m|deg|count|pcs|毫米|厘米|英寸|英尺|米|度|°|个|件|齿)"
_QUANTITY = rf"({_NUMBER})\s*({_UNIT})?"
_NOMINAL = re.compile(rf"(?:[ΦφØ⌀Rr]\s*)?{_QUANTITY}(?:\s*±\s*{_QUANTITY})?", re.I)
_RANGE = re.compile(rf"{_QUANTITY}\s*(?:~|～|至|到|–|—|-)\s*{_QUANTITY}", re.I)
_LIMIT = re.compile(rf"(>=|<=|[≥≤<>]|不小于|不大于|至少|至多|不超过|大于|小于)\s*{_QUANTITY}", re.I)
_POINT = re.compile(rf"[（(]\s*({_NUMBER})\s*[,，]\s*({_NUMBER})\s*[,，]\s*({_NUMBER})\s*[）)]\s*({_UNIT})?", re.I)
_SYMMETRIC_BOUNDARY = re.compile(rf"([XYZ])\s*[=＝]\s*±\s*{_QUANTITY}", re.I)
_AXIS_BOUNDS = re.compile(rf"([XYZ])\s*[=＝]\s*{_QUANTITY}\s*(?:至|到|~|～)\s*{_QUANTITY}", re.I)
_AXIS_POSITION = re.compile(rf"([XYZ])\s*[=＝]\s*{_QUANTITY}", re.I)
_SIGNED_DIRECTION = re.compile(r"(?:沿|向|朝)?\s*([+＋−－-])\s*([XYZ])\s*(?:侧|方向|轴|向)?", re.I)
_SPATIAL = re.compile(r"贯穿|贯通|穿透|同轴|共轴|同心|平行|垂直|相切|对称|齐平|重合|共面|方位|朝向|延伸方向|中心线方向|合并|through all|coaxial", re.I)

def signed_direction(value):
    if isinstance(value, str) and (match := _SIGNED_DIRECTION.fullmatch(value.strip())):
        return ("+" if match[1] in "+＋" else "-") + match[2].upper()
    return None


def _quantify(value, unit, actual_unit):
    if not unit:
        return float(value) if actual_unit == "count" else None
    unit = "count" if unit == "齿" else source_unit(unit) or unit.casefold().replace("^3", "³")
    if unit == actual_unit:
        return float(value)
    if unit in FACTORS and actual_unit in FACTORS:
        return float(value) * FACTORS[unit] / FACTORS[actual_unit]
    return None


def _near(actual, wanted, allowed):
    return abs(actual - wanted) <= allowed or math.isclose(abs(actual - wanted), allowed, rel_tol=0, abs_tol=1e-9)


def compare_specification(specification, actual, unit, *, specified_unit=None, tolerance=None, tolerance_unit=None):
    expected = specification.strip() if isinstance(actual, str) else numeric_text(specification.strip())
    if isinstance(actual, (list, tuple)):
        if match := _AXIS_BOUNDS.fullmatch(expected):
            _, low, first_unit, high, last_unit = match.groups()
            common = last_unit or first_unit or specified_unit
            limits = [_quantify(low, first_unit or common, unit), _quantify(high, common, unit)]
            allowed = _quantify(tolerance, tolerance_unit or common, unit) if tolerance is not None else 0
            if len(actual) != 2 or None in limits or allowed is None or allowed < 0:
                return None
            return all(_near(value, target, allowed) for value, target in zip(actual, sorted(limits)))
        elif match := _POINT.fullmatch(expected):
            *values, inline_unit = match.groups()
        elif match := _SYMMETRIC_BOUNDARY.fullmatch(expected):
            _, size, inline_unit = match.groups()
            values = [-float(size), float(size)]
        else:
            return None
        wanted_unit = inline_unit or specified_unit
        wanted = [_quantify(value, wanted_unit, unit) for value in values]
        allowed = _quantify(tolerance, tolerance_unit or wanted_unit, unit) if tolerance is not None else 0
        if len(actual) == len(wanted) and allowed is not None and allowed >= 0 and all(value is not None for value in wanted):
            return all(_near(reading, nominal, allowed) for reading, nominal in zip(actual, wanted))
        return None
    if isinstance(actual, bool):
        return {"是": actual, "否": not actual}.get(expected)
    if isinstance(actual, str):
        if direction := signed_direction(expected):
            return direction == observed if (observed := signed_direction(actual)) else None
        return expected.casefold().split() == actual.casefold().split()
    if type(actual) not in (int, float) or not math.isfinite(actual):
        return None
    if unit == "interference":
        if re.fullmatch(r"无干涉|不得干涉|不得有干涉|不允许有?干涉|禁止干涉", expected):
            return actual == 0
        unit = "count"

    if match := _LIMIT.fullmatch(expected):
        sign, number, expected_unit = match.groups()
        limit = _quantify(number, expected_unit or specified_unit, unit)
        if limit is None:
            return None
        if sign in {">=", "≥", "至少", "不小于"}:
            return actual >= limit
        if sign in {"<=", "≤", "至多", "不超过", "不大于"}:
            return actual <= limit
        return actual > limit if sign in {">", "大于"} else actual < limit

    if match := _RANGE.fullmatch(expected):
        lower, lower_unit, upper, upper_unit = match.groups()
        low = _quantify(lower, lower_unit or upper_unit or specified_unit, unit)
        high = _quantify(upper, upper_unit or lower_unit or specified_unit, unit)
        return low <= actual <= high if low is not None and high is not None else None

    if match := _AXIS_POSITION.fullmatch(expected):
        _, nominal, expected_unit = match.groups()
        deviation = deviation_unit = None
    elif match := _NOMINAL.fullmatch(expected):
        nominal, expected_unit, deviation, deviation_unit = match.groups()
    else:
        return None
    expected_unit = expected_unit or specified_unit or deviation_unit
    wanted = _quantify(nominal, expected_unit, unit)
    tolerance = (_quantify(deviation, deviation_unit or expected_unit, unit) if deviation else
                 _quantify(tolerance, tolerance_unit or expected_unit, unit) if tolerance is not None else 0)
    if wanted is not None and tolerance is not None and tolerance >= 0:
        return _near(actual, wanted, tolerance)
    return None


def expected_evidence(row):
    name = row["parameter"]
    specification = numeric_text((row.get("comparison") or {}).get("expected", row["specification"]))
    subject = f"{row.get('target', '')} {name}"
    if re.search(r"数量|个数|槽数|孔数|数目|count|quantity", name, re.I):
        if re.search(r"键槽|keyway|keyseat", subject, re.I):
            return "keyway_count"
        if re.search(r"轴孔|shaft.?bore", subject, re.I):
            return "shaft_bore_count"
        if re.search(r"通孔|贯穿孔|through.?hole", subject, re.I):
            return "through_hole_count"
    if _POINT.fullmatch(specification):
        return "point"
    if signed_direction(specification) and re.search(r"键槽|槽口|keyway|keyseat", name + row.get("target", ""), re.I):
        return "slot_side"
    if boundary := _SYMMETRIC_BOUNDARY.fullmatch(specification) or _AXIS_BOUNDS.fullmatch(specification):
        return f"boundary_{boundary[1].upper()}"
    if re.fullmatch(r"[XYZ]", specification, re.I) and re.search(r"轴向|轴线|轴方向", name):
        return "axis"
    if re.search(r"角间隔|等分角|角节距|角度间距|角间距", name):
        return "angular_spacing"
    if re.search(r"键槽.*(?:深度|槽深)", name):
        return "radial_extension"
    scalar = any(expr.fullmatch(specification) for expr in (_NOMINAL, _LIMIT, _RANGE, _AXIS_POSITION))
    if not scalar and (row.get("spatialRelation") or signed_direction(specification) or _SPATIAL.search(name + specification)):
        return "spatial_relation"
    for text in (name, specification):
        if axis := re.search(r"(?:起点|终点|坐标|下端|上端)\s*([XYZ])|([XYZ])\s*[=＝]", text, re.I):
            return f"position_{(axis[1] or axis[2]).upper()}"
    return None


def measured_acceptance(row, reading):
    comparison = row.get("comparison") or {}
    actual, unit = reading["actual"], reading["unit"]
    rule = row.get("rule") or {}
    spec = rule.get("expected", comparison.get("expected", row["specification"]))
    compared = actual
    magnitude = rule.get("magnitude") if rule else magnitude_parameter(row.get("parameter", ""))
    if magnitude and type(actual) in (int, float):
        compared = abs(actual)
        reading = {**reading, "measurement": f"{reading.get('measurement', '')}（按绝对值 {compared:g} 比较）"}
    passed = compare_specification(spec, compared, unit,
                                   specified_unit=comparison.get("unit"), tolerance=comparison.get("tolerance"),
                                   tolerance_unit=comparison.get("toleranceUnit"))
    result = {**row, **reading, "unit": "count" if unit == "interference" else unit,
              "passed": passed, "status": "passed" if passed is True else "failed" if passed is False else "missing"}
    if passed is None:
        result["detail"] = "规格表达或单位无法与该读数直接比对。"
    return result


def _calculate(operation, readings):
    values = [item["actual"] for item in readings]
    units = [item["unit"] for item in readings]
    unit = units[0]
    if operation == "plane_angle" and len(readings) == 2 and all(item["role"] == "normal" for item in readings):
        first, second = values
        length = math.hypot(*first) * math.hypot(*second)
        if not length:
            return None
        cosine = abs(sum(a * b for a, b in zip(first, second))) / length
        return math.degrees(math.acos(min(1, cosine))), "deg"
    if operation == "distance" and units == ["mm", "mm"] and all(
            isinstance(point, (list, tuple)) and len(point) == 3 for point in values):
        return math.dist(*values), unit
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
        return None
    axes = {row["role"] for row in readings if (row["role"] or "").startswith("position_")}
    if len(axes) > 1:
        return None
    if operation == "ratio" and len(values) == 2 and units[1] == "count" and values[1] > 0:
        return values[0] / values[1], unit
    if operation == "product" and len(values) == 2 and "count" in units:
        return math.prod(values), units[1] if unit == "count" else unit
    if len(set(units)) != 1 or unit not in {"mm", "deg", "count"}:
        return None
    if len(values) == 1 and operation in {"half", "double"}:
        return values[0] * (0.5 if operation == "half" else 2), unit
    if len(values) == 2 and operation in {"difference", "distance"}:
        delta = values[0] - values[1]
        return (abs(delta) if operation == "distance" else delta), unit
    if len(values) >= 2:
        aggregate = {"sum": sum, "min": min, "max": max, "span": lambda items: max(items) - min(items)}
        if operation in aggregate:
            return aggregate[operation](values), unit
    return None




def model_scope(rule, models):
    """Match document identity before resolving an entity. Keep ambiguous targets for diagnosis."""
    if rule.get("models") is not None:
        return [key for key in rule["models"] if key in models]
    target = re.sub(r"[\s_-]", "", rule["target"]).casefold()
    exact = [key for key, m in models.items() if target and any(
        target == re.sub(r"[\s_-]", "", v).casefold()
        for v in (m.get("part"), m["document"], Path(m["document"]).stem, *m.get("targets", ())) if v)]
    if exact:
        return exact
    assembly = rule["op"] in COMPONENT_RULES or rule["op"] in {"component_count", "mate_count", "interference"} or re.search(
        r"总装|装配体|assembly", target)
    if assembly or rule["sections"] or rule["op"] in {"material", "solid_body_count"}:
        suffix = ".sldasm" if assembly else ".sldprt"
        return [key for key, m in models.items() if m["document"].lower().endswith(suffix)]
    return list(models)


def _reject(row, code, detail, evidence=()):
    return {**row, "status": "missing", "passed": None, "reasonCode": code, "detail": detail,
            "evidence": list(evidence)}


def _group(row, items, facts):
    """Compare every instance, even when the first one matches."""
    rule = row["rule"]
    if not items:
        return _reject(row, "empty", "未取得有效读数。", facts)
    expected = rule.get("instances")
    if rule["op"] == "count":
        expected = None
    if expected and len(items) != expected:
        return _reject(row, "coverage", f"要求核对 {expected} 个实例，本次定位 {len(items)} 个。", facts)
    if len(items) > 1 and not expected and not rule["group"] and not row.get("scopeVerified"):
        return _reject(row, "ambiguous", "存在多个候选，需明确对象组和实例范围。", facts)
    if len(items) > 1 and len({(i["unit"], i["document"]) for i in items}) != 1:
        return _reject(row, "scope", "实例属于不同文档或量纲。", facts)
    results = [measured_acceptance(row, item) for item in items]
    result = {**results[0], "evidence": facts}
    if len(results) > 1:
        states = [r["passed"] for r in results]
        passed = False if False in states else None if None in states else True
        result.update(actual=[r["actual"] for r in results], passed=passed,
                      status="failed" if passed is False else "passed" if passed else "missing",
                      measurement=f"逐项核对 {len(results)} 个实例，{states.count(False)} 个不符。",
                      instancesChecked=[{"actual": r["actual"], "passed": r["passed"],
                                         "measurement": r["measurement"]} for r in results])
    if result["passed"] is None:
        result.update(reasonCode="comparison", detail="已取得读数，请核对规格、单位依据或公差量纲。")
    return result


def _relation(row, facts):
    op = row["rule"]["op"]
    def verdict(passed, actual, method):
        return {**row, "status": "passed" if passed else "failed", "passed": passed, "actual": actual,
                "unit": "", "measurement": method, "document": facts[0]["document"], "evidence": facts}

    if re.search("不|非|禁止", row["specification"]):
        return _reject(row, "negation", "该否定关系没有对应的确定性检查。", facts)
    if op in {"parallel", "perpendicular"}:
        vectors = [f["vector"] for f in facts if f.get("vector")]
        if len(vectors) == len(facts) == 2 and all(len(v) == 3 for v in vectors):
            a, b = vectors
            length = math.hypot(*a) * math.hypot(*b)
            if length:
                cosine = abs(sum(x*y for x, y in zip(a, b))) / length
                angle = math.degrees(math.acos(min(1, cosine)))
                normals = sum(f.get("role") == "normal" for f in facts)
                wanted = 90 if (op == "perpendicular") != (normals == 1) else 0
                tol = row["rule"]["tolerance"] if row["rule"]["toleranceUnit"] == "deg" else 0
                return verdict(_near(angle, wanted, tol or 0), f"{angle:.6g}°", "实测轴向或平面法向夹角")
    if op == "coplanar":
        coords = [f for f in facts if f["kind"] == "平面几何" and (f["role"] or "").startswith("position_")]
        if len(coords) >= 2 and len({f["role"] for f in coords}) == 1:
            values = [f["actual"] for f in coords]
            gap = max(values) - min(values)
            tol = _quantify(row["rule"]["tolerance"] or 0, row["rule"]["toleranceUnit"] or "mm", "mm")
            if tol is not None:
                return verdict(_near(gap, 0, tol), f"{gap:g} mm", "平行面沿法向的最大间距")
    if op == "coaxial":
        axes = {f["entity"]: f for f in facts if f.get("axisPoint") and f.get("entity")}
        if len(axes) >= 2 and (not row["rule"]["instances"] or len(axes) == row["rule"]["instances"]):
            first, *rest = axes.values()
            axis = first["vector"]
            origin = first["axisPoint"]
            tol = _quantify(row["rule"]["tolerance"] or 0, row["rule"]["toleranceUnit"] or "mm", "mm")
            if tol is not None:
                for other in rest:
                    dot = abs(sum(x*y for x, y in zip(axis, other["vector"])))
                    offset = [x-y for x, y in zip(origin, other["axisPoint"])]
                    along = sum(x*y for x, y in zip(offset, axis))
                    gap = math.hypot(*(x-along*y for x, y in zip(offset, axis)))
                    if not _near(dot, 1, 1e-8) or not _near(gap, 0, tol):
                        return verdict(False, "轴线不重合", "比较圆柱轴线方向和垂直偏移")
                return verdict(True, "轴线重合", "比较圆柱轴线方向和垂直偏移")
    if op == "grid":
        points = [tuple(f["actual"]) for f in facts if f["role"] == "point"]
        if row["rule"]["instances"] and len(points) != row["rule"]["instances"]:
            return _reject(row, "coverage", "孔位组合未完整覆盖指定数量。", facts)
        if len(points) >= 4 and len(set(points)) == len(points):
            axes = [{p[i] for p in points} for i in range(3)]
            if "正负组合" in row["specification"]:
                named = set(re.findall(r"[XYZ]", row["specification"].upper()))
                indices = [i for i, axis in enumerate("XYZ") if axis in named]
                if not indices:
                    indices = [i for i, values in enumerate(axes) if len(values) > 1]
                if len(indices) != 2 or len(points) != 4 or any(len(a) != 1 for i, a in enumerate(axes) if i not in indices):
                    return _reject(row, "coverage", "需确认同一端面上的四个孔心和两个组合轴。", facts)
                signs = {tuple(p[i] > 0 for i in indices) for p in points if all(p[i] != 0 for i in indices)}
                return verdict(len(signs) == 4, points, "按孔心原始坐标核对四种正负组合")
            if sum(len(a) > 1 for a in axes) == 2:
                return verdict(math.prod(map(len, axes)) == len(points), points, "检查同一端面的孔心是否覆盖全部行列组合")
    return _reject(row, "geometry", "需要同一成品上可计算该关系的轴线、端面或孔口证据。", facts)


def _item(fact, value, unit, method):
    return {"actual": value, "unit": unit, "measurement": method, "document": fact["document"]}


def _diameter_role(row):
    name = row["parameter"]
    if re.search("内径|孔径|孔直径|孔.*内半径", name):
        return "hole"
    if re.search("外径|外圆直径|外半径", name):
        return "boss"
    return None


def evaluate(row, groups, actuals, models):
    """Groups are (operator, reading IDs) for separate instances. All inputs come from the fact store."""
    rule = row["rule"]
    op, axis = rule["op"], rule["axis"]
    if op in HOLE_PATTERNS:
        return automatic(row, actuals, models) or _reject(row, "coverage", "需完整定位同组平行孔的轴心。")
    ids = list(dict.fromkeys(key for _, keys in groups for key in keys))
    if not ids or any(key not in actuals for key in ids):
        return _reject(row, "unknown_id", "读数编号无效或为空。")
    facts = [actuals[key] for key in ids]
    documents = {f["model"] for f in facts}
    if len(documents) != 1 or not documents.issubset(model_scope(rule, models)):
        return _reject(row, "scope", "读数不属于指定模型或跨文档。", facts)
    model = models[facts[0]["model"]]
    if any(f["kind"] in {"文件属性", "原生方程表达式", "原生草图"} for f in facts):
        return _reject(row, "source", "成品几何必须使用成品回读证据。", facts)
    if (op in {"count", "grid", "through"} or rule["instances"] or len(groups) > 1) and model.get("incomplete"):
        return _reject(row, "incomplete", "几何枚举被截断或读取失败，无法确认完整性。", facts)
    if op in {"parallel", "perpendicular", "coaxial", "coplanar", "grid", "relation"}:
        return _relation(row, facts)
    if op == "count" and all(f["kind"] == "平面几何" and f["role"] == "normal" for f in facts):
        if not re.search("平面|顶面|端面", row["parameter"]) or not model.get("completePlanes"):
            return _reject(row, "coverage", "需要完整的成品平面枚举。", facts)
        names = {f.get("feature") for f in facts}
        normals = {tuple(f["vector"]) for f in facts}
        selected = [f for f in actuals.values() if f["model"] == model["model"] and f["role"] == "normal"
                    and f.get("feature") in names and tuple(f["vector"]) in normals]
        if not all(names) or len(normals) != 1 or len(selected) != len(facts):
            return _reject(row, "coverage", "未覆盖特征内全部同向平面。", facts)
        return _group(row, [_item(facts[0], len(selected), "count", "按特征和同向平面 ID 去重")], facts)
    if op == "count" and "圆角" in row["parameter"] and all(f.get("wall") == "fillet" for f in facts):
        if not model.get("completeTopology") or not all(f.get("feature") and f.get("entity") for f in facts):
            return _reject(row, "coverage", "圆角所属特征或枚举不完整。", facts)
        names = {f["feature"] for f in facts}
        faces = [f for f in actuals.values() if f["model"] == model["model"] and f.get("wall") == "fillet"
                 and f.get("feature") in names]
        if len(faces) != len(facts) or len({tuple(f.get("axisPoint", ())) for f in faces}) != len(faces):
            return _reject(row, "coverage", "圆角存在分裂面或未覆盖的实例。", facts)
        return _group(row, [_item(facts[0], len(faces), "count", "按完整圆角特征的独立圆柱轴线计数")], facts)
    if (op == "through" and "键槽" in (rule["group"] or "") + row["parameter"]) or (
            op == "count" and rule["role"] == "keyway_count" and any(f.get("wall") for f in facts)):
        return _reject(row, "slot", "需核对键槽两端开口、槽壁及槽内贯穿路径。", facts)
    if op == "through" or (op == "count" and any(f.get("wall") for f in facts)):
        return _bores(row, facts, model, actuals)
    if op in {"diameter", "radius"}:
        wall = _diameter_role(row)
        if wall and any(f.get("wall") and f["wall"] != wall for f in facts):
            return _reject(row, "role", "内孔和外圆的测量对象不一致。", facts)
        selected = {f["entity"] for f in facts if f.get("wall") and f.get("entity")}
        features = model.get("locators", {}).get(row["id"], [])
        if features:
            full = {f["entity"] for f in actuals.values() if f["model"] == model["model"]
                    and f.get("wall") and (not wall or f["wall"] == wall) and f.get("feature") in features}
            if full and selected != full:
                return _reject(row, "coverage", "必须逐一核对定位特征的所有圆柱面。", facts)
    if op in {"diameter", "radius", "position"} and any(operation == "read" and len(keys) != 1
                                                      for operation, keys in groups):
        return _reject(row, "group", "每个实例需要独立的 read 动作。", facts)
    if len(groups) > 1 and len({tuple(sorted(keys)) for _, keys in groups}) != len(groups):
        return _reject(row, "duplicate", "重复引用同一组证据，无法作为多个实例。", facts)
    items = []
    for operation, keys in groups:
        if not keys or len(keys) != len(set(keys)):
            return _reject(row, "duplicate", "单个算式不得重复使用同一读数。", facts)
        inputs = [actuals[k] for k in keys]
        first = inputs[0]
        value, unit, method = first["actual"], first["unit"], first["measurement"]
        role = first["role"]
        if op in {"material", "mass", "component_count", "solid_body_count", "mate_count", "volume_mm3",
                  "interference", "bbox", "dimension"}:
            if operation != "read" or not _matches(rule, first):
                return _reject(row, "role", "读数类型与指定的直接测量方法不一致。", facts)
        if op == "scalar" and any(f["role"] and f["role"].startswith("bbox_") for f in inputs):
            return _reject(row, "scope", "局部尺寸不能使用整模包围盒。", facts)
        if op == "count" and role in {"ray_hits", "bore_openings", "mate_count", "component_count",
                                      "solid_body_count", "feature_count"}:
            return _reject(row, "role", "射线交点和孔口缺口不能作为实例数量。", facts)
        if op == "scalar" and operation == "read" and role in {"axis", "normal", "material", "point", "ray_hits"}:
            return _reject(row, "role", "该读数不能直接作为标量尺寸。", facts)
        if operation == "read" and len(inputs) == 1:
            if (op == "position" and first.get("axisPoint") and first.get("axisIndex") is not None
                    and first["axisIndex"] != "XYZ".index(axis) and re.search("孔心|中心|轴孔", row["parameter"])):
                value = first["axisPoint"]["XYZ".index(axis)]
                method = f"圆柱面 {first['entity']} 轴线的 {axis} 坐标"
            elif op == "position" and role == "point" and axis:
                value = value["XYZ".index(axis)]
                method += f" · {axis} 分量"
            elif op == "radius" and role == "diameter":
                value /= 2
                method += " ÷ 2"
            elif op == "direction" and role in {"slot_side", "direction"}:
                pass
            elif (rule["role"] and role != rule["role"]) or (op == "count" and unit != "count"):
                return _reject(row, "role", f"需要 {rule['role'] or op} 类型的读数。", facts)
            elif op in {"diameter", "radius"} and role != op and first["kind"] != "原生尺寸":
                return _reject(row, "role", "需要直接直径或半径读数。", facts)
            elif role == "slot_side" and op != "slot_side":
                return _reject(row, "role", "槽方位不能代替尺寸。", facts)
        elif operation in {"interval", "midpoint"} and len(inputs) == 2 and axis and (
                (operation == "interval" and op == "interval") or (operation == "midpoint" and op == "position")):
            if not all(f["role"] == f"position_{axis}" and f["unit"] == "mm" for f in inputs):
                return _reject(row, "axis", "边界需要同轴的两处实测坐标。", facts)
            bounds = sorted(f["actual"] for f in inputs)
            value = bounds if operation == "interval" else sum(bounds)/2
            method = f"{axis} 两端坐标 {bounds}" + (" 取中点" if operation == "midpoint" else "")
        else:
            allowed = op == "scalar" or (op == "radius" and operation == "half" and role == "diameter")
            if op == "position" and len(inputs) == 2 and operation in {"sum", "difference"}:
                allowed = role == f"position_{axis}" and inputs[1]["role"] in {None, "length"}
            result = _calculate(operation, inputs) if allowed else None
            if not result or not math.isfinite(result[0]):
                return _reject(row, "operation", f"算子 {operation} 与测项或读数类型不兼容。", facts)
            value, unit = result
            method = f"{operation}({', '.join(keys)})"
        items.append(_item(first, value, unit, method))
    return _group(row, items, facts)


def _matches(rule, fact):
    if rule["op"] == "dimension":
        return fact["kind"] == "原生尺寸" and fact["measurement"].casefold() == rule["dimension"].casefold()
    if rule["op"] == "bbox":
        return fact["role"] == f"bbox_{rule['axis']}"
    return fact["role"] == rule["op"]


def _gear_measurement(row, facts, features):
    """Pair the two end rings by their shared cylindrical faces, including the pattern seed."""
    rule, name = row["rule"], row["parameter"]
    if not re.search(r"齿数|齿宽|齿顶圆|齿根圆|齿.*角间隔|齿.*轴向起点", name):
        return None
    walls = {f["entity"]: f for f in facts if f.get("wall") == "boss" and f.get("entity")}
    pairs = defaultdict(list)
    for arc in facts:
        if arc["role"] != "arc_pattern":
            continue
        ids = [set(adjacent) & walls.keys() for adjacent in arc["ringFaces"]]
        if not all(len(group) == 1 for group in ids):
            continue
        faces = frozenset(next(iter(group)) for group in ids)
        if len(faces) != arc["actual"] or any(abs(walls[key]["actual"] - 2 * arc["radius"]) > 1e-5
                                               for key in faces):
            continue
        axis = arc["axisIndex"]
        offset = tuple(v for i, v in enumerate(arc["center"]) if i != axis)
        pairs[arc["body"], axis, offset, faces].append(arc)
    sections = defaultdict(list)
    for (body, axis, offset, faces), rings in pairs.items():
        if len(rings) != 2:
            continue
        low, high = sorted(r["center"][axis] for r in rings)
        if high > low:
            sections[body, axis, offset, low, high, len(faces)].append((rings[0]["radius"], rings, faces))
    groups = [(key, sorted(group, key=lambda r: r[0])) for key, group in sections.items() if len(group) == 2]
    if len(groups) != 1:
        return None
    (_, axis, _, low, high, count), (root, tip) = groups[0]
    if root[0] >= tip[0] or (features and not any(walls[k].get("feature") in features for k in tip[2] | root[2])):
        return None
    if rule["axis"] and rule["axis"] != "XYZ"[axis]:
        return None
    rings = root[1] + tip[1]
    if name == "齿数" and rule["op"] == "count":
        return _group(row, [_item(tip[1][0], count, "count", "齿顶和齿根两端共圆弧段逐面配对")], rings)
    if rule["instances"] != count:
        return None
    if rule["op"] == "diameter" and re.search("齿顶圆|齿根圆", name):
        selected = tip if "齿顶圆" in name else root
        faces = [walls[key] for key in sorted(selected[2])]
        return _group(row, [_item(f, f["actual"], "mm", f["measurement"]) for f in faces], rings + faces)
    if rule["op"] == "angular_spacing":
        items = [_item(tip[1][0], gap, "deg", f"第 {i+1} 个齿间角") for i, gap in enumerate(tip[1][0]["gaps"])]
        if any(abs(a-b) > 0.001 for a, b in zip(sorted(tip[1][0]["gaps"]), sorted(tip[1][1]["gaps"]))):
            return None
        return _group(row, items, rings)
    if name == "齿宽" and rule["op"] == "scalar":
        return _group(row, [_item(tip[1][0], high-low, "mm", f"圆柱面 {key} 两端圆弧坐标差")
                            for key in sorted(tip[2])], rings)
    if rule["op"] == "relation" and axis == 2 and "起点" in name:
        start = re.fullmatch(r"(Z\s*=\s*[+-]?[\d.]+\s*(?:mm)?)\s*(?:往|向)(上|下)", rule["expected"], re.I)
        if start:
            z = low if start[2] == "上" else high
            result = measured_acceptance({**row, "rule": {**rule, "expected": start[1]}},
                                         _item(tip[1][0], z, "mm", f"逐齿核对两端，Z 范围 {low:g} 至 {high:g} mm"))
            return {**result, "rule": rule, "evidence": rings}
    return None


def _center_measurement(row, facts, features):
    rule = row["rule"]
    if rule["op"] not in {"through", "count"}:
        return None
    bores = [f for f in facts if f["role"] == "shaft_bore_count" and f.get("limits")]
    if len(bores) != 1:
        return None
    bore = bores[0]
    axis = bore["axisIndex"]
    keyway = "键槽" in (rule["group"] or "") + row["parameter"]
    if rule["op"] == "count" and rule["role"] == "keyway_count":
        counts = [f for f in facts if f["role"] == "keyway_count"]
        if len(counts) == 1:
            return _group(row, [_item(counts[0], counts[0]["actual"], "count", counts[0]["measurement"])],
                          [bore, counts[0]])
    point, proof = bore["center"], [bore]
    if keyway:
        slots = [f for f in facts if f["role"] == "slot_side" and f.get("axisIndex") == axis]
        counts = [f for f in facts if f["role"] == "keyway_count" and f["actual"] == 1]
        if len(slots) != 1 or len(counts) != 1 or rule["op"] != "through":
            return None
        point = slots[0]["sectionPoint"]
        proof += slots + counts
    else:
        walls = [f for f in facts if f.get("wall") == "hole" and f.get("entity") in bore["walls"]]
        if not walls or not features or {f.get("feature") for f in walls} != set(features):
            return None
        if not re.search("孔", (rule["group"] or "") + row["parameter"]):
            return None
        proof += walls
    lo, hi = bore["limits"]
    clear = [f for f in facts if f.get("rayAxis") == axis and f["actual"] == 0
             and (f["origin"][axis] < lo if f["direction"][axis] > 0 else f["origin"][axis] > hi)
             and all(abs(point[i] - f["origin"][i]) < 1e-5 for i in range(3) if i != axis)]
    if not clear:
        return None
    proof.append(clear[0])
    if rule["op"] == "count" and rule["role"] in {"through_hole_count", "shaft_bore_count"}:
        return _group(row, [_item(bore, bore["actual"], "count", bore["measurement"])], proof)
    if (rule["op"] != "through" or rule["instances"] not in (None, 1) or signed_direction(row["specification"])
            or re.search("不|非|禁止", row["specification"])):
        return None
    passed = not rule["axis"] or rule["axis"] == "XYZ"[axis]
    return {**row, "status": "passed" if passed else "failed", "passed": passed,
            "actual": f"沿 {'XYZ'[axis]} 贯通", "document": bore["document"], "unit": "",
            "measurement": "核对两端开口、槽壁和槽内轴向射线" if keyway else "核对两端开口、共用孔壁和孔轴射线",
            "evidence": proof}


def _hole_pattern(row, candidates, features):
    walls = [f for f in candidates if f.get("feature") in features and f.get("wall") == "hole"
             and f.get("role") == "diameter"]
    if (len(walls) < 3 or {f["feature"] for f in walls} != set(features)
            or any(not f.get("axisPoint") for f in walls)):
        return None
    axis = walls[0].get("axisIndex")
    if axis not in (0, 1, 2) or any(f.get("axisIndex") != axis for f in walls):
        return None
    if row["rule"]["axis"] and row["rule"]["axis"] != "XYZ"[axis]:
        return None
    points = [tuple(v for i, v in enumerate(f["axisPoint"]) if i != axis) for f in walls]
    if len(set(points)) != len(points):
        return None
    # Derive the center from three well-separated axes, independently of nominal values.
    x, y = points[0]
    offsets = [(a-x, b-y) for a, b in points]
    u, v = max(offsets, key=lambda p: math.hypot(*p))
    s, t = max(offsets, key=lambda p: abs(u*p[1] - v*p[0]))
    det = 2 * (u*t - v*s)
    if abs(det) < 1e-9:
        return None
    a, b = u*u + v*v, s*s + t*t
    cx, cy = (a*t - b*v)/det, (b*u - a*s)/det
    radii = [math.hypot(i-cx, j-cy) for i, j in offsets]
    if row["rule"]["op"] == "hole_circle_diameter":
        values, unit, method = [2*r for r in radii], "mm", "由同组孔轴心测量分度圆直径"
    else:
        if max(radii) - min(radii) > 1e-5:
            return _reject(row, "ambiguous", "孔心不共圆，不能确定相邻夹角基准。", walls)
        angles = sorted(math.degrees(math.atan2(j-cy, i-cx)) for i, j in offsets)
        values = [b-a for a, b in zip(angles, angles[1:] + [angles[0]+360])]
        unit, method = "deg", "由孔心极角依次计算相邻夹角（含首尾）"
    return _group(row, [_item(f, value, unit, method) for f, value in zip(walls, values)], walls)


def _feature_span(row, facts, model, feature):
    """Identify endpoints solely by the bound feature and direction, before comparing the nominal."""
    rule = row["rule"]
    if rule.get("instances") not in (None, 1):
        return None
    local = [f for f in facts if f.get("feature") == feature]
    if len({f.get("body") for f in local if f.get("body")}) > 1:
        return None
    axis = rule.get("axis")
    candidates = []
    if model.get("completePlanes") and axis:
        planes = [f for f in local if f["kind"] == "平面几何" and f["role"] == f"position_{axis}"
                  and f["unit"] == "mm"]
        # A cut can split a side into coplanar faces. Do not guess among multiple steps.
        sides = {(p["actual"], p.get("normalSign")): p for p in planes}
        if len(sides) == 2:
            lower, upper = sorted(sides.values(), key=lambda p: p["actual"])
            if lower.get("normalSign") == -1 and upper.get("normalSign") == 1:
                candidates.append((axis, lower["actual"], upper["actual"], [lower, upper], "相对外平面"))

    # A merged cylindrical boss may own only its top plane. Both closed rims
    # belong to the same measured outer wall, including the rim at its base.
    walls = [f for f in local if f.get("wall") == "boss"]
    if model.get("completeTopology") and len(walls) == 1 and walls[0].get("rimBounds"):
        wall = walls[0]
        direction = "XYZ"[wall["axisIndex"]]
        if direction == axis or (not axis and (rule.get("measurementType") == "feature_height"
                                              or re.search("厚|高|轴向", row["parameter"]))):
            lo, hi = wall["rimBounds"]
            candidates.append((direction, lo, hi, [wall], "外圆柱面两端圆边"))
    if not candidates:
        return None
    direction, lo, hi, evidence, method = candidates[0]
    if (not math.isfinite(hi - lo) or hi <= lo or
            any((d, a, b) != (direction, lo, hi) for d, a, b, _, _ in candidates[1:])):
        return None
    label = f"{feature} · {direction} 向{method}（{lo:g} 至 {hi:g} mm），跨度 {hi-lo:g} mm"
    return _group(row, [_item(evidence[0], hi - lo, "mm", label)], evidence)


def _local_measurement(row, candidates, model, features):
    rule = row["rule"]
    if (not features or not all(features) or model.get("incomplete")
            or row.get("frame") in {"assembly", "motion"}):
        return None
    method = rule.get("measurementType") or _measurement_type(row)
    if method in {"feature_span", "feature_height"} and len(features) == 1:
        return _feature_span(row, candidates, model, features[0])
    axis = rule.get("axis")
    if not axis or not model.get("completePlanes"):
        return None
    planes = [f for f in candidates if f.get("feature") in features and f["kind"] == "平面几何"
              and f["role"] == f"position_{axis}" and f["unit"] == "mm"]
    if method == "distance" and len(features) == 2 and len(planes) == 2:
        if {p["feature"] for p in planes} == set(features):
            result = _calculate("distance", planes)
            if result:
                return _group(row, [_item(planes[0], *result, f"{axis} 向两基准平面间距")], planes)
    if method != "hole_depth" or not model.get("completeTopology") or len(features) != 1:
        return None
    walls = [f for f in candidates if f.get("feature") in features and f.get("wall") == "hole"]
    if len(walls) != (rule.get("instances") or 1) or len(planes) != len(walls):
        return None
    items, evidence = [], []
    for wall in walls:
        if wall.get("axisIndex") != "XYZ".index(axis) or not wall.get("rimBounds"):
            return None
        lo, hi = wall["rimBounds"]
        # Only simple flat-bottomed holes. Do not infer depth from a through bore or stepped wall.
        if not wall.get("body") or not wall.get("axisPoint"):
            return None
        bottoms = [p for p in planes if p.get("body") == wall["body"]
                   and (p["actual"], p.get("normalSign")) in {(lo, 1), (hi, -1)}
                   and p.get("point") and math.hypot(*(p["point"][i] - wall["axisPoint"][i]
                       for i in range(3) if i != wall["axisIndex"])) < wall["actual"] / 2]
        if len(bottoms) != 1:
            return None
        planes = [p for p in planes if p is not bottoms[0]]
        evidence.append(bottoms[0])
        items.append(_item(wall, hi - lo, "mm", f"{axis} 向孔壁 {wall['entity']} 两端圆边坐标差"))
    return _group(row, items, walls + evidence)


def automatic(row, actuals, models):
    rule = row["rule"]
    scope = model_scope(rule, models)
    if len(scope) != 1:
        return None
    model = models[scope[0]]
    features = model.get("locators", {}).get(row["id"], [])
    candidates = [f for f in actuals.values() if f["model"] == scope[0]]
    if rule["op"] == "scalar":
        if result := _local_measurement(row, candidates, model, features):
            return result
    if rule["op"] in HOLE_PATTERNS:
        if features and model.get("completeTopology") and not model.get("incomplete"):
            return _hole_pattern(row, candidates, features)
        return None
    if model.get("completeTopology") and not model.get("incomplete"):
        if result := _gear_measurement(row, candidates, features) or _center_measurement(row, candidates, features):
            return result
    if features and model.get("completePlanes") and not model.get("incomplete") and len(features) == 1:
        positions = [f for f in candidates if f.get("feature") == features[0] and f["kind"] == "平面几何"
                     and f["role"] == f"position_{rule['axis']}"]
        if rule["op"] == "interval" and len(positions) == 2:
            return evaluate(row, [("interval", [f["id"] for f in positions])], actuals, models)
        if rule["op"] == "position" and len(positions) == 1 and "槽底" in row["parameter"]:
            return evaluate(row, [("read", [positions[0]["id"]])], actuals, models)
    if rule["op"] == "radial_extension":
        slots = [f for f in candidates if f["role"] == "slot_side" and f.get("depth") is not None]
        if len(slots) == 1 and model.get("completeTopology") and not model.get("incomplete"):
            slot = slots[0]
            return _group(row, [_item(slot, slot["depth"], "mm", "槽底距轴减去实测孔半径，横向射线确认两侧壁")], slots)
    if rule["op"] in {"bbox", "mass", "material", "component_count", "mate_count", "solid_body_count",
                      "volume_mm3", "dimension", "interference", "angular_spacing", "slot_side"}:
        selected = [f["id"] for f in candidates if _matches(rule, f)]
        if len(selected) == 1:
            return evaluate(row, [("read", selected)], actuals, models)
    if features and rule["op"] == "position" and rule["axis"] and re.search("孔心|孔.*中心|轴孔", row["parameter"]):
        coords = [f["id"] for f in candidates if f.get("feature") in features and f.get("wall") == "hole"
                  and f.get("axisPoint") and f.get("axisIndex") is not None
                  and f["axisIndex"] != "XYZ".index(rule["axis"])]
        if coords and len(coords) == (rule["instances"] or 1):
            return evaluate(row, [("read", [key]) for key in coords], actuals, models)
    if features and rule["op"] in {"radius", "diameter", "through", "count", "coaxial", "grid"}:
        wall = _diameter_role(row) if rule["op"] in {"diameter", "radius"} else None
        if rule["op"] == "through" or (rule["op"] == "count" and "孔" in row["parameter"]):
            wall = "hole"
        walls = [f for f in candidates if f.get("feature") in features and f.get("wall")
                 and (not wall or f["wall"] == wall)]
        if not walls or {f["feature"] for f in walls} != set(features):
            return None
        if (rule["op"] == "coaxial" and len(walls) == 1 and model.get("completeTopology")
                and not model.get("incomplete") and rule["instances"] in (None, 2)):
            # A two-feature comparison can be attached to the second feature only.
            axes = [f for f in candidates if f.get("wall") in {"hole", "boss"} and f.get("axisPoint")]
            # A through bore is not one of two explicitly named external surfaces.
            sides = re.split(r"与|和|及", row["parameter"])
            if (len(sides) == 2 and all(re.search("凸台|轴段|外圆|圆盘|主盘", side) for side in sides)
                    and not re.search("孔|内径|内壁", row["parameter"])):
                axes = [f for f in axes if f["wall"] == "boss"]
            if (len(axes) == 2 and len({f.get("feature") for f in axes}) == 2
                    and all(f.get("feature") for f in axes) and walls[0] in axes):
                return evaluate(row, [("relation", [f["id"] for f in axes])], actuals, models)
        if rule["op"] == "grid":
            if not model.get("completeTopology") or not all(w.get("rims") for w in walls):
                return None
            ids = {w["rims"][0] for w in walls}
            points = [f["id"] for f in candidates if f["role"] == "point" and f.get("entity") in ids]
            if len(points) != len(walls):
                return None
            return evaluate(row, [("relation", points)], actuals, models)
        if rule["op"] in {"diameter", "radius"} and not rule["instances"] and len(walls) > 1:
            row = {**row, "scopeVerified": True}
        return evaluate(row, [("read", [f["id"]]) for f in walls], actuals, models)
    return None


def _bores(row, facts, model, actuals):
    """Closed native rims, independent wall intervals and clear axial paths, scoped to a feature group."""
    walls = [f for f in facts if f.get("wall")]
    if not walls or any(f["wall"] != "hole" or not f.get("rimBounds") for f in walls):
        return _reject(row, "rims", "需选取带两端闭合孔口的完整内圆柱面。", facts)
    features = {f.get("feature") for f in walls}
    if not all(features) or not model.get("completeTopology"):
        return _reject(row, "incomplete", "未完整取得孔壁和孔口的特征归属。", facts)
    candidates = [f for f in actuals.values() if f["model"] == model["model"]]
    all_walls = {f["id"] for f in candidates if f.get("feature") in features and f.get("wall") == "hole"}
    if all_walls != {f["id"] for f in walls}:
        return _reject(row, "coverage", "仍有同特征的孔段未核对。", facts)
    intervals = defaultdict(list)
    evidence = list(walls)
    for wall in walls:
        axis = wall["axisIndex"]
        offset = tuple(round(x, 5) for i, x in enumerate(wall["axisPoint"]) if i != axis)
        lo, hi = wall["rimBounds"]
        rays = [f for f in candidates if f.get("rayAxis") == axis and f.get("actual") == 0
                and math.dist(offset, [x for i, x in enumerate(f["origin"]) if i != axis]) < 1e-5
                and (f["origin"][axis] < lo if f["direction"][axis] > 0 else f["origin"][axis] > hi)]
        if not rays:
            return _reject(row, "ray", "需要从孔口外沿孔轴贯穿两端的无阻挡射线。", facts)
        if rays[0] not in evidence:
            evidence.append(rays[0])
        intervals[axis, offset].append((lo, hi))
    count = 0
    for segments in intervals.values():
        end = -math.inf
        for lo, hi in sorted(segments):
            if lo > end + 1e-5:
                count += 1
            end = max(end, hi)
    if row["rule"]["op"] == "count":
        if not re.search(r"通孔|轴孔|贯穿孔|孔(?:数|个数|实例数)", row["parameter"]) or "盲孔" in row["parameter"]:
            return _reject(row, "role", "孔段计数仅用于直通孔。", evidence)
        return _group(row, [_item(walls[0], count, "count", "按孔轴和独立材料区间去重")], evidence)
    expected_axis = row["rule"]["axis"]
    if row["rule"]["instances"] and count != row["rule"]["instances"]:
        return _reject(row, "coverage", f"只确认 {count} 处贯通路径，请核对范围。", evidence)
    if signed_direction(row["specification"]) or re.search("不|非|禁止", row["specification"]):
        return _reject(row, "direction", "贯通路径无法证明切入方向或否定条件。", evidence)
    passed = all(not expected_axis or "XYZ"[w["axisIndex"]] == expected_axis for w in walls)
    return {**row, "status": "passed" if passed else "failed", "passed": passed,
            "actual": f"{count} 处贯通", "unit": "", "document": walls[0]["document"],
            "measurement": "核对内圆柱面、两端孔口及轴向射线", "evidence": evidence}
