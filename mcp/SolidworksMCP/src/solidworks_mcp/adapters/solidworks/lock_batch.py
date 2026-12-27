"""Create locks or saved-pose guides against one assembly snapshot and verify as a unit."""

import json

from .. import sw_type_info
from ..component_identity import ComponentReference, resolve_component
from . import io
from .com_utils import dispatch_array, selection_count
from .guide_batch import create_guide, prepare_guides
from .mechanism import _unchanged_pose, describe_mate, mate_difference, rigid
from .rebuild_inspector import collect_rebuild_issues


def create_lock(assembly, first, second):
    data = sw_type_info.flagged(assembly.CreateMateData(io._MATE_TYPES["lock"]), "ILockMateFeatureData")
    data.EntitiesToMate = dispatch_array([first, second])
    return assembly.CreateMate(data)


def _prepare(inventory, identity, items, before, adapter, guide):
    pairs = []
    seen = set()
    for name, feature in before.items():
        if not guide and feature.GetTypeName2() == "MateLock":
            existing = describe_mate(adapter, feature, name)
            if existing["suppressed"] is not True:
                seen.add(frozenset(existing["components"]))
    fixed = {}
    for item in items:
        if item["alignment"].strip().lower() not in io._MATE_ALIGNMENTS:
            raise ValueError("Unknown mate alignment")
        pair = []
        for field in ("component_a", "component_b"):
            ref = item[field]
            if isinstance(ref, dict):
                ref = ComponentReference.model_validate(ref)
            row = resolve_component(ref, inventory, identity)
            if row[0] not in fixed:
                if adapter._get_attr_or_call(row[2], "IsSuppressed"):
                    raise ValueError(f"Suppressed component: {row[0]}")
                fixed[row[0]] = adapter._get_attr_or_call(row[2], "IsFixed")
            pair.append(row)
        key = frozenset(row[0] for row in pair)
        if len(key) != 2 or key in seen or all(fixed[n] for n in key):
            raise ValueError(f"Duplicate, self or doubly fixed mate: {sorted(key)}")
        if not guide:
            seen.add(key)
        pairs.append(pair)
    return pairs


def _read_added(adapter, model, before, expected, *, rollback=False):
    after = io._assembly_mate_features(adapter, model)
    if after is None or not before.keys() <= after.keys():
        raise ValueError("Cannot verify original mate inventory")
    added = {}
    for name, feature in after.items():
        if name in before:
            continue
        native = describe_mate(adapter, feature, name, guide=bool(expected and expected[0][0] != "lock"))
        for index, (kind, names, params) in enumerate(expected):
            if index in added:
                continue
            if rollback:
                # A rejected mate can be suppressed or have a wrong distance.
                if native["type"] != kind or sorted(native["components"]) != sorted(names):
                    continue
            elif mate_difference(kind, names, params, native):
                continue
            added[index] = (feature, native)
            break
        else:
            raise ValueError(f"Unexpected mate in batch: {name}")
    return added


def _same_pose(adapter, assembly, poses):
    current = io._component_transforms(adapter, assembly)
    return all(rigid(t) for t in current.values()) and _unchanged_pose(poses, current)


def _restore(adapter, model, assembly, before, poses, attempted):
    # Refuse deletion if an unrelated feature appeared or any original disappeared.
    added = _read_added(adapter, model, before, attempted, rollback=True)
    if added:
        model.ClearSelection2(True)
        for index, (feature, _) in enumerate(added.values()):
            if not io._as_com(adapter, feature, "IFeature").Select2(index > 0, 0):
                return False
        if selection_count(adapter, model) != len(added) or not model.Extension.DeleteSelection2(0):
            return False
    if not model.ForceRebuild3(False) or any(not i.is_warning for i in collect_rebuild_issues(adapter, model)):
        return False
    restored = io._assembly_mate_features(adapter, model)
    return (restored is not None and restored.keys() == before.keys()
            and _same_pose(adapter, assembly, poses))


def create_batch(adapter, model, assembly, identity, inventory, items, *, guide=False):
    before = io._assembly_mate_features(adapter, model)
    if before is None:
        raise ValueError("Cannot read original mate inventory")
    pairs = _prepare(inventory, identity, items, before, adapter, guide)
    poses = io._component_transforms(adapter, assembly)
    if (len(poses) != len(inventory) or poses.keys() != {row[0] for row in inventory}
            or not all(rigid(t) for t in poses.values())):
        raise ValueError("Incomplete component placement snapshot")
    guides = prepare_guides(adapter, items, pairs, poses) if guide else []
    attempted = []
    index = None
    try:
        model.ClearSelection2(True)
        for index, (first, second) in enumerate(pairs):
            item = items[index]
            kind = item["mate_type"].strip().lower()
            params = {"value": item["distance"]} if kind == "distance" else {}
            if guide:
                selectors, _ = guides[index]
                params["guideRefs"] = {
                    name: ("point", tuple(round(x, 8) for x in poses[name][9:12])) if origin else ("plane", local)
                    for _, name, local, origin in selectors
                }
            attempted.append((kind, [first[0], second[0]], params))
            if guide:
                create_guide(adapter, model, assembly, item, guides[index])
            elif create_lock(assembly, first[2], second[2]) is None:
                raise ValueError(f"Rejected lock #{index + 1}: {first[0]} / {second[0]}")
        index = None
        if not model.EditRebuild3():
            raise ValueError("Mate batch rebuild failed")
        errors = [i.feature for i in collect_rebuild_issues(adapter, model) if not i.is_warning]
        if errors:
            raise ValueError(f"Rebuild errors: {errors}")
        added = _read_added(adapter, model, before, attempted)
        if len(added) != len(pairs):
            raise ValueError("Missing mates after rebuild")
        if not _same_pose(adapter, assembly, poses):
            raise ValueError("Component placement changed after mating")
        results = []
        for key, (kind, names, _) in enumerate(attempted):
            item = items[key]
            results.append({
                "native": added[key][1], "mate_type": kind, "alignment": item["alignment"].strip().lower(),
                "components": names, "component_paths": [row[1] for row in pairs[key]],
                "entities": [item["entity_a"], item["entity_b"]] if guide else names,
                "distance": item["distance"] or None, "angle": item["angle"] or None,
                "geometry_moved": False, "moved_components": [],
            })
        return {"mates": results}
    except Exception as exc:
        restored = adapter._attempt(lambda: _restore(adapter, model, assembly, before, poses, attempted), False)
        failure = {"code": "GUIDE_BATCH_FAILED" if guide else "LOCK_BATCH_FAILED",
                   "rollback": "restored" if restored else "unverified",
                   "attempted": len(attempted), "cause_index": index}
        return {"failure": failure, "message": f"MATE_FAILURE {json.dumps(failure)} {exc}"}
    finally:
        adapter._attempt(lambda: model.ClearSelection2(True))
