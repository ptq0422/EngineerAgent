"""Static layout checks for publication and separate, isolated solver diagnostics."""

import math
from collections import Counter
from pathlib import PureWindowsPath

from solidworks_motion import (
    MM_EPS,
    DEG_EPS,
    _binding,
    _drive_pose,
    _instance,
    _matches,
    _measure_pose,
    _rigid,
    _transmission,
    transmission_failure,
    verify_follower_limit,
    constraint_blocker,
    group_readings,
    initial_errors,
    target_pose,
)
from solidworks_motion_plan import MechanismSpec
from solidworks_tools import same_document


def probe_positions(spec, ratio=1):
    span = spec.end - spec.start
    sign = 1 if spec.end - spec.initial >= span / 2 else -1
    step = min(span / 10, 1 if spec.kind == "linear" else 5)
    current = spec.initial
    targets = []
    for goal in (current + sign * step, spec.start, spec.end, spec.initial):
        if abs(goal - current) < 1e-9:
            continue
        count = (
            1
            if spec.kind == "linear"
            else max(1, math.ceil(abs(goal - current) * max(1, ratio) / (60 if spec.coupling else 120)))
        )
        if count + len(targets) > 128:
            raise ValueError("旋转预检跨度过大，不能可靠追踪从动转角。")
        targets.extend(current + (goal - current) * i / count for i in range(1, count + 1))
        current = goal
    return targets


def interference_problem(data):
    count = data.get("interference_count")
    if data.get("scope") != "whole assembly" or type(count) != int or count < 0:
        return "无法确认全装配干涉检查范围或数量"
    if count:
        hits = data.get("interferences") or []
        pairs = "、".join(" / ".join(hit.get("components") or []) for hit in hits[:3])
        return f"检测到 {count} 处体积干涉 {pairs}"
    return None


def identify(raw, path, files):
    if not same_document(raw.get("assembly_path"), path):
        raise ValueError("预检期间活动装配发生切换。")
    by_path = {PureWindowsPath(c["path"]): c["part_id"] for c in files}
    rows = []
    for row in raw.get("instances", []):
        part = by_path.get(PureWindowsPath(row.get("file_path") or ""))
        if not part or row.get("suppressed") is not False or not row.get("configuration"):
            raise ValueError("装配引用、配置或抑制状态无法确认。")
        rows.append({**row, "part": part, "transform": _rigid(row.get("transform"))})
    if Counter(i["part"] for i in rows) != Counter({c["part_id"]: c["quantity"] for c in files}) or len(
        {i["name"] for i in rows}
    ) != len(rows):
        raise ValueError("装配实例数量或引用不一致。")
    return rows


async def initial_layout_failure(config, path, invoke):
    """Read the final solved draft without driving it or changing mate settings."""
    inventory = await invoke("list_components", {}, document_expected=path)
    try:
        rows = identify(inventory, path, config["parts"])
        for raw in config["studies"]:
            study = MechanismSpec.model_validate(raw)
            errors = initial_errors(study, rows)
            if errors:
                return dict(code="INITIAL_POSE_MISMATCH", field="initial_pose", study=study.name,
                            reason="，".join(errors))
    except (ValueError, KeyError, TypeError) as exc:
        return dict(code="INITIAL_POSE_UNVERIFIED", field="instances", reason=str(exc))
    if config["verification"].get("no_interference"):
        result = await invoke("check_interference", {"input_data": {"include_hidden": True}},
                              document_expected=path)
        if problem := interference_problem(result.get("data") or {}):
            return dict(code="INITIAL_INTERFERENCE_CHECK", field="interference", reason=problem)
    return None


async def inspect_draft(config, path, call, publish):
    """Caller owns this unsaved document. Any failed probe discards the entire draft."""
    state = {"status": "checking", "steps": [], "phase": "核实总装引用和初态"}

    def progress(phase, **extra):
        state.update(phase=phase, **extra)
        publish({**state, "steps": list(state["steps"])})

    async def inventory():
        return identify(await call("list_components"), path, config["parts"])

    async def clashes():
        return interference_problem((await call("check_interference", include_hidden=True)).get("data") or {})

    progress(state["phase"])
    original = await inventory()

    def identity(rows):
        return {r["name"]: (r["part"], r["configuration"]) for r in rows}

    state["initialTransforms"] = {r["name"]: r["transform"] for r in original}
    state["initialOrigins"] = [raw.get("initial_origins_mm", {}) for raw in config["studies"]]
    snapshot = state["initialTransforms"]
    initial_hit = await clashes()
    if initial_hit:
        progress("初态干涉，正在定位配合原因", initialHit=initial_hit)
    else:
        state["initialInterferences"] = 0
    for index, raw in enumerate(config["studies"], 1):
        spec = MechanismSpec.model_validate(raw)
        for key in ("target", "step", "total", "constraint"):
            state.pop(key, None)
        progress(
            "识别运动副和驱动方式",
            study=spec.name,
            strategy=spec.strategy,
            unit="mm" if spec.kind == "linear" else "deg",
        )
        mates = await call("list_mates")
        if not same_document(mates.get("assembly_path"), path):
            raise ValueError("配合清单与当前装配不一致。")
        run = {}
        if config.get("driveMates") is not None:
            run["driveMates"] = config["driveMates"].get(f"motion-{index}", {})
        driver, fixed, lead = _binding(spec, original, mates["mates"], run, config["studies"])
        if run.get("transmissionPlan"):
            state.setdefault("transmissions", []).append({"study": spec.name, **run["transmissionPlan"]})
            progress("核对主动输入、传动副及从动限位", strategy=run["strategy"])
        dof = await call("get_component_dof", component=driver["name"])
        if problem := constraint_blocker(dof):
            raise ValueError(problem)
        if not any(
            driver["name"] in m.get("components", []) and m.get("suppressed") is False for m in mates["mates"]
        ):
            raise ValueError("没有核实驱动件参与的有效配合。")
        if spec.coupling == "gear":
            c = run["coupling"]
            gain = c["numerator"] / c["denominator"]
            if c["components"][0] != driver["name"]:
                gain = 1 / gain
            positions = spec.positions()
            if any((b - a) * gain >= 179 for a, b in zip(positions, positions[1:])):
                raise ValueError("从动齿轮相邻姿态可能超过半圈，需增加采样数。")
        errors = initial_errors(spec, original)
        if initial_hit:
            errors.append(initial_hit)
        base = previous = driver["transform"]
        actual = spec.initial
        ratio = 1
        if spec.coupling:
            follower_before = _instance(original, spec.follower, run["follower"])["transform"]
            angle = 0
            if spec.coupling == "gear":
                ratio = gain
        targets = probe_positions(spec, ratio)
        for index, target in enumerate(targets):
            progress(
                "小步试驱动" if index == 0 else "恢复初态" if index == len(targets) - 1 else "核实运动范围",
                target=target,
                step=index + 1,
                total=len(targets),
                constraint=dof.get("status"),
            )
            expected = target_pose(spec, base, target, lead)
            try:
                drive = await _drive_pose(call, path, run, expected, target, draft=True)
            except Exception as exc:
                reason = str(getattr(exc, "detail", exc))[:400]
                if spec.coupling and any(
                    term in reason for term in ("丢弃", "清理", "恢复", "释放驱动", "移除临时", "发生变化")
                ):
                    state["failure"] = {
                        "code": "DRIVE_RESTORE_FAILED",
                        "mate": spec.coupling,
                        "target": target,
                        "components": [run["driver"], run["follower"]],
                        "rollback": "unverified",
                    }
                progress("试驱动中断", status="failed", detail=reason)
                raise
            rows = await inventory()
            if identity(rows) != identity(original):
                raise ValueError("试驱动期间实例或配置发生变化。")
            previous, actual, match = _measure_pose(
                spec, rows, base, driver, fixed, expected, previous, actual
            )
            eps = MM_EPS if spec.kind == "linear" else DEG_EPS
            reached = match and abs(actual - target) <= eps
            observations = group_readings(spec, original, rows, actual, lead)
            item = dict(
                study=spec.name,
                target=target,
                actual=round(actual, 8),
                reached=reached,
                method=drive["method"],
                driver=driver["name"],
                reference=fixed["name"],
                drive=drive,
                constraint=dof.get("status"),
                remaining=dof.get("remainingStatus"),
                groups=observations,
                unit=state["unit"],
            )
            state["steps"].append(item)
            if spec.coupling:
                follower_before, angle, item["transmission"] = _transmission(
                    spec, run, original, rows, actual, follower_before, angle
                )
                verify_follower_limit(run, drive, item["transmission"])
                if not item["transmission"]["passed"]:
                    reading = item["transmission"]
                    errors.append(transmission_failure(reading))
                    state["failure"] = {
                        "code": reading["code"],
                        "field": "follower",
                        "mate": spec.coupling,
                        "components": [run["driver"], run["follower"]],
                        "actual": reading["actual"],
                        "expected": reading["expectedSigned"]
                        if reading["expectedSigned"] is not None
                        else reading["expectedMagnitude"],
                        "unit": reading["unit"],
                        "method": drive["method"],
                        "target": target,
                    }
                    if (
                        not index
                        and reached
                        and reading["code"] == "TRANSMISSION_REVERSED"
                        and len(errors) == 1
                        and all(g["passed"] for g in observations)
                    ):
                        state["reverseMate"] = run["coupling"]["name"]
            if not reached:
                errors.append(f"目标 {target:g}，实测 {actual:g} {state['unit']}，驱动位姿未到位")
                if (
                    index == 0
                    and spec.strategy == "limit"
                    and (actual - spec.initial) * (target - spec.initial) < 0
                    and abs(actual + target - 2 * spec.initial) <= eps
                ):
                    state["reverseMate"] = run["limit"]["name"]
            errors.extend(f"{g['part']} 未保持固定或刚性随动" for g in observations if not g["passed"])
            if errors:
                progress("运动预检未通过", detail="。".join(errors), status="failed")
                raise ValueError(state["detail"])
            if problem := await clashes():
                item["interference"] = problem
                progress("运动干涉", status="failed", detail=problem)
                raise ValueError(f"目标 {target:g} {state['unit']}，{problem}")
            item["interferences"] = 0
            if index == 0:
                state.setdefault("capabilities", []).append(
                    {
                        "study": spec.name,
                        "strategy": run["strategy"],
                        "method": drive["method"],
                        "constraint": dof.get("status"),
                        "target": target,
                        "actual": actual,
                        "mode": "transmission"
                        if drive.get("angular")
                        else "parameter"
                        if spec.strategy in ("dimension", "limit")
                        else "solver",
                    }
                )
        restored = await inventory()
        if identity(restored) != identity(original) or any(
            not _matches(snapshot[i["name"]], i["transform"]) for i in restored
        ):
            raise ValueError("试驱动后未能恢复全部组件初态。")
    if initial_hit:
        raise ValueError(initial_hit)
    if config["verification"].get("bounding_box_mm"):
        progress("核对保存初态的总装外包")
        v = config["verification"]
        geometry = (await call("verify_model")).get("measured") or {}
        size = (geometry.get("bounding_box_mm") or {}).get("size") or []
        if len(size) != 3 or not all(
            math.isfinite(a) and abs(a - b) <= v.get("length_tolerance_mm", 0.1)
            for a, b in zip(size, v["bounding_box_mm"])
        ):
            raise ValueError(f"初态总装尺寸应为 {v['bounding_box_mm']} mm，实测 {size} mm。")
    final = await inventory()
    if identity(final) != identity(original) or any(
        not _matches(snapshot[i["name"]], i["transform"]) for i in final
    ):
        raise ValueError("保存前组件位姿或引用发生变化。")
    progress("预检通过，初态已核实", status="passed", target=None)
    return state
