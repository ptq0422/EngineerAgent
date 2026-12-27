"""Ordered native preview sampling on a read-only assembly."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from solidworks_mcp.adapters.solidworks import io, mechanism
from solidworks_mcp.tools.modeling import SolvePosesInput


def pose(x):
    return (1., 0., 0., 0., 1., 0., 0., 0., 1., x, 0., 0., 1., 0., 0., 0.)


@pytest.fixture
def scene(monkeypatch):
    path = "C:/preview.sldasm"
    app = NS(ActiveDoc=NS(GetPathName=path), GetMathUtility=lambda: NS(CreateTransform=tuple))
    adapter = NS(swApp=app, _get_attr_or_call=getattr)
    model = Mock()
    model.IsOpenedReadOnly.return_value = True
    driver = Mock(ReferencedConfiguration="Default")
    driver.IsFixed.return_value = driver.IsSuppressed.return_value = False
    inventory = [("slide", "slide.sldprt", driver), ("jaw", "jaw.sldprt", NS(ReferencedConfiguration="Default"))]
    active = Mock(return_value=(model, NS(), path, inventory))
    snapshots = Mock(side_effect=[{"slide": pose(x), "jaw": pose(x / 2)} for x in (0, .01, .02, .03)])
    monkeypatch.setattr(io, "_active_assembly_inventory", active)
    monkeypatch.setattr(io, "_component_transforms", snapshots)
    monkeypatch.setattr(mechanism.sw_type_info, "flag_members", lambda *_: None)
    monkeypatch.setattr(mechanism.sw_type_info, "flagged", lambda obj, _: obj)
    monkeypatch.setattr(mechanism, "double_array", tuple)
    monkeypatch.setattr(mechanism, "collect_rebuild_issues", lambda *_: [])
    data = SolvePosesInput(assembly_path=path, component="slide",
                           targets=[{"transform": pose(x)} for x in (.01, .02, .03)]).model_dump()
    return NS(data=data, run=lambda: mechanism.execute(adapter, {"action": "set_component_poses", **data}),
              driver=driver, model=model, active=active, snapshots=snapshots)


def test_batch_reuses_previous_solve_and_returns_measured_followers(scene):
    result = scene.run()
    scene.active.assert_called_once()
    assert scene.snapshots.call_count == 4
    assert scene.model.EditRebuild3.call_count == 3
    assert [f["transforms"]["jaw"][9] for f in result["frames"]] == [.005, .01, .015]
    assert result["configurations"] == {"slide": "Default", "jaw": "Default"}


def test_failed_sample_stops_and_retains_prefix(scene):
    scene.driver.SetTransformAndSolve3.side_effect = [True, False, True]
    result = scene.run()
    assert result["failed_index"] == 1 and len(result["frames"]) == 1
    assert scene.driver.SetTransformAndSolve3.call_count == 2


@pytest.mark.parametrize("bad", ["fixed", "writable", "wrong_document", "nonrigid"])
def test_invalid_batch_never_moves_driver(scene, bad):
    if bad == "fixed":
        scene.driver.IsFixed.return_value = True
    elif bad == "writable":
        scene.model.IsOpenedReadOnly.return_value = False
    elif bad == "wrong_document":
        scene.data["assembly_path"] = "C:/other.sldasm"
    else:
        scene.data["targets"][-1]["transform"][0] = 2
    with pytest.raises(ValueError):
        scene.run()
    scene.driver.SetTransformAndSolve3.assert_not_called()
