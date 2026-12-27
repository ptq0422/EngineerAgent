"""Exercise the native batch path without modifying a desktop user's assembly."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solidworks_mcp.adapters.solidworks import io, mechanism
from solidworks_mcp.adapters.solidworks import lock_batch as batch
from solidworks_mcp.tools.modeling import AddMateInput


@pytest.fixture
def rig(monkeypatch):
    def attempt(fn, default=None):
        try:
            return fn()
        except Exception:
            return default

    adapter = SimpleNamespace(_attempt=attempt, _get_attr_or_call=getattr)
    model = Mock()
    assembly = Mock()
    names = ["base"] + [f"slide-{i}" for i in range(8)]
    inventory = [(n, f"C:/{n}.SLDPRT", SimpleNamespace(Name2=n, IsFixed=False, IsSuppressed=False)) for n in names]
    request = {"action": "add_lock_mates", "assembly_path": "C:/test.SLDASM", "mates": [
        AddMateInput(component_a="base", component_b=n, mate_type="lock").model_dump() for n in names[1:]]}
    original = Mock()
    original.GetTypeName2.return_value = "MateCoincident"
    tree = {"original": original}
    poses = dict.fromkeys(names, (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0))
    selected = []
    model.ClearSelection2.side_effect = lambda _: selected.clear()

    def delete(_):
        for name in selected:
            del tree[name]
        return True

    def create(data):
        name = f"Lock{len(tree)}"
        feature = Mock()
        feature.GetTypeName2.return_value = "MateLock"
        feature.Select2.side_effect = lambda append, mark: selected.append(name) or True
        feature.info = {"name": name, "type": "lock", "suppressed": False,
                        "components": [part.Name2 for part in reversed(data.EntitiesToMate)]}
        tree[name] = feature
        return feature

    model.Extension.DeleteSelection2.side_effect = delete
    assembly.CreateMate.side_effect = create
    assembly.CreateMateData.side_effect = lambda _: SimpleNamespace()
    active = Mock(return_value=(model, assembly, request["assembly_path"], inventory))
    snapshots = Mock(side_effect=lambda *_: dict(tree))
    transforms = Mock(return_value=poses)
    issues = Mock(return_value=[])
    monkeypatch.setattr(io, "_active_assembly_inventory", active)
    monkeypatch.setattr(io, "_assembly_mate_features", snapshots)
    monkeypatch.setattr(io, "_component_transforms", transforms)
    monkeypatch.setattr(io, "_as_com", lambda _, obj, kind: obj)
    monkeypatch.setattr(batch, "selection_count", lambda *_: len(selected))
    monkeypatch.setattr(batch, "collect_rebuild_issues", issues)
    monkeypatch.setattr(batch, "describe_mate", lambda _, f, name, **kwargs: f.info)
    monkeypatch.setattr(batch.sw_type_info, "flagged", lambda obj, kind: obj)
    monkeypatch.setattr(batch, "dispatch_array", list)
    return SimpleNamespace(**locals(), run=lambda: mechanism.execute(adapter, request))


def test_eight_locks_one_rebuild(rig):
    result = rig.run()
    assert [m["native"]["name"] for m in result["mates"]] == [f"Lock{i}" for i in range(1, 9)]
    assert rig.assembly.CreateMate.call_count == 8
    assert rig.snapshots.call_count == rig.transforms.call_count == 2
    rig.active.assert_called_once()
    rig.model.EditRebuild3.assert_called_once()
    rig.model.ForceRebuild3.assert_not_called()
    rig.issues.assert_called_once()


@pytest.fixture
def guides(rig, monkeypatch):
    from solidworks_mcp.adapters.solidworks import guide_batch

    rig.request.update(action="add_guide_mates", mates=[
        AddMateInput(component_a="base", component_b="slide-0", entity_a=plane, entity_b=plane,
                     mate_type=kind, distance=gap, alignment="closest").model_dump()
        for plane, kind, gap in [("Top Plane", "coincident", 0), ("Front Plane", "distance", 42)]
    ])
    rig.poses["slide-0"] = (*rig.poses["base"][:11], .042, 1, 0, 0, 0)
    defaults = Mock(return_value=io.default_entities.DefaultEntities(("Front", "Top", "Right"), "Origin"))
    monkeypatch.setattr(io.default_entities, "read_defaults", defaults)
    monkeypatch.setattr(io, "_byref_int", lambda: SimpleNamespace(value=1))
    monkeypatch.setattr(guide_batch, "selection_count", lambda *_: len(rig.selected))

    def lookup(component, plane):
        def select(append, mark):
            rig.selected.append((component, plane))
            return True
        return SimpleNamespace(Select2=select)

    for name, _, part in rig.inventory:
        part.FeatureByName = lambda plane, n=name: lookup(n, plane)

    def add(kind, alignment, flip, distance, *args):
        assert alignment == 2 and not flip
        parts = [rig.inventory[0][2], rig.inventory[1][2]]
        feature = rig.create(SimpleNamespace(EntitiesToMate=parts))
        feature.info.update(type="distance" if kind == io._MATE_TYPES["distance"] else "coincident",
                            value=distance * 1000,
                            guideRefs={n: ("plane", plane) for n, plane in rig.selected})
        return feature

    rig.assembly.AddMate5.side_effect = add
    rig.defaults = defaults
    return rig


def test_guides_share_rebuild_and_plane_lookup(guides):
    result = guides.run()
    assert [m["mate_type"] for m in result["mates"]] == ["coincident", "distance"]
    assert result["mates"][1]["native"]["value"] == 42
    assert guides.defaults.call_count == guides.assembly.AddMate5.call_count == 2
    assert guides.snapshots.call_count == guides.transforms.call_count == 2
    guides.model.EditRebuild3.assert_called_once()
    guides.issues.assert_called_once()


@pytest.mark.parametrize("reason", ["duplicate", "moving", "drive"])
def test_bad_guide_rejected_before_creating_any_mate(guides, reason):
    second = guides.request["mates"][1]
    if reason == "moving":
        second.update(distance=12)
    elif reason == "duplicate":
        second.update(guides.request["mates"][0])
    else:
        second.update(mate_type="limit_distance")
    with pytest.raises(ValueError):
        guides.run()
    guides.assembly.AddMate5.assert_not_called()


@pytest.mark.parametrize("mismatch", [{"value": 43}, {"guideRefs": {}}, {"suppressed": True}])
def test_guide_readback_mismatch_restores_whole_batch(guides, mismatch):
    guides.model.EditRebuild3.side_effect = lambda: guides.tree["Lock2"].info.update(mismatch) or True
    failure = guides.run()["failure"]
    assert failure["code"] == "GUIDE_BATCH_FAILED" and failure["rollback"] == "restored"
    assert guides.tree == {"original": guides.original}
    guides.original.Select2.assert_not_called()


@pytest.mark.parametrize("reason", ["rejected", "moved", "rebuild", "suppressed", "error"])
def test_no_committed_prefix_on_failure(rig, reason):
    if reason == "rejected":
        rig.assembly.CreateMate.side_effect = lambda data: None if len(rig.tree) == 4 else rig.create(data)
    elif reason == "moved":
        moved = {**rig.poses, "base": (*rig.poses["base"][:9], 1, *rig.poses["base"][10:])}
        rig.transforms.side_effect = [rig.poses, moved, rig.poses]
    elif reason == "rebuild":
        rig.model.EditRebuild3.return_value = False
    elif reason == "suppressed":
        rig.model.EditRebuild3.side_effect = lambda: rig.tree["Lock1"].info.update(suppressed=True) or True
    else:
        rig.issues.side_effect = [[SimpleNamespace(feature="Lock2", is_warning=False)], []]
    failure = rig.run()["failure"]
    assert failure["rollback"] == "restored"
    assert failure["cause_index"] == (3 if reason == "rejected" else None)
    assert rig.tree == {"original": rig.original}
    rig.original.Select2.assert_not_called()
    rig.model.Extension.DeleteSelection2.assert_called_once_with(0)


def test_unrelated_edit_prevents_deletion(rig):
    def changed():
        rig.tree["Lock1"].info["components"] = ["other", "base"]
        return True

    rig.model.EditRebuild3.side_effect = changed
    assert rig.run()["failure"]["rollback"] == "unverified"
    rig.model.Extension.DeleteSelection2.assert_not_called()


@pytest.mark.parametrize("reason", ["duplicate", "fixed", "document", "existing", "incomplete"])
def test_preflight_never_writes(rig, reason):
    if reason == "duplicate":
        rig.request["mates"][-1].update(component_a="slide-0", component_b="base")
    elif reason == "fixed":
        for _, _, part in rig.inventory[:2]:
            part.IsFixed = True
    elif reason == "existing":
        rig.original.GetTypeName2.return_value = "MateLock"
        rig.original.info = {"suppressed": False, "components": ["slide-1", "base"]}
    elif reason == "incomplete":
        del rig.poses["base"]
    else:
        rig.request["assembly_path"] = "C:/wrong.SLDASM"
    with pytest.raises(ValueError):
        rig.run()
    rig.assembly.CreateMate.assert_not_called()
