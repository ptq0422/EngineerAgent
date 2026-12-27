"""Sample a saved mechanism using the native solver. Never write the delivery or synthesize a reading."""

import asyncio
import logging
import math
import re

from solidworks_assembly_acceptance import bind_assembly, check_interface
from solidworks_measurement_engine import _quantify, measured_acceptance
from solidworks_motion_plan import MotionStudy
from solidworks_tools import (
    check_inventory_version,
    check_result,
    open_inspection_copy,
    same_document,
)

logger = logging.getLogger(__name__)

# Solver tracking thresholds, independent of dimensional acceptance tolerances.
MM_EPS = 0.001
DEG_EPS = 0.001
POSE_TIMEOUT = 360


def _rigid(m):
    if not m or len(m) != 16 or not all(math.isfinite(v) for v in m) or abs(m[12] - 1) > 1e-7:
        raise ValueError("缺少有效的实例变换矩阵。")
    if any(
        abs(sum(m[a + k] * m[b + k] for k in range(3)) - (a == b)) > 1e-6
        for a in (0, 3, 6)
        for b in (0, 3, 6)
    ):
        raise ValueError("实例变换不是刚体变换。")
    return m


def _instance(rows, part, name=None):
    found = [i for i in rows if i["part"] == part and (not name or i["name"] == name)]
    if len(found) != 1:
        raise ValueError(f"{part} 需要唯一的装配实例。")
    return found[0]


def _rotate(v, axis, degrees):
    a, b = (axis + 1) % 3, (axis + 2) % 3
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    out = list(v)
    out[a], out[b] = v[a] * c - v[b] * s, v[a] * s + v[b] * c
    return out


def target_pose(study, base, position, lead=0):
    axis = "XYZ".index(study.axis)
    delta = (position - study.initial) * study.direction
    out = list(_rigid(base))
    if study.kind == "linear":
        out[9 + axis] += delta / 1000
    else:
        for k in (0, 3, 6):
            out[k : k + 3] = _rotate(base[k : k + 3], axis, delta)
        offset = [1000 * t - c for t, c in zip(base[9:12], study.pivot_mm)]
        out[9:12] = [(v + c) / 1000 for v, c in zip(_rotate(offset, axis, delta), study.pivot_mm)]
        out[9 + axis] += lead * delta / 360000
    return out


def _angle(before, after, axis):
    # The component basis vectors are rows in a SolidWorks MathTransform.
    a, b = (axis + 1) % 3, (axis + 2) % 3
    dot = sum(before[k + a] * after[k + a] + before[k + b] * after[k + b] for k in (0, 3, 6))
    cross = sum(before[k + a] * after[k + b] - before[k + b] * after[k + a] for k in (0, 3, 6))
    return math.degrees(math.atan2(cross, dot))


def _matches(a, b):
    return (
        math.dist(a[:9], b[:9]) <= math.radians(DEG_EPS) * math.sqrt(2)
        and math.dist(a[9:12], b[9:12]) * 1000 <= MM_EPS
    )


def _mate(mates, kind, names, native_name=None):
    found = [
        m
        for m in mates
        if m.get("type") == kind
        and (native_name is None or m.get("name") == native_name)
        and m.get("suppressed") is False
        and set(m.get("components", ())) == set(names)
    ]
    if len(found) != 1:
        raise ValueError(f"无法唯一核实 {kind} 配合 {native_name or ''} 及两侧组件。")
    return found[0]


def _transmission_plan(study, instances, mates, run, studies):
    """Bind the input, output and a possible shared stop by native instance, not by task order."""
    coupling = run["coupling"]
    follower = run["follower"]
    if study.coupling == "gear":
        num, den = coupling.get("numerator"), coupling.get("denominator")
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (num, den)):
            raise ValueError("原生齿轮副传动比无效。")
        gain = num / den if coupling["components"][0] == run["driver"] else den / num
        limit_type, kind = "limit_angle", "rotary"
    else:
        lead = coupling.get("travel_per_rev_mm")
        if not isinstance(lead, (int, float)) or not math.isfinite(lead) or lead <= 0:
            raise ValueError("传动副没有有效的每转位移。")
        gain = lead / 360
        limit_type, kind = "limit_distance", "linear"
    plan = {
        "input": run["driver"],
        "output": follower,
        "mate": coupling["name"],
        "inputMode": "native_angle" if run.get("limit") or run.get("dimension") else "temporary_angle",
        "requiredSpan": (study.end - study.start) * gain,
        "outputUnit": "deg" if kind == "rotary" else "mm",
    }
    if follower == run["reference"] or study.follower in study.stationary:
        if study.coupling != "screw":
            raise ValueError("从动件与静止件角色冲突。")
        return plan
    candidates = [
        m
        for m in mates
        if m.get("type") == limit_type
        and follower in m.get("components", ())
        and m.get("suppressed") is not True
    ]
    if len(candidates) > 1 or (candidates and candidates[0].get("suppressed") is not False):
        raise ValueError("从动限位存在多个候选或抑制状态不明，不能自动切换。")
    matches = []
    for raw in studies:
        if raw.get("limit") and raw.get("driver") == study.follower and raw.get("kind") == kind:
            other = MotionStudy.model_validate(raw)
            output = _instance(instances, other.driver, other.instance)["name"]
            anchor = _instance(instances, other.reference, other.reference_instance)["name"]
            if output == follower:
                matches.append((other, anchor))
    if not candidates:
        if matches:
            raise ValueError("已登记的从动端限位缺失或被抑制，不能直接驱动传动副。")
        return plan
    bound = candidates[0]
    if len(matches) != 1 or set(bound["components"]) != {follower, matches[0][1]}:
        raise ValueError("请为从动端的原生限位登记唯一的独立行程工况和固定基准。")
    other, anchor = matches[0]
    if anchor == run["driver"] or other.axis != (study.follower_axis or study.axis):
        raise ValueError("从动限位的基准或轴向与传动定义冲突。")
    for key, value in (("minimum", other.start), ("maximum", other.end), ("value", other.initial)):
        if not math.isclose(bound.get(key, math.nan), value + other.datum_offset, rel_tol=0, abs_tol=1e-6):
            raise ValueError(f"从动限位 {bound['name']} 的 {key} 与行程计划不一致。")
    low, high = other.start, other.end
    if plan["requiredSpan"] > high - low + 1e-6:
        raise ValueError("传动要求的从动行程超过原生限位跨度。")

    def within_limits(sign):
        endpoints = [
            other.initial + (v - study.initial) * gain * sign * other.direction
            for v in (study.start, study.end)
        ]
        return min(endpoints) >= low - 1e-6 and max(endpoints) <= high + 1e-6

    signs = (study.follower_direction,) if study.follower_direction else (1, -1)
    if not any(within_limits(sign) for sign in signs):
        raise ValueError("传动目标超出从动限位，请核对传动比、方向及保存初态。")
    plan.update(passiveLimit=bound, ground=anchor, limitStudy=other.name, limitDirection=other.direction)
    return plan


def _binding(study, instances, mates, run, studies=()):
    driver = _instance(instances, study.driver, study.instance)
    fixed = _instance(instances, study.reference, study.reference_instance)
    run.update(driver=driver["name"], reference=fixed["name"])
    names = run.get("driveMates", {})
    if "driveMates" in run:
        if (study.limit or study.drive_mode == "dimension") and not names.get("drive"):
            raise ValueError("缺少已登记的原生驱动名称。")
        if study.coupling and not names.get("coupling"):
            raise ValueError("缺少已登记的原生传动配合名称。")
    if study.limit:
        kind = "limit_distance" if study.kind == "linear" else "limit_angle"
        limit = _mate(mates, kind, (driver["name"], fixed["name"]), names.get("drive"))
        if any(not math.isfinite(limit.get(k, math.nan)) for k in ("minimum", "maximum", "value")):
            raise ValueError("限位配合回读不完整。")
        run["limit"] = {
            **limit,
            "native": {k: limit[k] for k in ("minimum", "maximum", "value")},
            "datumOffset": study.datum_offset,
            **{k: limit[k] - study.datum_offset for k in ("minimum", "maximum", "value")},
        }
        if abs(run["limit"]["value"] - study.initial) > (MM_EPS if study.kind == "linear" else DEG_EPS):
            raise ValueError("原生配合初值与计划不一致，无法建立运动零点。")
        if any(abs(run["limit"][k] - v) > 1e-6 for k, v in (("minimum", study.start), ("maximum", study.end))):
            raise ValueError("原生限位上下界与完整行程不一致。")
    if study.drive_mode == "dimension":
        kind = "distance" if study.kind == "linear" else "angle"
        dimension = _mate(mates, kind, (driver["name"], fixed["name"]), names.get("drive"))
        if not math.isclose(
            dimension.get("value", math.nan), study.initial + study.datum_offset, abs_tol=1e-6
        ):
            raise ValueError("普通尺寸配合值与计划初态不符。")
        run["dimension"] = {**dimension, "datumOffset": study.datum_offset}
    run.update(
        strategy=study.strategy, joint=study.joint, rigidGroup=study.rigid_group, stationary=study.stationary
    )
    lead = 0
    if study.coupling:
        follower = _instance(instances, study.follower, study.follower_instance)
        mate = _mate(mates, study.coupling, (driver["name"], follower["name"]), names.get("coupling"))
        run.update(coupling=mate, follower=follower["name"], axis=study.axis)
        run["transmissionPlan"] = _transmission_plan(study, instances, mates, run, studies)
        run.update(requestedStrategy=study.strategy, strategy="transmission")
        if study.drive_mode == "free":
            run["constraintWarning"] = "传动试驱已使用角度输入，无法据此认定自由运动。"
        if study.coupling == "screw" and (
            follower["name"] == fixed["name"] or study.follower in study.stationary
        ):
            lead = mate["travel_per_rev_mm"] * (-1 if mate["reverse"] else 1)
    return driver, fixed, lead


def _transmission(study, run, before, rows, actual, previous, angle):
    """Compare solved follower travel to the native transmission, including screw relative translation."""
    name = run["follower"]
    initial = _instance(before, study.follower, name)["transform"]
    current = _instance(rows, study.follower, name)["transform"]
    coupling = run["coupling"]
    axis = "XYZ".index(study.follower_axis or study.axis)
    if study.coupling == "gear":
        ratio = coupling["numerator"] / coupling["denominator"]
        if coupling["components"][0] != run["driver"]:
            ratio = 1 / ratio
        increment = _angle(previous, current, axis)
        observed = angle + increment
        expected = (actual - study.initial) * ratio
        unit, eps = "deg", DEG_EPS
    else:
        observed = 1000 * (current[9 + axis] - initial[9 + axis])
        if study.coupling == "screw":
            driver = _instance(rows, study.driver, run["driver"])["transform"]
            start = _instance(before, study.driver, run["driver"])["transform"]
            observed -= 1000 * (driver[9 + axis] - start[9 + axis])
        expected = (actual - study.initial) * coupling["travel_per_rev_mm"] / 360
        unit, eps = "mm", MM_EPS
    wanted = expected * study.follower_direction if study.follower_direction else None
    same_magnitude = abs(abs(observed) - abs(expected)) <= eps
    passed = same_magnitude and (wanted is None or abs(observed - wanted) <= eps)
    reason = None
    if not passed:
        if abs(observed) <= eps and abs(expected) > eps:
            reason = "FOLLOWER_STALLED"
        elif same_magnitude and wanted is not None and observed * wanted < 0:
            reason = "TRANSMISSION_REVERSED"
        else:
            reason = "TRANSMISSION_RATIO"
    return (
        current,
        observed,
        {
            "actual": round(observed, 9),
            "expectedMagnitude": abs(expected),
            "expectedSigned": wanted,
            "unit": unit,
            "passed": passed,
            "code": reason,
            "follower": name,
            "mate": coupling.get("name"),
        },
    )


def verify_follower_limit(run, drive, reading):
    """A re-engaged bound must agree with the independently measured follower transform."""
    policy = run.get("transmissionPlan") or {}
    limit = policy.get("passiveLimit")
    if not limit or drive.get("method") == "initial":
        return
    restored = drive["angular"]["passiveLimit"]
    delta = (restored["value"] - limit["value"]) * policy["limitDirection"]
    reading["limitDelta"] = delta
    if not math.isclose(
        delta, reading["actual"], rel_tol=0, abs_tol=MM_EPS if reading["unit"] == "mm" else DEG_EPS
    ):
        reading.update(passed=False, code="LIMIT_POSE_MISMATCH")


def transmission_failure(reading):
    if reading.get("code") == "LIMIT_POSE_MISMATCH":
        return f"从动限位变化 {reading['limitDelta']:.6g} {reading['unit']}，与组件实测 {reading['actual']:.6g} {reading['unit']} 不一致。"
    label = {
        "FOLLOWER_STALLED": "从动件未响应",
        "TRANSMISSION_REVERSED": "从动方向相反",
        "TRANSMISSION_RATIO": "从动量与传动比不符",
    }.get(reading.get("code"), "传动异常")
    value = reading.get("expectedSigned")
    expected = f"{value:+.6g}" if value is not None else f"幅值 {reading['expectedMagnitude']:.6g}"
    return (
        f"{label}，{reading['follower']} 应为 {expected} {reading['unit']}，"
        f"实测 {reading['actual']:.6g} {reading['unit']}。"
    )


def _report_gap(row, detail):
    return {**row, "status": "missing", "passed": None, "detail": detail, "reasonCode": "motion_state"}


def _check(row, check, run, frames, assembly, study):
    op = check.operation
    if op == "driver_angle" and re.search("初始|初态|起始|零位", row["parameter"]):
        op = "position"
        check = check.model_copy(update={"operation": "position", "at": [study.initial]})
        row = {
            **row,
            "rule": {**row["rule"], "motion": {**(row["rule"].get("motion") or {}), **check.model_dump()}},
        }
    if (
        op == "travel"
        and study.coupling in {"screw", "rack_pinion"}
        and re.search("导程|螺距|每转|每圈|转一圈", row["parameter"])
    ):
        op = "lead"
    doc = assembly["document"]
    unit = run["unit"]
    name = row["parameter"]
    rule = row["rule"]
    axis = rule.get("axis")
    evidence = []

    def item(frame, value, u, method):
        return {
            "id": f"{run['id']}.{frame['index']}.{row['id']}",
            "model": assembly["model"],
            "document": doc,
            "snapshot": assembly["snapshot"],
            "instance": run["driver"],
            "measurement": f"{method} · {frame['actual']:.6g} {unit}",
            "actual": value,
            "unit": u,
        }

    if check.at and re.search("两端|两极限|两个极限|缩回.*伸出|伸出.*缩回", name + rule["expected"]):
        if not {study.start, study.end} <= set(check.at):
            return _report_gap(row, "该项需同时核对两个端点。")
    if op == "limits":
        limit = run.get("limit")
        if not limit or not re.search("限位|范围|区间|行程", name):
            return _report_gap(row, "缺少对应的原生限位。")
        native_range = bool(re.search("原生|配合|面距|净距", name)) and bool(limit.get("native"))
        bounds_source = limit["native"] if native_range else limit
        actual = [bounds_source["minimum"], bounds_source["maximum"]]
        spec = rule["expected"].replace("−", "-").replace("°", "deg")
        match = re.fullmatch(
            r"(?:[A-Za-zθ]+\s*[=＝]\s*)?([+-]?[\d.]+)\s*(mm|deg)?\s*(?:至|到|~|～|—|-|[,，]|\s+)\s*([+-]?[\d.]+)\s*(mm|deg)?",
            spec.strip(),
        )
        if not match:
            return _report_gap(row, "限位上下界需由原文分别给出。")
        lo, u1, hi, u2 = match.groups()
        source_unit = u2 or u1 or (row.get("comparison") or {}).get("unit")
        bounds = [_quantify(lo, u1 or source_unit, unit), _quantify(hi, u2 or source_unit, unit)]
        tol = _quantify(rule.get("tolerance") or 0, rule.get("toleranceUnit") or unit, unit)
        if tol is None or None in bounds:
            return _report_gap(row, "限位量纲不一致。")
        passed = all(abs(a - b) <= tol + 1e-8 for a, b in zip(actual, bounds))
        return {
            **row,
            "passed": passed,
            "status": "passed" if passed else "failed",
            "actual": actual,
            "unit": unit,
            "document": doc,
            "measurement": (f"原生配合 {limit['name']} 上下界，初值 {bounds_source['value']:g} {unit}"
                            if native_range else f"原生配合 {limit['name']} 的上下界，已减去基准偏移 {study.datum_offset:g} {unit}"),
            "evidence": [
                {
                    "id": run["id"] + ".limit",
                    "model": assembly["model"],
                    "snapshot": assembly["snapshot"],
                    "measurement": limit["name"],
                    "actual": actual,
                    "unit": unit,
                }
            ],
        }
    picked = [f for f in frames if not check.at or any(abs(f["target"] - p) < 1e-8 for p in check.at)]
    required = sorted(set(check.at)) if check.at else study.positions()
    missing = [v for v in required if not any(abs(f["target"] - v) < 1e-8 for f in picked)]
    # A failed follower is measured evidence for a transmission check. It cannot
    # certify the requested pose for clearance, interference or dimension checks.
    checking_link = op in {"lead", "ratio", "follower_travel"}
    missed = [
        f for f in picked if not (f.get("driverReached", f["reached"]) if checking_link else f["reached"])
    ]
    if missing or missed:
        reasons = [f"本项到位 {len(picked) - len(missed)}/{len(required)}"]
        if missed:
            reasons.append(_miss_detail(missed[0], unit))
        if missing:
            positions = "、".join(f"{v:g}" for v in missing[:5])
            suffix = f" 等共 {len(missing)} 处" if len(missing) > 5 else ""
            reasons.append(f"未采样 {positions} {unit}{suffix}")
            if not missed and (run.get("stopped") or run.get("error")):
                reasons.append(run.get("stopped") or run["error"])
        return _report_gap(row, "，".join(reasons) + "。")
    if op in ("travel", "driver_angle", "position", "lead", "ratio", "follower_travel") and (
        run.get("unverifiedDatum") or run.get("initialErrors")
    ):
        return _report_gap(row, "未核实运动坐标零点，不能以计划值代替实测位移。")
    if run.get("transmissionPlan") and re.search("自由转动|自由旋转|自由滑动|不受约束", name):
        return _report_gap(row, "该工况由角度配合驱动，仅能验证采样姿态和随动，不能证明自由运动。")
    if op == "travel" and re.search("限位|最大允许|机械极限", name) and not run.get("limit"):
        return _report_gap(row, "采样跨度无法证明原生机械限位。")
    if op in {"lead", "ratio", "follower_travel"}:
        if not study.coupling or len(picked) < 2 or not all(f.get("transmission") for f in picked):
            return _report_gap(row, "缺少主从件的实测传动记录。")
        first, last = picked[0], picked[-1]
        if op == "lead":
            last = next((f for f in picked if abs(f["target"] - first["target"] - 360) < 1e-7), None)
            if not last:
                return _report_gap(row, "运动范围没有覆盖完整一转，无法核验每转位移。")
        angle = last["actual"] - first["actual"]
        if abs(angle) < DEG_EPS:
            return _report_gap(row, "驱动件实测转角不足。")
        delta = last["transmission"]["actual"] - first["transmission"]["actual"]
        follower_unit = last["transmission"]["unit"]
        for frame in (first, last):
            evidence.append(item(frame, frame["actual"], unit, "驱动转角"))
            reading = item(
                frame,
                frame["transmission"]["actual"],
                follower_unit,
                "从动相对位移" if follower_unit == "mm" else "从动转角",
            )
            evidence.append({**reading, "id": reading["id"] + ".follower", "instance": run["follower"]})
        signed = delta if op == "follower_travel" else delta / angle * (360 if op == "lead" else 1)
        comparison = dict(row.get("comparison") or {})
        expected = rule["expected"].strip()
        if op == "lead":
            expected = re.sub(r"(?:mm|毫米)\s*/\s*(?:rev|转|圈)", "mm", expected, flags=re.I)
            comparison["unit"] = (
                "mm" if comparison.get("unit") in (None, "mm/rev", "mm/转") else comparison["unit"]
            )
            if comparison.get("toleranceUnit") in ("mm/rev", "mm/转"):
                comparison["toleranceUnit"] = "mm"
        if op == "ratio" and (match := re.fullmatch(r"([+-]?[\d.]+)\s*[:：/]\s*([\d.]+)", expected)):
            if float(match[2]) == 0:
                return _report_gap(row, "传动比分母为零。")
            expected = str(float(match[1]) / float(match[2]))
        # Positive magnitudes use the declared direction. Explicit signs refer to the measured axis.
        value = (
            signed
            if expected.startswith(("+", "-", "−"))
            else (
                signed * study.follower_direction
                if study.follower_direction and op != "follower_travel"
                else abs(signed)
            )
        )
        result = measured_acceptance(
            {**row, "comparison": comparison, "rule": {**rule, "expected": expected}},
            {
                "actual": value,
                "unit": "count" if op == "ratio" else follower_unit,
                "document": doc,
                "evidence": evidence,
                "measurement": {
                    "lead": "从动相对轴向位移 ÷ 驱动实测圈数",
                    "ratio": "从动转角 ÷ 驱动转角",
                    "follower_travel": "从动件两端坐标差",
                }[op],
            },
        )
        result.update(
            rule=rule,
            signedActual=signed,
            driverAngle=angle,
            followerDelta=delta,
            unit={"lead": "mm/rev", "ratio": "1"}.get(op, follower_unit),
        )
        if any(f["transmission"].get("passed") is False for f in picked):
            result.update(passed=False, status="failed", detail="传动方向或中间姿态的随动量与原生配合不符。")
        return result
    if op in ("travel", "driver_angle"):
        if not re.search("行程|位移|转角|旋转角|转动角|移动距离", name):
            return _report_gap(row, "测项与行程含义不符。")
        actual = abs(picked[-1]["actual"] - picked[0]["actual"])
        evidence = [item(f, f["actual"], unit, "驱动件位姿回读") for f in (picked[0], picked[-1])]
        return measured_acceptance(
            row,
            {
                "actual": actual,
                "unit": unit,
                "evidence": evidence,
                "document": doc,
                "measurement": "两端实测位移差" if unit == "mm" else "逐段实测累计转角",
            },
        )
    results = []
    for frame in picked:
        if op == "interface":
            result = frame["checks"].get(row["id"])
            if not result:
                return _report_gap(row, "缺少该姿态的几何绑定。")
            ev = [
                {
                    **v,
                    "id": f"{run['id']}.{frame['index']}.{v['id']}",
                    "measurement": f"{v['measurement']} · {frame['actual']:.6g} {unit}",
                }
                for v in result.get("evidence") or []
            ]
            evidence.extend(ev)
        else:
            if op in ("size", "bounds"):
                if not axis or not (
                    row.get("wholeModel") or re.search("总长|整模|总装|外包|包围盒|整体|总高|总宽", name)
                ):
                    return _report_gap(row, "外包尺寸需要整模范围和轴向。")
                i = "XYZ".index(axis)
                box = frame.get("box")
                if not box:
                    return _report_gap(row, "未取得装配包围盒。")
                value = box["size"][i] if op == "size" else [box["min"][i], box["max"][i]]
                u, method = "mm", f"总装 {axis} 向外包"
            elif op == "interference":
                if (
                    not re.search("干涉|穿透|碰撞", name + rule["expected"])
                    or frame.get("interferences") is None
                ):
                    return _report_gap(row, "缺少全装配干涉读数。")
                value, u, method = frame["interferences"], "count", "全装配干涉数"
            elif op == "clearance" and re.search("最小间隙|最近距离|最短距离|最小距离", name):
                value = (frame.get("clearance") or {}).get("distance_mm")
                if value is None:
                    return _report_gap(row, "缺少组件最近表面距离读数。")
                u, method = "mm", "组件最近表面距离"
            elif op == "position" and re.search("位移|转角|转动角|旋转角", name):
                row = {**row, "comparison": {"unit": unit, **(row.get("comparison") or {})}}
                value, u, method = frame["actual"], unit, "驱动位移"
            else:
                return _report_gap(row, "测项与运动读数类型不匹配。")
            fact = item(frame, value, u, method)
            evidence.append(fact)
            if op == "interference" and re.search(
                "无(?:体积)?(?:干涉|穿透|碰撞)|不得(?:发生)?(?:干涉|穿透|碰撞)", rule["expected"]
            ):
                result = {**fact, "passed": value == 0}
            else:
                result = measured_acceptance(row, fact)
        results.append(
            {
                "actual": result.get("actual"),
                "unit": result.get("unit"),
                "passed": result.get("passed"),
                "measurement": f"{frame['actual']:.6g} {unit} · {result.get('measurement') or result.get('detail')}",
            }
        )
    states = [r["passed"] for r in results]
    passed = False if False in states else None if None in states else True
    if passed and re.search("全程|连续|始终|保持|整个行程|滑动时", name + rule["expected"]):
        return {
            **_report_gap(row, "已核对离散姿态，无法证明相邻采样点之间连续满足要求。"),
            "instancesChecked": results,
            "evidence": evidence,
        }
    return {
        **row,
        "status": "missing" if passed is None else "passed" if passed else "failed",
        "passed": passed,
        "actual": results[0]["actual"] if len(results) == 1 else [r["actual"] for r in results],
        "unit": results[0]["unit"],
        "document": doc,
        "evidence": evidence,
        "instancesChecked": results,
        "measurement": f"实测 {len(results)} 个采样位置",
        **(
            {"reasonCode": "motion_state", "detail": "部分姿态缺少有效读数或可比规格。"}
            if passed is None
            else {}
        ),
    }


def _instances(raw, path, reference, models, manifest):
    if not same_document(raw.get("assembly_path"), str(path)):
        raise ValueError("姿态回读的活动总装发生变化。")
    instances, error = bind_assembly({"assembly": raw}, reference, models, manifest)
    if error:
        raise ValueError(error)
    for instance in instances:
        _rigid(instance.get("transform"))
        if instance.get("suppressed") is not False or instance.get("dirty") is not False:
            raise ValueError(f"{instance['name']} 已抑制或未保存，不能绑定运动读数。")
    return instances


def _measure_pose(study, rows, base, driver, fixed, expected, previous, actual):
    moving = _instance(rows, study.driver, driver["name"])["transform"]
    anchor = _instance(rows, study.reference, fixed["name"])["transform"]
    if not _matches(anchor, fixed["transform"]):
        raise ValueError("静止基准随动，无法在总装坐标系测量。")
    axis = "XYZ".index(study.axis)
    if study.kind == "linear":
        value = study.initial + study.direction * (moving[9 + axis] - base[9 + axis]) * 1000
    else:
        value = actual + study.direction * _angle(previous, moving, axis)
    return moving, value, _matches(moving, expected)


def _miss_detail(frame, unit):
    if frame.get("driverReached") and (frame.get("transmission") or {}).get("passed") is False:
        return f"第 {frame['index']} 个姿态主动件到位，" + transmission_failure(frame["transmission"])
    if frame.get("driverReached"):
        for group in frame.get("groups", ()):
            if not group["passed"]:
                return f"第 {frame['index']} 个姿态主动件到位，{group['instance']} 未满足固定或刚性随动约束"
    return (
        f"第 {frame['index']} 个姿态目标 {frame['target']:g} {unit}，"
        f"实测 {frame['actual']:g} {unit}，未满足位姿公差"
    )


def initial_errors(study, rows):
    errors = []
    for part in sorted(set(study.initial_origins_mm) | set(study.initial_bases)):
        instance = (
            study.instance
            if part == study.driver
            else study.reference_instance
            if part == study.reference
            else study.follower_instance
            if part == study.follower
            else None
        )
        m = _instance(rows, part, instance)["transform"]
        if part in study.initial_origins_mm:
            point = [round(1000 * v, 7) for v in m[9:12]]
            if math.dist(point, study.initial_origins_mm[part]) > MM_EPS:
                errors.append(f"{part} 初始原点应为 {study.initial_origins_mm[part]} mm，实测 {point} mm")
        if part in study.initial_bases and math.dist(m[:9], study.initial_bases[part]) > math.radians(
            DEG_EPS
        ) * math.sqrt(2):
            errors.append(f"{part} 初始方向与计划不符")
    return errors


def group_readings(study, before, rows, actual, lead):
    values = []
    for part in [*study.rigid_group, *study.stationary]:
        members = [i for i in before if i["part"] == part]
        if not members:
            raise ValueError(f"未找到运动组成员 {part}。")
        for source in members:
            current = _instance(rows, part, source["name"])["transform"]
            static = part in study.stationary
            expected = (
                source["transform"] if static else target_pose(study, source["transform"], actual, lead)
            )
            values.append(
                {
                    "part": part,
                    "instance": source["name"],
                    "static": static,
                    "passed": _matches(current, expected),
                    "errorMm": round(1000 * math.dist(current[9:12], expected[9:12]), 7),
                    "rotationErrorDeg": round(
                        math.degrees(
                            2 * math.asin(min(1, math.dist(current[:9], expected[:9]) / math.sqrt(8)))
                        ),
                        7,
                    ),
                }
            )
    return values


def constraint_blocker(dof):
    if dof.get("fixed"):
        return "驱动实例已固定。"
    return {
        "over": "装配过约束。",
        "invalid": "装配求解结果无效。",
        "no_solution": "装配配合无解。",
        "autosolve_off": "自动求解已关闭。",
    }.get(dof.get("status"))


def _pose_target(run, expected, target, *, draft=False):
    limit = (run.get("limit") or run.get("dimension")) if run.get("strategy") != "free" else None
    inputs = {"transform": expected}
    if limit:
        inputs["limit_drive"] = {
            "name": limit["name"],
            "kind": limit["type"],
            "reference": run["reference"],
            "value": target + limit["datumOffset"],
        }
    policy = run.get("transmissionPlan")
    if policy:
        angular = {
            "axis": run["axis"],
            "reference": run["reference"],
            "mate": policy["mate"],
            "follower": policy["output"],
        }
        if bound := policy.get("passiveLimit"):
            angular["follower_limit"] = bound["name"]
        inputs["angular_drive"] = angular
    if draft:
        inputs["draft_probe"] = True
    elif run.get("passiveSupports") and not limit and not policy:
        inputs["passive_supports"] = True
    return inputs


async def _drive_pose(call, path, run, expected, target, *, draft=False):
    inputs = _pose_target(run, expected, target, draft=draft)
    receipt = await call("set_component_pose", component=run["driver"], assembly_path=str(path), **inputs)
    return _pose_receipt(path, run, target, receipt)


def _pose_receipt(path, run, target, receipt):
    limit = (run.get("limit") or run.get("dimension")) if run.get("strategy") != "free" else None
    policy = run.get("transmissionPlan")
    drive = {"method": receipt.get("method", "SetTransformAndSolve3")}
    if policy:
        proof = receipt.get("angular") or {}
        if (
            proof.get("restored") is not True
            or proof.get("mate") != policy["mate"]
            or receipt.get("component") != run["driver"]
            or not same_document(receipt.get("assembly_path"), str(path))
            or (limit and drive["method"] != ("limit_mate" if run.get("limit") else "dimension"))
            or (not limit and (drive["method"] != "temporary_angle" or proof.get("removed") is not True))
        ):
            raise ValueError("传动输入、原生配合或临时驱动清理缺少独立回读。请核对 MCP 版本。")
        if bound := policy.get("passiveLimit"):
            restored = proof.get("passiveLimit") or {}
            if (
                restored.get("restored") is not True
                or restored.get("ground") != policy["ground"]
                or any(restored.get(k) != bound[k] for k in ("name", "type"))
                or any(
                    not math.isclose(restored.get(k, math.nan), bound[k], rel_tol=0, abs_tol=1e-6)
                    for k in ("minimum", "maximum")
                )
                or not bound["minimum"] - 1e-6 <= restored.get("value", math.nan) <= bound["maximum"] + 1e-6
            ):
                raise ValueError("从动限位缺少恢复证据，当前姿态不可用于验收。")
        elif proof.get("passiveLimit"):
            raise ValueError("未授权切换从动限位。")
        drive["angular"] = proof
    if limit:
        observed = receipt.get("limit") or {}
        for key in ("name", "type", "components", "suppressed", "alignment", "reverse"):
            if observed.get(key) != limit.get(key):
                raise ValueError(f"原生限位 {limit['name']} 的 {key} 与初态不符或缺少回读。")
        for key in ("minimum", "maximum", "value"):
            if key not in limit:
                continue
            value = target if key == "value" else limit[key]
            raw = observed.get(key)
            wanted = value + limit["datumOffset"]
            if not isinstance(raw, (int, float)) or not math.isclose(raw, wanted, rel_tol=0, abs_tol=1e-6):
                raise ValueError(f"原生限位 {limit['name']} 的 {key} 应为 {wanted:g}，回读 {raw}。")
        drive["limit" if "minimum" in limit else "dimension"] = observed
    return drive


async def _sample(study, run, manifest, reference, models, actuals, params, service, tool, folder, publish):
    assembly = next(m for m in models.values() if m["model"] == run["model"])
    interfaces = {i["requirement"]: i for i in manifest["assembly"].get("interfaces", ())}
    async with service("solidworks") as client:

        async def call(name, **inputs):
            if name == "set_component_pose":
                return check_result(await tool(client, name, input_data=inputs, wait_seconds=POSE_TIMEOUT))
            result = await tool(client, name, **({"input_data": inputs} if inputs else {}))
            return check_result(result)

        await asyncio.to_thread(check_inventory_version, reference)
        async with open_inspection_copy(
            reference, folder, client, tool, cleanup_options={"wait_seconds": 10}
        ) as path:
            info = (await call("get_model_info")).get("model_info", {})
            if not info.get("configuration") or info["configuration"] != assembly.get("configuration"):
                raise ValueError("运动副本与静态验收的总装配置不一致。")
            before = _instances(await call("list_components"), path, reference, models, manifest)
            initial = {i["name"]: i for i in assembly.get("instances", ())}
            if any(
                i["name"] not in initial
                or initial[i["name"]].get("configuration") != i.get("configuration")
                or initial[i["name"]]["part"] != i["part"]
                or not i.get("configuration")
                or not _matches(_rigid(initial[i["name"]].get("transform")), i["transform"])
                for i in before
            ):
                raise ValueError("运动副本初态与保存成品不一致。")
            blocker = None
            driver = _instance(before, study.driver, study.instance)
            fixed = _instance(before, study.reference, study.reference_instance)
            run.update(driver=driver["name"], reference=fixed["name"], mates=[])
            try:
                native = await call("list_mates")
                if not same_document(native.get("assembly_path"), str(path)):
                    raise ValueError("配合清单属于其他装配。")
                run["mates"] = native["mates"]
                driver, fixed, lead = _binding(
                    study, before, run["mates"], run, manifest["assembly"]["motions"]
                )
            except Exception as exc:
                lead = 0
                blocker = str(getattr(exc, "detail", exc))[:250] or "无法确认原生配合。"
                run["unverifiedDatum"] = True
            run["instances"] = [
                {"name": i["name"], "part": i["part"], "configuration": i["configuration"]} for i in before
            ]
            parts = {m["part"]: m for m in models.values() if m.get("part")}
            run["geometry"] = {
                k: {
                    "box": m.get("box"),
                    "snapshot": m.get("snapshot"),
                    "configuration": m.get("configuration"),
                }
                for k, m in parts.items()
            }
            other = (
                _instance(before, study.clearance_part, study.clearance_instance)
                if study.clearance_part
                else fixed
            )
            run["clearancePair"] = [driver["name"], other["name"]]
            try:
                dof = await call("get_component_dof", component=driver["name"])
            except Exception as exc:
                dof = {"status": "unknown"}
                if driver.get("fixed") is not False or fixed.get("fixed") is not True:
                    blocker = blocker or f"约束回读失败 · {str(getattr(exc, 'detail', exc))[:160]}"
            run["dof"] = dof
            if dof.get("status") == "unknown" or dof.get("fixed") is None:
                run["constraintWarning"] = "驱动件的固定或约束状态未完整回读。"
            if not any(
                driver["name"] in m.get("components", ()) and m.get("suppressed") is False
                for m in run["mates"]
            ):
                run["constraintWarning"] = (
                    "未核实驱动件参与的有效原生配合，沿指定方向移动不足以证明机构约束。"
                )
            blocker = blocker or constraint_blocker(dof)
            if driver.get("fixed") is True:
                blocker = "驱动实例已固定。"
            errors = initial_errors(study, before)
            if errors:
                run["initialErrors"] = errors
                blocker = "，".join(errors)
            if blocker:
                run["stopped"] = blocker
            base = previous = driver["transform"]
            actual = study.initial
            positions = study.positions()
            if study.coupling and not blocker:
                follower_before = _instance(before, study.follower, run["follower"])["transform"]
                follower_angle = 0
                if study.coupling == "gear":
                    native = run["coupling"]
                    ratio = native["numerator"] / native["denominator"]
                    if native["components"][0] != driver["name"]:
                        ratio = 1 / ratio
                    if any((b - a) * ratio >= 179 for a, b in zip(positions, positions[1:])):
                        raise ValueError("相邻采样的从动轮转角过大，请增加采样点以消除整圈歧义。")
            # Reach the start in small solved steps, including when a rotary study is saved mid-turn.
            warmup = sorted((p for p in positions if study.start < p < study.initial), reverse=True)
            sequence = [(None, p) for p in warmup] + list(enumerate(positions, 1))
            if errors or run.get("unverifiedDatum"):
                # A transform relative to a wrong baseline would always report zero travel at initial.
                run["rejectedInitialTransforms"] = {i["name"]: i["transform"] for i in before}
                sequence = []
            elif blocker:
                sequence = [(i, p) for i, p in enumerate(positions, 1) if abs(p - study.initial) < 1e-8]
            for index, target in sequence:
                expected = target_pose(study, base, target, lead)
                run["pending"] = f"第 {index} 个姿态" if index else "起点预定位"
                run["pending"] += f" · 目标 {target:g} {run['unit']}"
                publish(f"{study.name} · {run['pending']}")
                drive = {"method": "initial"}
                if not _matches(previous, expected):
                    try:
                        drive = await _drive_pose(call, path, run, expected, target)
                    except Exception as exc:
                        run["stopped"] = f"{run['pending']} · {str(getattr(exc, 'detail', exc))[:250]}"
                        logger.warning("motion %s: %s", study.name, run["stopped"])
                        break
                rows = _instances(await call("list_components"), path, reference, models, manifest)
                if any(
                    i["name"] not in initial
                    or i["configuration"] != initial[i["name"]]["configuration"]
                    or i["part"] != initial[i["name"]]["part"]
                    for i in rows
                ):
                    raise ValueError("求解期间组件映射或引用配置发生变化。")
                previous, actual, match = _measure_pose(
                    study, rows, base, driver, fixed, expected, previous, actual
                )
                reached = match and abs(actual - target) <= (MM_EPS if study.kind == "linear" else DEG_EPS)
                logger.log(
                    logging.INFO if reached else logging.WARNING,
                    "motion %s %s driver=%s method=%s target=%g actual=%.9g %s reached=%s",
                    study.name,
                    index,
                    driver["name"],
                    drive["method"],
                    target,
                    actual,
                    run["unit"],
                    reached,
                )
                transmission = None
                if study.coupling and not blocker:
                    follower_before, follower_angle, transmission = _transmission(
                        study, run, before, rows, actual, follower_before, follower_angle
                    )
                    verify_follower_limit(run, drive, transmission)
                if index is None:
                    if not reached:
                        raise ValueError("无法从保存姿态返回采样起点。")
                    if transmission and not transmission["passed"]:
                        raise ValueError(transmission_failure(transmission))
                    continue
                matrices = {i["name"]: i["transform"] for i in rows}
                frame = {
                    "index": index,
                    "target": target,
                    "actual": round(actual, 9),
                    "driverReached": reached,
                    "reached": reached and (transmission is None or transmission["passed"]),
                    "drive": drive,
                    "transforms": matrices,
                    "checks": {},
                    "transmission": transmission,
                    "box": None,
                    "interferences": None,
                    "overlaps": [],
                    "errors": [],
                    "clearance": {},
                }
                if transmission and not transmission["passed"]:
                    frame["errors"].append(
                        _miss_detail(frame, run["unit"]) if reached else transmission_failure(transmission)
                    )
                frame["groups"] = group_readings(study, before, rows, actual, lead)
                frame["fixedStates"] = {i["name"]: i.get("fixed") for i in rows}
                for item in frame["groups"]:
                    if not item["passed"]:
                        frame["reached"] = False
                        frame["errors"].append(
                            f"{item['part']} 不满足固定或刚性随动约束，偏差 {item['errorMm']:g} mm / {item['rotationErrorDeg']:g}°"
                        )
                if not reached:
                    message = _miss_detail(frame, run["unit"])
                    frame["errors"].append(message)
                    run["frames"].append(frame)
                    publish(f"{study.name} · {message}")
                    # Linear targets are absolute. A failed angular increment, however,
                    # makes the accumulated rotation and any follower turns ambiguous.
                    if study.kind == "rotary":
                        run["stopped"] = message + "，累计转角无法可靠追踪，停止驱动"
                        break
                    continue
                errors = frame["errors"]
                box, collision = None, {}
                try:
                    geometry = (
                        check_result(await tool(client, "verify_model", input_data={})).get("measured") or {}
                    )
                    candidate = geometry.get("bounding_box_mm")
                    if candidate and all(
                        len(candidate.get(k, [])) == 3 and all(math.isfinite(v) for v in candidate[k])
                        for k in ("min", "max", "size")
                    ):
                        box = candidate
                except Exception as exc:
                    errors.append("外包读取失败 · " + str(getattr(exc, "detail", exc))[:180])
                try:
                    collision = (await call("check_interference", include_hidden=True)).get("data") or {}
                except Exception as exc:
                    errors.append("干涉读取失败 · " + str(getattr(exc, "detail", exc))[:180])
                count = (
                    collision.get("interference_count")
                    if collision.get("scope") == "whole assembly"
                    else None
                )
                if type(count) is not int or count < 0:
                    count = None
                try:
                    clearance = await call(
                        "component_clearance",
                        component=driver["name"],
                        other=other["name"],
                        assembly_path=str(path),
                    )
                    if not same_document(clearance.get("assembly_path"), str(path)):
                        raise ValueError("最近距离回读的总装发生变化。")
                    clearance = {k: clearance[k] for k in ("distance_mm", "points_mm") if k in clearance}
                except Exception as exc:
                    clearance = {"error": str(getattr(exc, "detail", exc))[:180]}
                end = _instances(await call("list_components"), path, reference, models, manifest)
                if any(not _matches(matrices[i["name"]], i["transform"]) for i in end):
                    raise ValueError("取证期间组件姿态变化，不能合并读数。")
                frame.update(
                    box=box,
                    interferences=count,
                    overlaps=(collision.get("interferences") or [])[:20],
                    clearance=clearance,
                )
                at_pose = {**models, assembly["model"]: {**assembly, "instances": rows}}
                for key, binding in interfaces.items():
                    if key not in params:
                        continue
                    row = params[key]
                    if binding["operation"] not in (
                        "diametral_clearance",
                        "radial_clearance",
                        "plane_distance",
                    ) and not any(c.requirement == key and c.operation == "interface" for c in study.checks):
                        continue
                    try:
                        result = check_interface(row, binding, actuals, at_pose, at_pose=True)
                    except (KeyError, ValueError, TypeError, IndexError) as exc:
                        result = _report_gap(row, f"该姿态接口几何不完整，{exc}")
                    frame["checks"][key] = {
                        k: result.get(k)
                        for k in ("actual", "unit", "passed", "detail", "evidence", "measurement")
                    }
                run["frames"].append(frame)
                publish(f"{study.name} · 实测姿态 {index}/{len(positions)}")
            run.pop("pending", None)
        # The copy is discarded even on cancellation. Nothing is saved in the delivery.
        await asyncio.to_thread(check_inventory_version, reference)


def _summary(run, assembly):
    frames = run["frames"]
    hits = [f for f in frames if f["interferences"]]
    measured = sum(f["interferences"] is not None for f in frames)
    hit_summary = f"{measured} 处已查，{len(hits)} 处干涉" if measured else "尚无干涉读数"
    limit = run.get("limit")
    mismatch = limit and (
        abs(limit["minimum"] - run["start"]) > 1e-6 or abs(limit["maximum"] - run["end"]) > 1e-6
    )
    transmission_error = any((f.get("transmission") or {}).get("passed") is False for f in frames)
    misses = [f for f in frames if not f["reached"]]
    group_errors = [g for f in frames for g in f.get("groups", ()) if not g["passed"]]
    failed = bool(
        hits or mismatch or transmission_error or misses or group_errors or run.get("initialErrors")
    )
    incomplete = (
        bool(run.get("error") or run.get("constraintWarning") or run.get("stopped"))
        or len(frames) != run["total"]
        or any(
            f["interferences"] is None or not f.get("box") or f["clearance"].get("distance_mm") is None
            for f in frames
        )
    )
    status = "failed" if failed else "missing" if incomplete else "passed"
    run["status"] = status
    detail = (
        run.get("error")
        or run.get("stopped")
        or (f"{group_errors[0]['part']} 的固定或刚性随动关系不符合要求。" if group_errors else None)
        or (f"{len(misses)} 个姿态未到位。{_miss_detail(misses[0], run['unit'])}。" if misses else None)
        or (
            transmission_failure(
                next(
                    f["transmission"] for f in frames if (f.get("transmission") or {}).get("passed") is False
                )
            )
            if transmission_error
            else "原生限位与运动计划不一致。"
            if mismatch
            else f"有 {len(hits)} 个采样姿态存在干涉。"
            if hits
            else run.get("constraintWarning") or "部分尺寸、最近距离或干涉读数不完整。"
            if incomplete
            else "仅覆盖已测离散姿态，不代表连续扫掠或动力学分析。"
        )
    )
    run["detail"] = detail
    return {
        "id": run["id"],
        "target": run["name"],
        "frame": "motion",
        "parameter": "采样到位与干涉检查",
        "specification": f"{run['start']:g}～{run['end']:g} {run['unit']}，采样点无干涉",
        "actual": f"{sum(f['reached'] for f in frames)} / {run['total']} 到位，{hit_summary}",
        "source": "运动验收计划",
        "document": assembly.get("document"),
        "status": status,
        "detail": detail,
        "passed": None if status == "missing" else not failed,
        "evidence": [
            {
                "id": f"{run['id']}.{f['index']}",
                "model": assembly.get("model"),
                "snapshot": assembly.get("snapshot"),
                "measurement": f"位置 {f['actual']} {run['unit']} · 干涉数",
                "actual": f["interferences"],
                "unit": "count",
            }
            for f in frames
            if f["reached"] and f["interferences"] is not None
        ],
    }


async def inspect_motion(
    manifest, models, targets, actuals, parameters, service, tool, folder, runs, publish
):
    params = {r["id"]: r for r in parameters if r.get("id") and r.get("rule")}
    assemblies = [m for m in models.values() if m["document"].lower().endswith(".sldasm")]
    assembly = assemblies[0] if len(assemblies) == 1 else {}
    updates, summaries = {}, []
    for i, spec in enumerate(manifest["assembly"]["motions"], 1):
        origins = manifest["assembly"].get("plannedOrigins", [])
        if i <= len(origins):
            spec = {**spec, "initial_origins_mm": {**origins[i - 1], **spec.get("initial_origins_mm", {})}}
        study = MotionStudy.model_validate(spec)
        run = {
            "id": f"motion-{i}",
            "model": assembly.get("model"),
            "name": study.name,
            "kind": study.kind,
            "unit": "mm" if study.kind == "linear" else "deg",
            "axis": study.axis,
            "start": study.start,
            "end": study.end,
            "total": len(study.positions()),
            "positions": study.positions(),
            "direction": study.direction,
            "strategy": study.strategy,
            "frames": [],
            "status": "checking",
            "snapshot": assembly.get("snapshot"),
            "solverTolerance": {"translationMm": MM_EPS, "angleDeg": DEG_EPS},
        }
        if manifest["assembly"].get("driveMates") is not None:
            run["driveMates"] = manifest["assembly"]["driveMates"].get(run["id"], {})
        runs.append(run)
        publish(f"核实 {study.name} 的初态、原生配合和约束")
        try:
            if manifest["assembly"].get("staticOnly"):
                raise ValueError("已交付固定布局总装，需补建运动配合后再验收。")
            missing = manifest["assembly"].get("unavailableMotionTools", [])
            missing = [name for name in missing if name != "get_component_dof"]
            if not study.coupling:
                missing = [name for name in missing if name != "set_component_pose.angular_drive"]
            if missing:
                raise ValueError("运动接口缺失，请更新 MCP 后复测：" + "、".join(missing))
            if not assembly:
                raise ValueError("运动验收需要唯一的已保存总装。")
            await _sample(
                study,
                run,
                manifest,
                targets[assembly["model"]]["reference"],
                models,
                actuals,
                params,
                service,
                tool,
                folder,
                publish,
            )
        except Exception as exc:
            reason = str(getattr(exc, "detail", exc))[:320] or type(exc).__name__
            context = run.pop("pending", "")
            run["error"] = f"{context} · {reason}" if context else reason
            try:
                if assembly:
                    await asyncio.to_thread(check_inventory_version, targets[assembly["model"]]["reference"])
            except Exception:
                run["invalidVersion"] = True
            logger.warning("motion %s stopped: %s", study.name, run["error"])
        for check in study.checks:
            if not (row := params.get(check.requirement)):
                continue
            row = {**row, "rule": {**row["rule"], "motion": {"study": run["id"], **check.model_dump()}}}
            try:
                updates[check.requirement] = (
                    _report_gap(row, run["error"])
                    if run.get("invalidVersion")
                    or (run.get("error") and not run["frames"] and check.operation != "limits")
                    else _check(row, check, run, run["frames"], assembly, study)
                )
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                updates[check.requirement] = _report_gap(row, f"运动读数不完整，{exc}")
        reached_count = sum(bool(f.get("reached")) for f in run["frames"])
        run["coverage"] = {
            "reached": reached_count,
            "unreached": len(run["frames"]) - reached_count,
            "unmeasured": max(0, run["total"] - len(run["frames"])),
            "mismatched": sum(updates.get(c.requirement, {}).get("passed") is False for c in study.checks),
        }
        summary = _summary(run, assembly)
        if run.get("stopped") and not run.get("error"):
            run["error"] = run["stopped"]
        summaries.append(summary)
        states = [updates[c.requirement]["status"] for c in study.checks if c.requirement in updates]
        if "failed" in states:
            run["status"] = "failed"
            if summary["status"] == "passed":
                run["detail"] = "存在实测不符的运动参数，请查看逐项结果。"
        elif "missing" in states and run["status"] == "passed":
            run["status"] = "missing"
            run["detail"] = "采样完成，部分运动测项尚需复核。"
        reached = sum(f["reached"] for f in run["frames"])
        publish(f"{study.name} · 已到位 {reached}/{run['total']} 个姿态")
    return updates, summaries
