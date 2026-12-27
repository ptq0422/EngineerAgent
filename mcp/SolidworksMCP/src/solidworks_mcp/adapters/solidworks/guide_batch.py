"""Default-plane guides that must already be satisfied at the starting pose."""

import math

from . import default_entities, io
from .com_utils import selection_count


def prepare_guides(adapter, items, pairs, poses):
    defaults = {}
    seen = set()
    guides = []
    for item, pair in zip(items, pairs, strict=True):
        kind = item["mate_type"].strip().lower()
        distance = item["distance"]
        if (kind not in {"coincident", "distance"} or item["alignment"].strip().lower() != "closest"
                or item["angle"] or not math.isfinite(distance) or distance < 0
                or (kind == "coincident" and distance != 0)
                or any(item.get("face_" + side) is not None for side in "ab")):
            raise ValueError("Expected a saved-pose coincident or distance guide")
        names = [row[0] for row in pair]
        entities = [item["entity_" + side] for side in "ab"]
        indices = [default_entities.default_index(e or "") for e in entities]
        if None in indices or indices == [3, 3]:
            raise ValueError("Expected two default planes or an origin and a default plane")
        key = frozenset(zip(names, indices, strict=True))
        if key in seen:
            raise ValueError(f"Duplicate guide: {names} / {entities}")
        seen.add(key)
        flip = False
        if 3 in indices:
            flip = io._origin_distance_flip(names, entities, poses, distance)
        else:
            a, b = (poses[n] for n in names)
            normals = [pose[6-3*i:9-3*i] for pose, i in zip((a, b), indices, strict=True)]
            dot = sum(normals[0][i] * normals[1][i] for i in range(3))
            gap = abs(sum((b[9+i] - a[9+i]) * normals[0][i] for i in range(3))) * 1000
            if abs(abs(dot) - 1) > 1e-7 or not math.isclose(gap, distance, abs_tol=1e-5):
                raise ValueError(f"Guide would change the saved pose: {names} / {entities}")
        selectors = []
        for (name, _, component), index in zip(pair, indices, strict=True):
            if name not in defaults:
                defaults[name] = default_entities.read_defaults(adapter, component)
            local = defaults[name].name_of(index)
            if not local or not defaults[name].readable:
                raise ValueError(f"Cannot identify default geometry on {name}")
            selectors.append((component, name, local, index == 3))
        guides.append((selectors, flip))
    return guides


def create_guide(adapter, model, assembly, item, guide):
    selectors, flip = guide
    model.ClearSelection2(True)
    try:
        for pos, (component, name, local, origin) in enumerate(selectors):
            feature = component.FeatureByName(local)
            if feature is None:
                raise ValueError(f"Missing {name} / {local}")
            if origin:
                io._select_component_origin(adapter, model, feature, name, bool(pos))
            elif not io._as_com(adapter, feature, "IFeature").Select2(bool(pos), 0):
                raise ValueError(f"Cannot select {name} / {local}")
        if selection_count(adapter, model) != 2:
            raise ValueError("Expected two selected guide references")
        kind = item["mate_type"].strip().lower()
        status = io._byref_int()
        distance = item["distance"] / 1000.0
        mate = assembly.AddMate5(io._MATE_TYPES[kind], io._MATE_ALIGNMENTS["closest"], flip,
                                 distance, distance, distance, 0., 0., 0., 0., 0., False, False, 0, status)
        if mate is None or status.value != 1:
            raise ValueError(f"Rejected {kind} guide: {status.value} {io._MATE_ERRORS.get(status.value, '')}")
    finally:
        model.ClearSelection2(True)
