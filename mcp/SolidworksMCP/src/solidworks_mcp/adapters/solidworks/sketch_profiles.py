"""Read the planar sketches consumed by features in the active part without editing them."""

from __future__ import annotations

import math
from typing import Any

from .. import sw_type_info as sw
from .com_utils import as_list
from .feature_walk import walk_feature_tree
from .features import _loft_pick_to_model
from .io import _doc_type, _sub_features


def equation_parameters(spline: Any) -> list[Any]:
    """Read the native equation with the same COM signature during creation and inspection."""
    import pythoncom
    from win32com.client import VARIANT

    value_types = (
        [pythoncom.VT_BSTR] * 3 + [pythoncom.VT_R8] * 2 + [pythoncom.VT_BOOL]
        + [pythoncom.VT_R8] * 3 + [pythoncom.VT_BOOL] * 2
    )
    outputs = [VARIANT(pythoncom.VT_BYREF | kind, "" if kind == pythoncom.VT_BSTR else 0)
               for kind in value_types]
    if not spline.GetEquationParameters2(*outputs):
        raise RuntimeError("SolidWorks could not read back the equation-driven curve.")
    return [out.value for out in outputs]


def _segment(adapter, sketch, raw):
    sw.flag_members(raw, "GetType")
    if raw.ConstructionGeometry:
        return {}
    kind = raw.GetType()
    if kind == 0:
        sw.flag_members(raw, "GetStartPoint2", "GetEndPoint2")
        points = [raw.GetStartPoint2(), raw.GetEndPoint2()]
        result = {"type": "line"}
    elif kind == 3:
        sw.flag_members(raw, "GetPoints2", "GetEquationParameters2")
        points = as_list(raw.GetPoints2())
        if len(points) < 2:
            return None
        points = [points[0], points[-1]]
        result = {"type": "spline"}
        values = adapter._attempt(lambda: equation_parameters(raw), None)
        if values and values[1]:
            result["equation"] = dict(zip(("x", "y", "z", "start", "end"), values[:5]))
    else:
        return None
    ends = []
    for point in points:
        xyz = _loft_pick_to_model(adapter, sketch, [float(point.X), float(point.Y), float(point.Z)])
        if len(xyz) != 3 or not all(math.isfinite(v) for v in xyz):
            return None
        ends.append([round(v * 1000, 8) for v in xyz])
    return {**result, "endpoints_mm": ends}


def _profile(adapter, child):
    sketch = sw.flagged(child.GetSpecificFeature2(), "ISketch")
    raw = as_list(sketch.GetSketchSegments())
    segments = []
    incomplete = len(raw) > 128
    for item in raw[:128]:
        data = adapter._attempt(lambda item=item: _segment(adapter, sketch, item), None)
        if data is None:
            incomplete = True
        elif data:
            segments.append(data)
    return {"sketch": str(child.Name), "segments": segments, "incomplete": incomplete}


def read_profiles(adapter):
    model = adapter._sync_current_model_from_active()
    if model is None or _doc_type(adapter) != 1:
        raise ValueError("Activate a SolidWorks part to inspect sketch profiles.")
    profiles, skipped = [], []
    budget = 512
    for item in walk_feature_tree(adapter, sw.flagged(model, "IModelDoc2")):
        if item.type_name.endswith("Folder") or item.type_name == "ProfileFeature":
            continue
        feature = item.feature
        sw.flag_members(feature, "GetFirstSubFeature", "IsRolledBack")
        if feature.IsSuppressed() or feature.IsRolledBack():
            continue
        for child in _sub_features(adapter, feature):
            if child.GetTypeName2() != "ProfileFeature" or child.IsSuppressed():
                continue
            sw.flag_members(child, "GetSpecificFeature2")
            profile = adapter._attempt(lambda child=child: _profile(adapter, child), None)
            if profile is None:
                skipped.append(str(child.Name))
                continue
            budget -= len(profile["segments"])
            if budget < 0 or len(profiles) >= 64:
                return {"profiles": profiles, "truncated": True, "skipped": skipped}
            profiles.append({"feature": item.name, "feature_type": item.type_name, **profile})
    return {"profiles": profiles, "truncated": False, "skipped": skipped}
