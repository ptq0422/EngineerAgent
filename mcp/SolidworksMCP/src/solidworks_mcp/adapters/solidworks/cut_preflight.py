"""Check a rectangular blind cut against disposable copies of the target solids."""

from __future__ import annotations

from typing import Any

from .. import sw_type_info
from .com_utils import as_list, dispatch_array, double_array
from .io import _solid_bodies


def rectangular_cut_misses(
    adapter: Any, name: str, depth: float, both_directions: bool, scope: list[Any]
) -> bool:
    """Return true only if the kernel proves every swept box misses every body.

    Dimensions are read from the closed sketch in metres. An unreadable or
    unsupported profile falls back to the ordinary native feature attempt.
    """
    model = sw_type_info.flagged(adapter.currentModel, "IModelDoc2")
    if model.GetType() != adapter.constants["swDocPART"]:
        return False
    feature = sw_type_info.flagged(model.FeatureByName(name), "IFeature")
    sketch = sw_type_info.flagged(feature.GetSpecificFeature2(), "ISketch")
    edges = []
    for raw_segment in as_list(sketch.GetSketchSegments()):
        segment = sw_type_info.flagged(raw_segment, "ISketchSegment")
        if segment.ConstructionGeometry:
            continue
        if segment.GetType() != 0:  # swSketchLINE
            return False
        line = sw_type_info.flagged(raw_segment, "ISketchLine")
        points = (line.GetStartPoint2(), line.GetEndPoint2())
        edges.append(tuple((round(float(p.X), 10), round(float(p.Y), 10)) for p in points))

    xs = sorted({x for edge in edges for x, _ in edge})
    ys = sorted({y for edge in edges for _, y in edge})
    if len(edges) != 4 or len(xs) != 2 or len(ys) != 2:
        return False
    left, right = xs
    bottom, top = ys
    corners = ((left, bottom), (left, top), (right, top), (right, bottom))
    if {frozenset(edge) for edge in edges} != {
        frozenset((corners[i - 1], corner)) for i, corner in enumerate(corners)
    }:
        return False

    part = sw_type_info.flagged(model, "IPartDoc")
    bodies = scope or _solid_bodies(adapter, part)
    if not bodies:
        return False
    transform = sw_type_info.flagged(sketch.ModelToSketchTransform, "IMathTransform").Inverse()
    app = sw_type_info.flagged(adapter.swApp, "ISldWorks")
    modeler = sw_type_info.flagged(app.GetModeler(), "IModeler")
    # Unidirectional cuts try both signs. Their union is the box from -depth
    # to +depth, whereas a mid-plane cut uses depth as the total thickness.
    half_span = depth / 2 if both_directions else depth
    # Pad slightly to avoid rejecting a marginal intersection at kernel tolerance.
    pad = 1e-7
    box_dimensions = double_array([
        (left + right) / 2, (bottom + top) / 2, -half_span - pad,
        0.0, 0.0, 1.0, right - left + 2 * pad, top - bottom + 2 * pad, 2 * (half_span + pad),
    ])
    import pythoncom
    from win32com.client import VARIANT

    prism = sw_type_info.flagged(modeler.CreateBodyFromBox3(box_dimensions), "IBody2")
    if not prism.ApplyTransform(transform):
        return False
    copies = [sw_type_info.flagged(body, "IBody2").Copy() for body in bodies]
    if not all(copies):
        return False
    outputs = [VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None) for _ in range(3)]
    # swBodyInterference_OptionDefault checks overlap without returning bodies.
    intersects = modeler.CheckInterference3(dispatch_array(copies), dispatch_array([prism]), 1, *outputs)
    return intersects is False
