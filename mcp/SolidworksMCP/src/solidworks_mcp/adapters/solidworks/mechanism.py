"""Native mechanical mates, constraint observations and solver-driven assembly poses."""

from __future__ import annotations

from contextlib import contextmanager
import math
import ntpath
from typing import Any

from .. import sw_type_info
from .com_utils import dispatch_array, double_array
from .rebuild_inspector import collect_rebuild_issues

TYPES = {"limit_distance": 5, "limit_angle": 6, "gear": 10, "rack_pinion": 13, "screw": 17}
INTERFACES = {5: "Distance", 6: "Angle", 10: "Gear", 13: "RackPinion", 17: "Screw"}
STATUS = {1: "unknown", 2: "under", 3: "fully", 4: "over", 5: "no_solution", 6: "invalid", 7: "autosolve_off"}


def create_mechanical(assembly, selection, kind, alignment, params):
    data = sw_type_info.flagged(
        assembly.CreateMateData(TYPES[kind]), "I" + INTERFACES[TYPES[kind]] + "MateFeatureData"
    )
    manager = sw_type_info.flagged(selection, "ISelectionMgr")
    entities = [manager.GetSelectedObject6(i, -1) for i in (1, 2)]
    if any(entity is None for entity in entities):
        raise ValueError("Mechanical mate needs two resolvable assembly entities")
    data.EntitiesToMate = dispatch_array(entities)
    if kind.startswith("limit_"):
        data.IsAdvancedMate = True
        data.MateAlignment = alignment
        data.FlipDimension = params["reverse"]
        field = "Distance" if kind == "limit_distance" else "Angle"
        scale = 0.001 if field == "Distance" else math.pi / 180
        setattr(data, "Maximum" + field, params["maximum"] * scale)
        setattr(data, "Minimum" + field, params["minimum"] * scale)
        setattr(data, field, params["initial"] * scale)
    else:
        data.Reverse = params["reverse"]
        if kind == "gear":
            data.GearRatioNumerator = params["numerator"]
            data.GearRatioDenominator = params["denominator"]
        elif kind == "screw":
            data.MateAlignment = alignment
            data.RevolutionType = 1  # swDistancePerRevolution
            data.RevolutionVal = params["travel_per_rev_mm"] / 1000
        elif kind == "rack_pinion":
            data.DiameterType = 1  # swRackTravelPerRevolution
            data.DiameterVal = params["travel_per_rev_mm"] / 1000
    return assembly.CreateMate(data)


def describe_mate(adapter, feature, name, *, guide=False):
    from .io import _MATE_TYPES

    feature = sw_type_info.flagged(feature, "IFeature")
    specific = sw_type_info.flagged(feature.GetSpecificFeature2(), "IMate2")
    number = int(specific.Type)
    kind = next((k for k, v in _MATE_TYPES.items() if v == number), str(number))
    active = adapter._attempt(lambda: feature.IsSuppressed(), None)
    result = {
        "name": name,
        "type": kind,
        "suppressed": bool(active) if active is not None else None,
        "components": [],
        "alignment": int(specific.Alignment),
    }
    for i in range(int(specific.GetMateEntityCount())):
        entity = specific.MateEntity(i)
        result["components"].append(
            adapter._attempt(lambda ent=entity: str(ent.ReferenceComponent.Name2), None)
        )
        if guide:
            # A component pair can have two identical distances on different planes.
            # Read the selected datum in the component's own document language.
            ref_type = int(entity.ReferenceType)
            if ref_type == 3:
                ref = ("plane", str(entity.Reference.Name))
            elif ref_type == 0:
                ref = ("point", tuple(round(float(x), 8) for x in entity.EntityParams[:3]))
            else:
                raise ValueError(f"Unexpected guide entity type {ref_type}")
            result.setdefault("guideRefs", {})[result["components"][-1]] = ref
        elif kind == "coincident":
            # Require an actual planar face. A point or a line can also be coincident.
            def plane_normal(ent=entity):
                face = sw_type_info.flagged(ent.Reference, "IFace2")
                surface = sw_type_info.flagged(face.GetSurface(), "ISurface")
                if not surface.IsPlane():
                    return None
                vector = [float(v) for v in ent.EntityParams[3:6]]
                length = math.hypot(*vector)
                if len(vector) == 3 and math.isfinite(length) and length > 1e-9:
                    return [x / length for x in vector]
                return None

            result.setdefault("planeNormals", []).append(adapter._attempt(plane_normal, None))
    if number in INTERFACES:
        data = sw_type_info.flagged(feature.GetDefinition(), "I" + INTERFACES[number] + "MateFeatureData")
        if number in (5, 6):
            field = INTERFACES[number]
            factor = 1000 if number == 5 else 180 / math.pi
            result["value"] = float(getattr(data, field)) * factor
            if data.IsAdvancedMate:
                result.update(
                    type="limit_" + field.lower(),
                    minimum=getattr(data, "Minimum" + field) * factor,
                    maximum=getattr(data, "Maximum" + field) * factor,
                    reverse=bool(data.FlipDimension),
                )
        elif number == 10:
            result.update(
                type="gear",
                numerator=data.GearRatioNumerator,
                denominator=data.GearRatioDenominator,
                reverse=bool(data.Reverse),
            )
        elif number == 13:
            result.update(
                type="rack_pinion",
                reverse=bool(data.Reverse),
                travel_per_rev_mm=data.DiameterVal * 1000 * (1 if data.DiameterType == 1 else math.pi),
            )
        elif number == 17:
            result.update(type="screw", reverse=bool(data.Reverse))
            if data.RevolutionType == 1:
                result["travel_per_rev_mm"] = data.RevolutionVal * 1000
    return result


def _gear_ratio(params):
    values = (params.get("numerator"), params.get("denominator"))
    if all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values):
        ratio = values[0] / values[1]
        if math.isfinite(ratio) and ratio > 0:
            return ratio
    return None


def mate_difference(kind, names, params, observed):
    """Report the first incompatible property, with original units retained."""
    actual = observed or {}
    expected = {
        "type": kind,
        "suppressed": False,
        "components": sorted(names),
        **{("value" if k == "initial" else k): v for k, v in params.items()
           if kind != "gear" or k not in ("numerator", "denominator")},
    }
    for key, value in expected.items():
        read = actual.get(key)
        if key == "components":
            read = sorted(str(c) for c in read or [])
        if isinstance(value, bool):
            ok = read is value
        elif type(value) in (float, int):
            ok = type(read) in (float, int) and math.isclose(value, read, abs_tol=1e-6, rel_tol=1e-9)
        else:
            ok = read == value
        if not ok:
            units = {
                "travel_per_rev_mm": "mm/rev",
                "minimum": "deg" if kind == "limit_angle" else "mm",
                "maximum": "deg" if kind == "limit_angle" else "mm",
                "value": "deg" if kind == "limit_angle" else "mm",
            }
            return {
                "code": "MATE_PARAMETER_MISMATCH" if observed else "MATE_READBACK_FAILED",
                "mate": kind,
                "field": key,
                "expected": value,
                "actual": read,
                "unit": units.get(key),
                "components": list(names),
                "readComponents": actual.get("components"),
            }
    if kind == "gear":
        # IMate2 may enumerate the gears in the opposite order. Keep the
        # original pair intact for motion sampling and compare in A,B order.
        requested = _gear_ratio(params)
        ordered = list(actual["components"])
        read = _gear_ratio(actual)
        if ordered == list(reversed(names)) and read:
            read = 1 / read
        if not requested or not read or not math.isclose(requested, read, rel_tol=1e-8):
            return {
                "code": "MATE_PARAMETER_MISMATCH", "mate": kind, "field": "ratio",
                "expected": requested, "actual": read, "components": list(names),
                "readComponents": ordered, "unit": None,
                "requestedPair": [params.get("numerator"), params.get("denominator")],
                "readPair": [actual.get("numerator"), actual.get("denominator")],
            }
    return None


def reciprocal_gear_write(names, params, observed):
    """Retry only if the entire verified definition matches the reciprocal."""
    swapped = {**params, "numerator": params["denominator"], "denominator": params["numerator"]}
    if mate_difference("gear", names, params, observed) and not mate_difference("gear", names, swapped, observed):
        return swapped
    return None


def correct_screw_pitch(adapter, model, feature, observed, mm):
    """Only a newly inserted screw mate with one matching editable dimension qualifies."""
    from .io import _assembly_mate_features

    before = observed.get("travel_per_rev_mm")
    if not before or not math.isfinite(before) or not math.isfinite(mm) or mm <= 0:
        raise ValueError("Missing native screw dimension")
    feature = sw_type_info.flagged(feature, "IFeature")
    display = sw_type_info.flagged(feature.GetFirstDisplayDimension(), "IDisplayDimension")
    if display is None or feature.GetNextDisplayDimension(display) is not None:
        raise ValueError("Cannot identify a unique screw dimension")
    dim = sw_type_info.flagged(display.GetDimension2(0), "IDimension")
    if (
        dim is None
        or getattr(dim, "ReadOnly", False)
        or not math.isclose(dim.SystemValue * 1000, before, abs_tol=1e-6)
    ):
        raise ValueError("Dimension differs from the screw mate or is read-only")
    # The caller removes the new mate and verifies rollback on any error.
    dim.SystemValue = mm / 1000
    if not model.EditRebuild3() or any(not i.is_warning for i in collect_rebuild_issues(adapter, model)):
        raise ValueError("Screw dimension rebuild failed")
    fresh = (_assembly_mate_features(adapter, model) or {})[observed["name"]]
    result = describe_mate(adapter, fresh, observed["name"])
    if (
        not math.isclose(dim.SystemValue * 1000, mm, abs_tol=1e-6)
        or result["alignment"] != observed["alignment"]
    ):
        raise ValueError("Screw dimension or alignment changed after rebuild")
    return {
        **result,
        "correction": {
            "field": "travel_per_rev_mm",
            "before": before,
            "after": result.get("travel_per_rev_mm"),
            "method": "native_dimension",
        },
    }


def constraints(adapter, component):
    component = sw_type_info.flagged(component, "IComponent2")
    value = adapter._attempt(lambda: component.GetConstrainedStatus(), None)
    result = {
        "status": STATUS.get(value, "unknown"),
        "fixed": adapter._attempt(lambda: bool(component.IsFixed()), None),
    }

    def remaining():
        import pythoncom
        from win32com.client import VARIANT

        args = []
        for _ in range(6):
            args.extend(
                (
                    VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0),
                    VARIANT(pythoncom.VT_BYREF | pythoncom.VT_DISPATCH, None),
                )
            )
        code = component.GetRemainingDOFs(*args)
        values = []
        for n, label in enumerate(
            (
                "rotation_point",
                "rotation_axis",
                "rotation_point",
                "rotation_axis",
                "translation_axis",
                "translation_axis",
            )
        ):
            status, obj = args[2 * n].value, args[2 * n + 1].value
            if status:
                values.append(
                    {
                        "kind": label,
                        "status": status,
                        "vector": list(obj.ArrayData) if obj is not None else None,
                    }
                )
        return {"code": code, "directions": values}

    result["remaining"] = adapter._attempt(remaining, None)
    result["constraintCode"] = value
    result["remainingStatus"] = {
        0: "restricted",
        1: "unrestricted",
        2: "unavailable",
        3: "failed",
        4: "root",
    }.get((result["remaining"] or {}).get("code"), "unknown")
    return result


def rigid(matrix):
    if len(matrix) != 16 or not all(math.isfinite(v) for v in matrix) or abs(matrix[12] - 1) > 1e-7:
        return False
    a, b, c, d, e, f, g, h, i = matrix[:9]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return abs(det - 1) < 1e-6 and all(
        abs(sum(matrix[p + k] * matrix[q + k] for k in range(3)) - (p == q)) < 1e-6
        for p in (0, 3, 6)
        for q in (0, 3, 6)
    )


def _drive_limit(adapter, model, component, drive, draft=False):
    """Set the current native dimension on a disposable read-only assembly."""
    import pythoncom
    from win32com.client import VARIANT

    from .io import _assembly_mate_features

    sw_type_info.flag_members(model, "IsOpenedReadOnly")
    if draft:
        sw_type_info.flag_members(model, "GetPathName")
        if model.GetPathName() != "":
            raise ValueError("装配预检只允许操作尚未保存的新总装。")
    elif not model.IsOpenedReadOnly():
        raise ValueError("配合驱动仅允许在只读验收副本中执行。")
    name = drive["name"]
    feature = (_assembly_mate_features(adapter, model) or {}).get(name)
    if feature is None:
        raise ValueError(f"未找到限位配合 {name}。")
    before = describe_mate(adapter, feature, name)
    pair = {component, drive["reference"]}
    if (
        len(pair) != 2
        or before["suppressed"] is not False
        or before["type"] != drive["kind"]
        or set(before["components"]) != pair
    ):
        raise ValueError(f"{name} 的类型、抑制状态或配合组件与计划不一致。")
    bounded = drive["kind"].startswith("limit_")
    target = drive["value"]
    lo, hi = (before["minimum"], before["maximum"]) if bounded else (0, max(0, target))
    if not all(math.isfinite(v) for v in (lo, hi, target)) or not lo - 1e-9 <= target <= hi + 1e-9:
        raise ValueError(f"{name} 目标 {target:g} 超出原生限位 [{lo:g}, {hi:g}]。")
    field = "Distance" if drive["kind"].endswith("distance") else "Angle"
    scale = 0.001 if field == "Distance" else math.pi / 180
    data = sw_type_info.flagged(feature.GetDefinition(), f"I{field}MateFeatureData")
    # ModifyDefinition can silently turn a limit into a fixed distance if only
    # the current dimension is assigned. Reassert both bounds and verify after rebuild.
    if bounded:
        data.IsAdvancedMate = True
        setattr(data, "Maximum" + field, hi * scale)
        setattr(data, "Minimum" + field, lo * scale)
    setattr(data, field, min(hi, max(lo, target)) * scale)
    if not feature.ModifyDefinition(data, model, VARIANT(pythoncom.VT_DISPATCH, None)):
        raise ValueError(f"{name} 限位驱动失败，目标 {target:g}。")
    return before


def _verify_limit(before, after, target):
    if any(
        before.get(k) != after.get(k)
        for k in ("type", "name", "components", "suppressed", "alignment", "reverse")
    ) or any(
        not math.isclose(before[k], after.get(k, math.nan), rel_tol=0, abs_tol=1e-8)
        for k in ("minimum", "maximum")
        if k in before
    ):
        raise ValueError(f"{before['name']} 求解后限位、方向或配合对象发生变化，拒绝使用该姿态。")
    if not math.isclose(target, after["value"], rel_tol=0, abs_tol=1e-6):
        raise ValueError(f"{before['name']} 限位目标 {target:g}，重建后回读 {after['value']:g}。")


def angular_planes(reference, current, target, axis):
    """Pick a well-conditioned pair of native principal planes for one small angular step."""
    labels = ("Right Plane", "Top Plane", "Front Plane")
    axis = "XYZ".index(axis)

    def normal(matrix, index):
        return matrix[index * 3 : index * 3 + 3]

    def angle(a, b):
        return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))))

    choices = []
    for i, label in enumerate(labels):
        fixed = normal(reference, i)
        if abs(fixed[axis]) > 1e-6:
            continue
        for j, moving in enumerate(labels):
            start, end = normal(current, j), normal(target, j)
            if max(abs(start[axis]), abs(end[axis])) > 1e-6:
                continue
            a, b = angle(fixed, start), angle(fixed, end)
            step = angle(start, end)
            # Unsigned plane angles fold at 0 and 180. Never cross that branch.
            if not 1e-7 < step <= 60.000001 or abs(abs(b - a) - step) > 1e-5:
                continue
            margin = min(a, b, 180 - a, 180 - b)
            if margin > 5:
                choices.append((round(margin, 6), label, moving, a, b))
    if not choices:
        raise ValueError(
            "未找到可安全驱动的正交基准面，请核实旋转轴与零件局部基准，并将单步转角限制在 60° 内。"
        )
    return max(choices)[1:]


def _unchanged_pose(before, after):
    return set(before) == set(after) and all(
        math.dist(after[k][:12], v[:12]) <= 1e-7 for k, v in before.items()
    )


def _verify_passive_limit(original, observed):
    value = observed.get("value", math.nan)
    _verify_limit(original, observed, value)
    if (
        observed.get("suppressed") is not False
        or not math.isfinite(value)
        or not original["minimum"] - 1e-6 <= value <= original["maximum"] + 1e-6
    ):
        raise ValueError("从动件超出原生限位，或限位尚未恢复。")


@contextmanager
def _passive_limit(adapter, model, assembly, parts, before, request, coupling):
    """Release only the specified redundant follower bound during a discrete input solve.
    Restore it WHILE the input is held, then compare the entire solved assembly.
    """
    from .io import _assembly_mate_features, _component_transforms
    import pythoncom
    from win32com.client import VARIANT

    cfg = request["angular_drive"]
    name = cfg.get("follower_limit")
    if not name:
        yield None
        return

    def get_feature():
        feature = (_assembly_mate_features(adapter, model) or {}).get(name)
        if feature is None:
            raise ValueError("从动限位已丢失，必须丢弃该副本。")
        return sw_type_info.flagged(feature, "IFeature")

    def switch(suppressed):
        if not get_feature().SetSuppression2(0 if suppressed else 1, 1, VARIANT(pythoncom.VT_EMPTY, None)):
            raise ValueError("不能切换从动限位，必须丢弃该副本。")
        if not model.EditRebuild3() or get_feature().IsSuppressed() != suppressed:
            raise ValueError("无法确认从动限位状态，必须丢弃该副本。")

    original = describe_mate(adapter, get_feature(), name)
    follower = cfg["follower"]
    peers = set(original["components"]) - {follower}
    kind = "limit_angle" if coupling["type"] == "gear" else "limit_distance"
    if (
        original["type"] != kind
        or original["suppressed"] is not False
        or len(peers) != 1
        or follower not in original["components"]
        or request["component"] in peers
        or follower == cfg["reference"]
        or follower == request["component"]
    ):
        raise ValueError("限位不属于独立的从动件与固定端。")
    ground = next(iter(peers))
    if ground not in parts or not sw_type_info.flagged(parts[ground], "IComponent2").IsFixed():
        raise ValueError("无法确认从动限位的固定端。")
    _verify_passive_limit(original, original)
    receipt = {"name": name, "type": kind, "ground": ground, "restored": False}
    try:
        switch(True)
        if not _unchanged_pose(before, _component_transforms(adapter, assembly)):
            raise ValueError("分离从动限位后初态变化，拒绝取证。")
        yield receipt
        solved = _component_transforms(adapter, assembly)
    finally:
        if get_feature().IsSuppressed():
            switch(False)
        observed = describe_mate(adapter, get_feature(), name)
        _verify_passive_limit(original, observed)
    if not _unchanged_pose(solved, _component_transforms(adapter, assembly)):
        raise ValueError("恢复限位后机构偏离求解姿态，拒绝取证。")
    receipt.update(
        restored=True, minimum=original["minimum"], maximum=original["maximum"], value=observed["value"]
    )


def _angular_drive(adapter, model, assembly, inventory, before, request):
    """Drive ONE rotor via a transient native angle. Never write follower coordinates."""
    from .io import (
        _assembly_mate_features,
        _remove_rejected_mate,
        _component_transforms,
        _as_com,
        _byref_int,
        default_entities,
        selection_count,
    )

    cfg = request["angular_drive"]
    component = request["component"]
    reference = cfg["reference"]
    draft = request.get("draft_probe", False)
    sw_type_info.flag_members(model, "GetPathName", "IsOpenedReadOnly")
    if model.GetPathName() != "" if draft else not model.IsOpenedReadOnly():
        raise ValueError("临时角度驱动仅允许在未保存的装配预检或只读验收副本中执行。")
    parts = {name: obj for name, _, obj in inventory}
    if component == reference or reference not in parts:
        raise ValueError("旋转驱动需要独立的静止基准。")
    initial = _assembly_mate_features(adapter, model)
    if not initial or cfg["mate"] not in initial:
        raise ValueError("未取得原生传动配合。")
    coupling = describe_mate(adapter, initial[cfg["mate"]], cfg["mate"])
    if (
        coupling["type"] not in ("screw", "gear", "rack_pinion")
        or coupling["suppressed"] is not False
        or set(coupling["components"]) != {component, cfg["follower"]}
    ):
        raise ValueError("传动配合的类型、组件或抑制状态不匹配。")
    native_drive = request.get("limit_drive")
    if native_drive and (
        native_drive["reference"] != reference or native_drive["kind"] not in {"angle", "limit_angle"}
    ):
        raise ValueError("传动输入必须使用同一转轴的原生角度配合。")
    if not native_drive:
        fixed, moving, start, end = angular_planes(
            before[reference], before[component], request["transform"], cfg["axis"]
        )
    model.ClearSelection2(True)
    try:
        with _passive_limit(adapter, model, assembly, parts, before, request, coupling) as passive:
            if native_drive:
                drive = native_drive
                name = drive["name"]
                end = drive["value"]
            else:
                for is_second, (name, plane) in enumerate(((reference, fixed), (component, moving))):
                    obj = parts[name]
                    label = default_entities.entity_name(adapter, plane, owner=obj)
                    feature = _as_com(adapter, obj.FeatureByName(label), "IFeature")
                    if feature is None or not feature.Select2(bool(is_second), 0):
                        raise ValueError(f"无法选择 {name} 的 {plane}。")
                if selection_count(adapter, model) != 2:
                    raise ValueError("角度驱动基准选择不唯一。")
                status = _byref_int()
                rad = math.radians(start)
                mate = assembly.AddMate5(
                    6, 0, False, 0.0, 0.0, 0.0, 0.0, 0.0, rad, rad, rad, False, False, 0, status
                )
                model.ClearSelection2(True)
                if mate is None or status.value != 1 or not model.EditRebuild3():
                    raise ValueError(f"临时角度驱动创建失败，求解状态 {status.value}。")
                active = _assembly_mate_features(adapter, model) or {}
                added = set(active) - set(initial)
                if len(added) != 1 or not set(initial) <= set(active):
                    raise ValueError("无法唯一定位临时角度配合。")
                name = added.pop()
                mounted = _component_transforms(adapter, assembly)
                if not _unchanged_pose(before, mounted):
                    raise ValueError("临时配合改变了起始姿态，拒绝取证。")
                drive = {"kind": "angle", "name": name, "reference": reference, "value": end}
            original = _drive_limit(adapter, model, component, drive, draft)
            if not model.EditRebuild3() or any(
                not issue.is_warning for issue in collect_rebuild_issues(adapter, model)
            ):
                raise ValueError("角度驱动未完成求解。")
            result = describe_mate(adapter, _assembly_mate_features(adapter, model)[name], name)
            _verify_limit(original, result, end)
            solved = _component_transforms(adapter, assembly)
    finally:
        model.ClearSelection2(True)
        current = _assembly_mate_features(adapter, model)
        added = set(current or {}) - set(initial)
        if added:
            if native_drive or len(added) != 1:
                raise ValueError("临时驱动清理时发现意外配合，必须丢弃该副本。")
            transient = added.pop()
            info = describe_mate(adapter, current[transient], transient)
            if info["type"] != "angle" or set(info["components"]) != {component, reference}:
                raise ValueError("临时驱动配合无法确认，必须丢弃该副本。")
        if (
            current is None
            or not _remove_rejected_mate(adapter, model, initial, current)
            or not model.EditRebuild3()
        ):
            raise ValueError("临时驱动清理失败，必须丢弃该副本。")
    restored = _assembly_mate_features(adapter, model)
    if (
        not restored
        or set(restored) != set(initial)
        or describe_mate(adapter, restored[cfg["mate"]], cfg["mate"]) != coupling
    ):
        raise ValueError("临时驱动结束后原有传动关系发生变化。")
    released = _component_transforms(adapter, assembly)
    if not _unchanged_pose(solved, released):
        raise ValueError("移除临时驱动后机构未保持求解姿态。")
    if passive:
        final_limit = describe_mate(adapter, restored[passive["name"]], passive["name"])
        if final_limit["suppressed"] is not False or any(
            abs(final_limit[k] - passive[k]) > 1e-6 for k in ("minimum", "maximum", "value")
        ):
            raise ValueError("释放驱动后限位状态发生变化。")
    receipt = {"mate": cfg["mate"], "restored": True, "passiveLimit": passive}
    if not native_drive:
        receipt.update(referencePlane=fixed, driverPlane=moving, start=start, end=end, removed=True)
    return receipt, released


def _solve_with_driver_hold(adapter, model, assembly, part, transform):
    """Some SW solves return success but leave the carrier at its old pose.

    Hold only the requested driver during the rebuild. Followers are always
    positioned by native constraints, and the driver is released before readback.
    """
    from .io import _apply_component_state, _assembly_mate_features, _component_transforms

    sw_type_info.flag_members(model, "IsOpenedReadOnly")
    if not model.IsOpenedReadOnly() or part.IsFixed():
        raise ValueError("临时支承试动仅允许在只读副本上移动浮动驱动件。")
    initial = _assembly_mate_features(adapter, model)
    if not initial:
        raise ValueError("临时支承试动无法核对原生配合。")
    manager = sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")

    def hold(enabled):
        _apply_component_state(model, assembly, part, {"fixed": not enabled}, enabled, None,
                               manager.CreateSelectData())
        model.ClearSelection2(True)
        if bool(part.IsFixed()) != enabled or not model.EditRebuild3():
            raise ValueError("试动驱动件的临时固定或释放失败。")

    try:
        part.Transform2 = transform
        hold(True)
        if any(not issue.is_warning for issue in collect_rebuild_issues(adapter, model)):
            raise ValueError("临时驱动导致配合冲突。")
        solved = _component_transforms(adapter, assembly)
    finally:
        if part.IsFixed():
            hold(False)
    released = _component_transforms(adapter, assembly)
    if (set(_assembly_mate_features(adapter, model) or {}) != set(initial)
            or not _unchanged_pose(solved, released)):
        raise ValueError("释放临时驱动后配合或求解位姿发生变化。")
    return released


def execute(adapter: Any, request: dict):
    from .io import (
        _active_assembly,
        _active_assembly_inventory,
        _assembly_mate_features,
        _component_transforms,
    )

    op = request["action"]
    if op in {"list_mates", "inspect_mate"}:
        model, assembly, identity = _active_assembly(adapter)
    else:
        model, assembly, identity, inventory = _active_assembly_inventory(adapter)
    if request.get("assembly_path") and ntpath.normcase(ntpath.normpath(identity)) != ntpath.normcase(
        ntpath.normpath(request["assembly_path"])
    ):
        raise ValueError("Assembly changed before pose operation")
    if op in {"add_lock_mates", "add_guide_mates"}:
        from .lock_batch import create_batch

        return create_batch(adapter, model, assembly, identity, inventory, request["mates"],
                            guide=op == "add_guide_mates")
    if op in {"list_mates", "inspect_mate"}:
        features = _assembly_mate_features(adapter, model)
        if features is None:
            raise ValueError("Could not enumerate mate group")
        mates = []
        for name, feature in features.items():
            if op == "inspect_mate" and name != request["name"]:
                continue
            try:
                mates.append(describe_mate(adapter, feature, name))
            except Exception as exc:
                mates.append({"name": name, "error": str(exc)[:240]})
        if op == "inspect_mate" and not mates:
            raise ValueError("Unknown mate name")
        return {"mates": mates, "assembly_path": identity}
    matches = [(name, c) for name, _, c in inventory if name == request["component"]]
    if len(matches) != 1:
        raise ValueError("Expected a unique component instance name")
    name, part = matches[0]
    part = sw_type_info.flagged(part, "IComponent2")
    if op == "component_clearance":
        import pythoncom
        from win32com.client import VARIANT

        others = [c for n, _, c in inventory if n == request["other"] and n != name]
        if len(others) != 1:
            raise ValueError("Expected a different unique component")
        points = [VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None) for _ in range(2)]
        distance = sw_type_info.flagged(model, "IModelDoc2").ClosestDistance(part, others[0], *points)
        if distance is None or not math.isfinite(distance) or distance < 0:
            raise ValueError("No native minimum-distance solution")
        return {
            "assembly_path": identity,
            "distance_mm": distance * 1000,
            "components": [name, request["other"]],
            "points_mm": [[v * 1000 for v in p.value] for p in points if isinstance(p.value, (tuple, list))],
        }
    if op == "get_component_dof":
        return {"component": name, **constraints(adapter, part)}
    batch = op == "set_component_poses"
    targets = request["targets"] if batch else [request]
    if (op not in {"set_component_pose", "set_component_poses"} or not request.get("assembly_path")
            or not 1 <= len(targets) <= 16 or any(not rigid(t["transform"]) for t in targets)):
        raise ValueError("Expected an absolute rigid transform for the specified assembly")
    if part.IsSuppressed() or part.IsFixed():
        raise ValueError("Cannot drive a suppressed or fixed component")
    before = _component_transforms(adapter, assembly)
    if not batch:
        receipt, _ = _solve_pose(adapter, model, assembly, identity, inventory, name, part, before, request)
        return receipt

    sw_type_info.flag_members(model, "IsOpenedReadOnly")
    if not model.IsOpenedReadOnly():
        raise ValueError("Batch sampling requires a read-only assembly copy")
    if (len(before) != len(inventory) or before.keys() != {row[0] for row in inventory}
            or not all(rigid(t) for t in before.values())):
        raise ValueError("Incomplete assembly pose before sampling")
    result = {"component": name, "assembly_path": identity, "frames": [], "initial": before}
    for index, target in enumerate(targets):
        try:
            active = adapter._get_attr_or_call(adapter.swApp.ActiveDoc, "GetPathName")
            if not active or ntpath.normcase(ntpath.normpath(active)) != ntpath.normcase(ntpath.normpath(identity)):
                raise ValueError("Active assembly changed during sampling")
            step = {**target, "assembly_path": identity, "component": name, "draft_probe": False}
            receipt, after = _solve_pose(adapter, model, assembly, identity, inventory, name, part, before, step)
            if not all(rigid(t) for t in after.values()):
                raise ValueError("Invalid solved component transform")
            if receipt["translationErrorMm"] > 0.001 or receipt["rotationMatrixError"] > math.radians(0.001) * math.sqrt(2):
                raise ValueError(f"Driver missed target: {receipt['translationErrorMm']:.6g} mm, "
                                 f"rotation matrix error {receipt['rotationMatrixError']:.6g}")
            result["frames"].append({"index": index, "receipt": receipt, "transforms": after})
            before = after
        except Exception as exc:
            result.update(failed_index=index, failure=str(exc)[:500])
            break
    result["configurations"] = {n: obj.ReferencedConfiguration for n, _, obj in inventory}
    return result


def _solve_pose(adapter, model, assembly, identity, inventory, name, part, before, request):
    from .io import _assembly_mate_features, _component_transforms

    drive = request.get("limit_drive")
    angular = request.get("angular_drive")
    used_hold = False
    after = None
    if angular and drive:
        original = describe_mate(
            adapter, _assembly_mate_features(adapter, model)[drive["name"]], drive["name"]
        )
    if angular:
        angle_receipt, after = _angular_drive(adapter, model, assembly, inventory, before, request)
    elif drive:
        original = _drive_limit(adapter, model, name, drive, request.get("draft_probe", False))
    else:
        sw_type_info.flag_members(adapter.swApp, "GetMathUtility")
        math_util = sw_type_info.flagged(adapter.swApp.GetMathUtility(), "IMathUtility")
        transform = math_util.CreateTransform(double_array(request["transform"]))
        solved = part.SetTransformAndSolve3(transform, True)
        if request.get("passive_supports") and not request.get("draft_probe") and (
            not solved or math.dist(part.Transform2.ArrayData[:12], request["transform"][:12]) > 1e-7
        ):
            after = _solve_with_driver_hold(
                adapter, model, assembly, part, math_util.CreateTransform(double_array(request["transform"]))
            )
            used_hold = True
        elif not solved:
            raise ValueError("SetTransformAndSolve3 failed")
    # Temporary drivers already rebuilt on release and verified the resulting placement.
    if (after is None and not model.EditRebuild3()) or any(not x.is_warning for x in collect_rebuild_issues(adapter, model)):
        raise ValueError("Unsolved assembly after pose change")
    receipt = {"angular": angle_receipt} if angular else {}
    if drive:
        feature = (_assembly_mate_features(adapter, model) or {}).get(drive["name"])
        if feature is None:
            raise ValueError("重建后无法重新定位限位配合。")
        observed = describe_mate(adapter, feature, drive["name"])
        _verify_limit(original, observed, drive["value"])
        receipt["limit"] = observed
    if after is None:
        after = _component_transforms(adapter, assembly)
    if name not in after or set(before) != set(after):
        raise ValueError("Incomplete component transform readback")
    return {
        "assembly_path": identity,
        "component": name,
        **receipt,
        "method": ("limit_mate" if drive["kind"].startswith("limit_") else "dimension")
        if drive
        else "temporary_angle"
        if angular
        else "temporary_driver_hold"
        if used_hold
        else "SetTransformAndSolve3",
        "translationErrorMm": math.dist(after[name][9:12], request["transform"][9:12]) * 1000,
        "rotationMatrixError": math.dist(after[name][:9], request["transform"][:9]),
        "transform": list(after[name]),
        "moved": sorted(n for n in after if after[n] != before[n]),
    }, after
