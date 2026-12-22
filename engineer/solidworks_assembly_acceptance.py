"""Static interface checks on pinned component versions and measured assembly transforms."""
import math
import re
from collections import Counter
from pathlib import PureWindowsPath

from solidworks_inspection_skills import requires_pose
from solidworks_measurement_engine import _near, _quantify, _reject, measured_acceptance


def bind_assembly(raw, reference, models, manifest):
    rows = (raw.get("assembly") or {}).get("instances") or []
    expected = {m["part"]: m for m in models.values() if m.get("part")}
    quantities = {p["id"]: p.get("quantity", 1) for p in manifest.get("parts", ())}
    dependencies = {PureWindowsPath(item["path"]): item["digest"] for item in reference.get("dependencies", ())}
    paths = {PureWindowsPath(m["path"]): key for key, m in expected.items()}
    if not rows or quantities.keys() != expected.keys() or len(paths) != len(expected):
        return [], "组件清单或零件版本不完整。"
    instances = []
    for instance in rows:
        path = PureWindowsPath(instance.get("file_path") or "")
        part = paths.get(path)
        if not part or dependencies.get(path) != expected[part]["snapshot"] or not instance.get("name"):
            return [], "总装引用的文件与采集版本不一致。"
        instances.append({**instance, "part": part, "snapshot": dependencies[path]})
    if Counter(i["part"] for i in instances) != quantities or len({i["name"] for i in instances}) != len(rows):
        return [], "总装实例名称或数量与零件清单不一致。"
    return instances, None


def check_component_group(row, models, jobs):
    """Count verified occurrences, never the number of files or planned quantities."""
    group = re.sub(r"实例(?:总数|数量|数)$", "", row["parameter"]).strip()
    parts = {key for key, job in jobs.items() if group and group in (
        *job.get("instance_groups", ()), *job.get("targets", ()), key)}
    assemblies = [m for m in models.values() if m.get("instances")]
    if not parts or len(assemblies) != 1:
        return _reject(row, "assembly_scope", f"未能从装配清单唯一确定「{group}」的成员。")
    assembly = assemblies[0]
    members = [i for i in assembly["instances"] if i["part"] in parts]
    if not members or any(i.get("suppressed") is not False for i in members):
        return _reject(row, "component_state", "无法核对组内全部实例的抑制状态。")
    evidence = [{"model": assembly["model"], "snapshot": assembly["snapshot"], "instance": i["name"],
                 "id": f'{assembly["model"]}:{i["name"]}', "measurement": "装配树成员", "actual": 1,
                 "unit": "count", "part": i["part"]} for i in members]
    return measured_acceptance(row, {"document": assembly["document"], "actual": len(members),
                                     "unit": "count", "measurement": f"按装配树中「{group}」的实例名去重",
                                     "evidence": evidence})


def _shoulder(planes, facts, axis):
    """Require a unique interior face at the shared rim of two coaxial steps."""
    cylinders = [f for f in facts if f.get("wall") in {"boss", "hole"} and f.get("axisIndex") == axis
                 and f.get("rimBounds") and f.get("axisPoint") and not f.get("fitted")]
    candidates = []
    for plane in planes:
        coord = plane["point"][axis]
        for a in cylinders:
            if not _near(a["rimBounds"][1], coord, 1e-5):
                continue
            for b in cylinders:
                if (a["wall"] != b["wall"] or not _near(b["rimBounds"][0], coord, 1e-5)
                        or _near(a["actual"], b["actual"], 1e-5)
                        or plane.get("feature") not in {a.get("feature"), b.get("feature")}
                        or not a.get("body") or a["body"] != b.get("body")
                        or any(abs(a["axisPoint"][j]-b["axisPoint"][j]) > 1e-5 for j in range(3) if j != axis)):
                    continue
                candidates.append({**plane, "supportingRims": [a["id"], b["id"]]})
    return candidates[0] if len(candidates) == 1 else None


def _dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def _transform(instance, point, vector):
    data = instance.get("transform") or []
    if len(data) != 16 or not all(isinstance(x, (float, int)) and math.isfinite(x) for x in data):
        return None
    if not _near(data[12], 1, 1e-8):
        return None
    axes = [data[i:i+3] for i in (0, 3, 6)]
    if any(abs(_dot(a, b)-int(i == j)) > 1e-6 for i, a in enumerate(axes) for j, b in enumerate(axes)):
        return None

    def rotate(v):
        return [_dot(v, data[i:9:3]) for i in range(3)]

    direction = rotate(vector)
    length = math.hypot(*direction)
    if length < 1e-9:
        return None
    return [v + 1000*t for v, t in zip(rotate(point), data[9:12])], [v/length for v in direction]


def _entity(side, model, facts):
    selector = side["selector"]
    axis = side.get("axis")
    all_facts = facts
    if locator := side.get("measurement_id"):
        names = model["locators"].get(locator, [])
        facts = [f for f in facts if f.get("feature") in names]
    if selector.startswith("plane_"):
        if not model.get("completePlanes") or not axis:
            return None
        planes = [f for f in facts if f["role"] == "normal" and f.get("point")
                  and abs(f["vector"]["XYZ".index(axis)]) > 0.999999]
        if not planes:
            return None
        if selector == "plane_shoulder":
            return _shoulder(planes, all_facts, "XYZ".index(axis)) if model.get("completeTopology") else None
        extreme = min if selector == "plane_min" else max
        return extreme(planes, key=lambda f: f["point"]["XYZ".index(axis)])
    if not model.get("completeTopology"):
        return None
    cylinders = [f for f in facts if f.get("axisPoint") and f.get("wall") in {"hole", "boss"}
                 and (selector == "axis" or f["wall"] == selector)
                 and (not axis or abs(f["vector"]["XYZ".index(axis)]) > 0.999999)]
    if not cylinders:
        return None
    first = cylinders[0]
    for other in cylinders[1:]:
        if (math.dist(first["axisPoint"], other["axisPoint"]) > 1e-6
                or abs(_dot(first["vector"], other["vector"])) < 0.99999999
                or selector != "axis" and abs(first["actual"]-other["actual"]) > 1e-6):
            return None
    return first


def _named_parts(parameter, models, ids):
    """Count an embedded alias only if it also occurs independently (活塞 / 活塞杆)."""
    named, spans = set(), []
    for model in models.values():
        part = model.get("part")
        if part not in ids:
            continue
        if re.search(r"(?<!\w)" + re.escape(part) + r"(?!\w)", parameter, re.ASCII):
            named.add(part)
        for alias in model.get("targets", ()):
            if len(alias) > 1 and alias != part:
                spans.extend((m.start(), m.end(), part) for m in re.finditer(re.escape(alias), parameter))
    for start, end, part in spans:
        if not any(a <= start and end <= b and b - a > end - start for a, b, _ in spans):
            named.add(part)
    return named


def interface_problem(row, binding, *, at_pose=False):
    """Use the same measurement semantics at planning time and on actual saved geometry."""
    op = binding["operation"]
    rule = row["rule"]
    text = row["parameter"] if row.get("constraint") else row["parameter"] + row["specification"]
    if (re.search("过盈配合|禁止|不得|不重合|不贴合", row["parameter"] + row["specification"])
            or re.search("自由度", text)
            or (op != "axial_fixed" and re.search("轴向固定|轴向锁定", row["parameter"]))
            or (not at_pose and requires_pose(row))):
        return "静态测量不能独立证明复合约束或运动状态。"
    patterns = {"axial_fixed": "轴向固定|轴向锁定", "plane_position": "坐标|位置|起点|终点|端面|轴肩|台肩|杆端|末端", "diametral_clearance": "直径间隙|直径差|孔轴间隙", "radial_clearance": "径向间隙|单边间隙",
                "coaxial": "同轴|同心|共轴", "coplanar": "齐平|共面|重合|贴合",
                "plane_distance": "间距|距离|间隙|间隔", "parallel": "平行", "perpendicular": "垂直|正交"}
    if (not re.search(patterns[op], text) or rule.get("instances") not in (None, 1)
            or (op == "plane_distance" and re.search("直径间隙|径向间隙|单边间隙|孔轴间隙", text))):
        return "关系类型与原始测项不符，或未覆盖全部实例。"
    sides = [s for s in (binding["left"], binding.get("right")) if s]
    if op in {"plane_position", "coplanar", "axial_fixed", "plane_distance"} and any(
            not side.get("axis") or not side["selector"].startswith("plane_") for side in sides):
        return "端面关系需要绑定平面和局部轴。"
    if op == "coaxial" and any(side["selector"].startswith("plane_") for side in sides):
        return "同轴关系需要两侧的轴线或圆柱面。"
    if op == "plane_position" and not rule.get("axis"):
        return "端面绝对坐标需要装配坐标轴。"
    if len(sides) == 2 and sides[0]["part"] == sides[1]["part"] and (
            not sides[0].get("instance") or not sides[1].get("instance")
            or sides[0]["instance"] == sides[1]["instance"]):
        return "同一零件的跨实例关系需要两个不同的实例名。"
    return None


def check_interface(row, binding, actuals, models, *, at_pose=False):
    op = binding["operation"]
    rule = row["rule"]
    evidence, geometry = [], []

    def gap(detail, code="interface"):
        return _reject(row, code, detail, evidence)

    if problem := interface_problem(row, binding, at_pose=at_pose):
        return gap(problem)
    if op == "coaxial":
        # A single interface must not certify a whole list of distinct part IDs.
        declared = {m["part"] for m in models.values() if m.get("part")}
        pair = {binding["left"]["part"], binding["right"]["part"]}
        for group in re.findall(r"[A-Za-z][\w-]*(?:\s*[/、]\s*[A-Za-z][\w-]*)+", row.get("quote", ""), re.ASCII):
            ids = set(re.split(r"\s*[/、]\s*", group)) & declared
            if not (ids & pair and ids - pair):
                continue
            named = _named_parts(row["parameter"], models, ids)
            if len(named) != 1 or not named <= pair:
                return gap("来源中有多个零件，仅绑定其中一对。请拆分每一对同轴关系。", "coverage")
    assemblies = [m for m in models.values() if m.get("instances")]
    if len(assemblies) != 1:
        return gap("无法唯一核对装配引用、数量和零件版本。")
    assembly = assemblies[0]
    restrained = {}
    for side in filter(None, (binding["left"], binding.get("right"))):
        selected = [m for m in models.values() if m.get("part") == side["part"]]
        matches = [i for i in assembly["instances"] if i["part"] == side["part"]
                   and (not side.get("instance") or side["instance"] == i["name"])]
        if len(selected) != 1 or len(matches) != 1:
            return gap("需唯一确定零件和装配实例，多个实例须分别绑定。")
        model, instance = selected[0], matches[0]
        local, used = model.get("configuration"), instance.get("configuration")
        if not local or not used or used != local:
            return gap(f"{instance['name']} 配置未匹配，零件「{local or '未读取'}」，装配引用「{used or '未读取'}」。",
                       "configuration")
        if instance.get("suppressed") is not False or instance.get("dirty") is not False:
            return gap(f"{instance['name']} 的抑制状态为 {instance.get('suppressed')}，未保存标记为 {instance.get('dirty')}。",
                       "component_state")
        if op == "axial_fixed":
            local_axis = side.get("axis")
            vector = [int(k == local_axis) for k in "XYZ"]
            transformed = _transform(instance, (0, 0, 0), vector)
            if not transformed:
                return gap("无法将端面方向转换为总装坐标。", "axial_fixed")
            restrained[instance["name"]] = transformed[1]
            continue
        fact = _entity(side, model, [f for f in actuals.values() if f["model"] == model["model"]])
        if not fact or model.get("incomplete"):
            return gap("缺少完整且唯一的圆柱面或端面，请核对局部轴与特征定位。")
        evidence.append({**fact, "instance": instance["name"], "assemblySnapshot": assembly["snapshot"],
                         "transform": instance.get("transform")})
        if not op.endswith("clearance"):
            transformed = _transform(instance, fact.get("axisPoint") or fact.get("point"), fact["vector"])
            if not transformed:
                return gap("无法取得可靠的组件刚体变换。")
            geometry.append(transformed)
    if op == "axial_fixed":
        if len(restrained) != 2:
            return gap("轴向固定必须绑定两个不同实例。", "axial_fixed")
        axis = row.get("axis") or rule.get("axis")
        expected = [int(k == axis) for k in "XYZ"] if axis else next(iter(restrained.values()))
        if any(abs(_dot(expected, normal)) < 0.99999999 for normal in restrained.values()):
            return gap("两实例的局部端面方向与装配轴不一致。", "axial_fixed")
        for mate in assembly.get("mates", []):
            normals = mate.get("planeNormals") or []
            if (mate.get("type") != "coincident" or mate.get("suppressed") is not False
                    or mate.get("error") or set(mate.get("components", [])) != set(restrained)
                    or len(normals) != 2 or not all(n and len(n) == 3 and
                    math.isclose(abs(_dot(expected, n)), 1, abs_tol=1e-8) for n in normals)):
                continue
            reading = {"id": f'{assembly["model"]}:mate:{mate["name"]}', "model": assembly["model"],
                       "snapshot": assembly["snapshot"], "measurement": "原生端面重合配合约束轴向平移",
                       "actual": mate["name"], "unit": "", "mate": mate, "axis": expected}
            return {**row, **{k: reading[k] for k in ("measurement", "actual", "unit")},
                    "document": assembly["document"], "status": "passed", "passed": True, "evidence": [reading]}
        return gap("未读到这两个实例沿指定轴生效的端面重合配合。仅端面贴合不能证明轴向固定。", "axial_fixed")
    if op == "plane_position":
        axis = rule.get("axis")
        point, normal = geometry[0]
        if not axis or abs(normal["XYZ".index(axis)]) < 0.99999999:
            return gap("端面法向与指定装配坐标轴不一致。")
        return measured_acceptance(row, {"actual": point["XYZ".index(axis)], "unit": "mm",
                                        "document": assembly["document"], "evidence": evidence,
                                        "measurement": f"组件端面变换到总装后的 {axis} 坐标"})
    left, right = evidence
    if left["instance"] == right["instance"]:
        return gap("跨件关系需要两个不同实例。")

    def measured(value, method):
        reading = {"actual": value, "unit": "mm", "document": assembly["document"],
                   "measurement": method, "evidence": evidence}
        return measured_acceptance(row, reading)

    if op.endswith("clearance"):
        if left.get("wall") != "hole" or right.get("wall") != "boss":
            return gap("间隙必须取孔径减外径。")
        clearance = left["actual"] - right["actual"]
        return (measured(clearance, "内孔直径减外圆直径") if op == "diametral_clearance"
                else measured(clearance/2, "孔轴直径差的一半"))
    (p, a), (q, b) = geometry
    normals = sum(f["role"] == "normal" for f in evidence)
    angle = math.degrees(math.acos(min(1.0, abs(_dot(a, b)))))
    delta = [u-v for u, v in zip(p, q)]
    distance = abs(_dot(delta, a))
    if op in {"parallel", "perpendicular"}:
        target = 90 if (op == "perpendicular") != (normals == 1) else 0
        value, unit, method = abs(angle-target), "deg", "装配坐标系下角度偏差"
    elif op == "coaxial" and normals == 0:
        value = math.hypot(*(x-_dot(delta, a)*y for x, y in zip(delta, a)))
        unit, method = "mm", "装配坐标系下轴线偏距"
    elif normals == 2 and op in {"coplanar", "plane_distance"}:
        if op == "plane_distance":
            if angle > 1e-5:
                return gap("端面方向不平行，无法按平行基准测距。")
            return measured(distance, "装配坐标系下两平面法向间距")
        value, unit, method = distance, "mm", "装配坐标系下端面偏距"
    else:
        return gap("几何类型与装配关系不一致。")
    tol = _quantify(rule.get("tolerance") or 0, rule.get("toleranceUnit") or unit, unit)
    if tol is None:
        return gap("装配关系公差量纲无法核对。")
    if unit == "mm" and angle > 1e-5:
        value, unit, method, tol = angle, "deg", "装配方向不平行，实测夹角", 1e-5
    passed = _near(value, 0, tol)
    return {**row, "status": "passed" if passed else "failed", "passed": passed, "actual": value,
            "unit": unit, "measurement": method, "document": assembly["document"], "evidence": evidence}
