"""Native mechanical mates, constraint observations and solver-driven assembly poses."""

from __future__ import annotations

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


def describe_mate(adapter, feature, name):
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


def execute(adapter: Any, request: dict):
    from .io import (
        _active_assembly_inventory,
        _assembly_mate_features,
        _component_transforms,
    )

    model, assembly, identity, inventory = _active_assembly_inventory(adapter)
    op = request["action"]
    if request.get("assembly_path") and ntpath.normcase(ntpath.normpath(identity)) != ntpath.normcase(
        ntpath.normpath(request["assembly_path"])
    ):
        raise ValueError("Assembly changed before pose operation")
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
    if op != "set_component_pose" or not request.get("assembly_path") or not rigid(request["transform"]):
        raise ValueError("Expected an absolute rigid transform for the specified assembly")
    if part.IsSuppressed() or part.IsFixed():
        raise ValueError("Cannot drive a suppressed or fixed component")
    before = _component_transforms(adapter, assembly)
    sw_type_info.flag_members(adapter.swApp, "GetMathUtility")
    math_util = sw_type_info.flagged(adapter.swApp.GetMathUtility(), "IMathUtility")
    transform = math_util.CreateTransform(double_array(request["transform"]))
    if not part.SetTransformAndSolve3(transform, True):
        raise ValueError("SetTransformAndSolve3 failed")
    if not model.EditRebuild3() or any(not x.is_warning for x in collect_rebuild_issues(adapter, model)):
        raise ValueError("Unsolved assembly after pose change")
    after = _component_transforms(adapter, assembly)
    if name not in after or set(before) != set(after):
        raise ValueError("Incomplete component transform readback")
    return {
        "assembly_path": identity,
        "component": name,
        "transform": list(after[name]),
        "moved": sorted(n for n in after if after[n] != before[n]),
    }
