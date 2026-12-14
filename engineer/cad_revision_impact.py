"""Trace declared v2 references separately from differences in named draw calls."""
from collections import defaultdict, deque
import json

from cad_geometry_checks import parse_anchor
from cad_plan_contract import (
    HOSTED_MEASUREMENT_EDGES, HOSTED_OPENING_KINDS, _operation_dependencies,
    _operation_outputs, _reference_list, _same_view_references, pattern_members,
)


def _objects(model):
    return {item["id"]: item for section in ("views", "features", "operations", "annotations")
            for item in model.get(section, [])}


def _diff(before, after):
    return dict(added=sorted(after.keys() - before.keys()), removed=sorted(before.keys() - after.keys()),
                changed=sorted(k for k in before.keys() & after.keys() if before[k] != after[k]))


def _calls(payload):
    calls, ids = payload.get("calls"), payload.get("callOutputs")
    if calls is None or ids is None or len(calls) != len(ids):
        return None
    result = {}
    for key, call in zip(ids, calls):
        if not key:
            continue
        if key in result:
            return None
        # Persisted tasks use lists where a fresh compiler may return tuples.
        result[key] = json.loads(json.dumps(call))
    return result


class PlanDependencies:
    """Edges point from an input to its consumers. No ID prefix inference."""

    def __init__(self, model):
        self.users = defaultdict(set)
        self.views = {v.id: v.id for v in model.views}
        owners = dict(_operation_outputs([*model.operations, *model.annotations]))
        for view in model.views:
            if view.parent_view_id:
                self.users[view.parent_view_id].add(view.id)
        for feature in model.features:
            key, kind, geometry = feature.id, feature.kind.casefold(), feature.geometry
            self.views[key] = feature.view
            self.users[feature.view].add(key)
            for edge in HOSTED_MEASUREMENT_EDGES.get(kind, ()):
                owners[f"{key}.{edge}"] = key
            if isinstance(source := geometry.get("radius_from"), str):
                self.users[source].add(key)
            if kind in HOSTED_OPENING_KINDS:
                wall = geometry["wall"]
                self.users[wall].add(key)
                self.users[key].add(wall)  # The wall is cut around its openings.
                if region := geometry.get("opens_into"):
                    self.users[region].add(key)
        for group, members in pattern_members(model.features).items():
            for member in members:
                self.users[member].add(group)
        for link in model.point_links:
            self.users[link.source].add(link.target)
        for op in [*model.operations, *model.annotations]:
            self.views[op.id] = op.view_id
            refs = set(_operation_dependencies(op, owners))
            refs.update(_same_view_references(op))
            for name in ("outline", "feature_refs", "features", "section_view", "parent_view"):
                refs.update(_reference_list(op.inputs.get(name)))
            refs.update(parse_anchor(a)[0] for a in op.inputs.get("angle_anchors") or [])
            if op.view_id:
                refs.add(op.view_id)
            for ref in refs:
                self.users[owners.get(ref, ref)].add(op.id)

    def trace(self, roots):
        """One shortest predecessor per node keeps cyclic hosted references bounded."""
        queue = deque(sorted(roots))
        parents = dict.fromkeys(queue)
        while queue:
            key = queue.popleft()
            for user in sorted(self.users.get(key, ())):
                if user not in parents:
                    parents[user] = key
                    queue.append(user)
        return parents



def revision_impact(previous, edited, model, payload):
    before = previous.get("planV2")
    if not before:
        return None
    delta = _diff(_objects(before), _objects(edited))
    roots = set(delta["added"] + delta["changed"])
    # Link IDs have their own namespace. A changed constraint drives its target.
    def links(plan):
        return {item["id"]: item for item in plan.get("point_links", [])}

    old, new = links(before), links(edited)
    for key in old.keys() | new.keys():
        if old.get(key) != new.get(key):
            roots.update(rows[key]["target"] for rows in (old, new) if key in rows)
    graph = PlanDependencies(model)
    parents = graph.trace(roots)
    old_calls, new_calls = _calls(previous), _calls(payload)
    outputs = _diff(old_calls, new_calls) if old_calls is not None and new_calls is not None else None
    views = sorted({graph.views[key] for key in parents if graph.views.get(key)})
    return dict(objects=delta, parents=parents, views=views, outputs=outputs)
