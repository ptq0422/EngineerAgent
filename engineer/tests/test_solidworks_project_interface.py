"""Project contract and measurement tests. No desktop application or live user state."""

import pytest
from starlette.exceptions import HTTPException
from engineering_tasks import TaskStore, digest
from solidworks_project import (
    advances_delivery,
    acceptance_summary,
    blocked_project,
    fault_record,
    project_source,
    recovery_plan,
    require_delivery,
    resume_intent,
    matches_output,
)
from solidworks_motion import _check
from solidworks_motion_plan import MotionStudy


def test_project_version_and_cache(tmp_path):
    store = TaskStore(tmp_path / "tasks")
    params = {"version": 0, "rows": []}
    model = tmp_path / "driver.SLDPRT"
    model.write_bytes(b"version 1")
    manifest = {
        "parts": [{"id": "d", "filename": model.name}],
        "assembly": {
            "filename": "machine.SLDASM",
            "interfaces": [{"requirement": "P021"}],
            "motions": [{"samples": 5}],
        },
    }
    plan = {
        "outputFolder": str(tmp_path),
        "parallelBuild": manifest,
        "modelRequirements": {"parameters": [{"id": "P021"}]},
    }
    task = store.create_batch("alice", "one", [("first", "solidworks_mcp", plan, None)], params)[0]
    task.update(
        status="failed",
        parallelProgress={
            "d": {"savedPath": str(model), "digest": digest(model), "inspectionDigest": "saved"}
        },
    )
    assert project_source([{"kind": "solidworks_mcp", "plan": {"operations": []}}, task]) == task
    assert blocked_project(task)["stage"] == "assembly"
    child = recovery_plan(task, params, "resume", digest)
    assert child["parallelBuild"] == manifest and child["modelRequirements"] == plan["modelRequirements"]
    project = child["mechanicalProject"]
    assert project["id"] == task["id"] and project["inputs"]["d"]["inspectionDigest"] == "saved"
    created = store.create_batch("alice", "one", [("second", "solidworks_mcp", child, None)], params)[0]
    assert store.get("alice", task["id"])["projectSuccessor"] == created["id"]
    with pytest.raises(HTTPException):
        store.create_batch("alice", "other", [("third", "solidworks_mcp", child, None)], params)
    assert project["generation"] == 2 and project["revision"] == task["plan"]["mechanicalProject"]["revision"]
    with pytest.raises(HTTPException):
        recovery_plan(task, params, "inspect", digest)
    asm = tmp_path / "machine.SLDASM"
    asm.write_bytes(b"assembly")
    task["parallelProgress"]["_assembly"] = {
        "savedPath": str(asm),
        "digest": digest(asm),
        "verifiedReferences": True,
        "componentDigests": {"d": digest(model)},
        "preflight": {"status": "failed"},
    }
    assert "_assembly" in recovery_plan(task, params, "inspect", digest)["mechanicalProject"]["inputs"]
    task["parallelProgress"]["_assembly"]["assemblyPlacement"] = {"staticOnly": True}
    assert "_assembly" not in recovery_plan(task, params, "resume", digest)["mechanicalProject"]["inputs"]
    assert "_assembly" in recovery_plan(task, params, "inspect", digest)["mechanicalProject"]["inputs"]
    model.write_bytes(b"version 2")
    changed = recovery_plan(task, params, "resume", digest)["mechanicalProject"]["inputs"]
    assert changed["d"]["changed"] and "inspectionDigest" not in changed["d"] and "_assembly" not in changed
    with pytest.raises(HTTPException):
        recovery_plan(task, {**params, "version": 1}, "resume", digest)


def test_stage_and_repeat():
    for command in ("修复未完成的总装", "继续", "复用已保存零件继续总装", "继续装配并验收"):
        assert resume_intent(command) == "resume"
    assert resume_intent("重新验收") == "inspect"
    assert all(resume_intent(c) is None for c in ("继续分析原因", "不要继续", "改为 30 mm", "为什么总装失败"))
    assert not advances_delivery({"status": "completed", "plan": {"stageKind": "diagnostic"}})
    with pytest.raises(HTTPException):
        require_delivery({"outputNames": ["target.SLDASM"]}, {"files": []})
    assert matches_output("test_12abcdef.sldasm", "test.sldasm")
    msg = 'MATE_FAILURE {"field":"reverse","rollback":"partial","code":"MATE_PARAMETER_MISMATCH"} after'
    a = fault_record({"id": "a", "tool": "add_mate"}, msg, [])
    b = fault_record({"id": "b", "tool": "add_mate"}, msg, [])
    assert a["signature"] == b["signature"] and a["rollback"] == "partial"
    assert (
        acceptance_summary({"parallelBuild": {"assembly": {"motions": [{"samples": 5}]}}}, {})["status"]
        == "incomplete"
    )


@pytest.mark.parametrize(
    "op,expected,observed,passed",
    [
        ("lead", "3 mm/rev", 3, True),
        ("travel", "3", -3, False),
        ("follower_travel", "3 mm", 3, True),
        ("driver_angle", "360 deg", 3, True),
        ("ratio", "2:1", 720, True),
    ],
)
def test_transmission(op, expected, observed, passed):
    spec = MotionStudy(
        name="drive",
        driver="d",
        reference="r",
        kind="rotary",
        axis="Z",
        start=0,
        end=360,
        initial=0,
        pivot_mm=(0, 0, 0),
        coupling="gear" if op == "ratio" else "screw",
        follower="f",
        follower_direction=1,
        samples=7,
        checks=[{"requirement": "P1", "operation": op}],
    )
    row = {
        "id": "P1",
        "rule": {"expected": expected},
        "specification": expected,
        "parameter": "转角" if op == "driver_angle" else "导程",
        "comparison": {},
    }
    frames = [
        {
            "target": v,
            "actual": v,
            "index": i,
            "reached": True,
            "transmission": {
                "actual": observed * v / 360,
                "unit": "deg" if op == "ratio" else "mm",
                "passed": True,
            },
        }
        for i, v in enumerate(spec.positions())
    ]
    result = _check(
        row,
        spec.checks[0],
        {"driver": "d-1", "follower": "f-1", "unit": "deg", "id": "s"},
        frames,
        {"document": "a", "model": "b", "snapshot": "v"},
        spec,
    )
    assert result["passed"] is passed, result
    if op != "driver_angle":
        assert len(result["evidence"]) == 4


def test_limit_pair():
    spec = MotionStudy(
        name="slide",
        driver="d",
        reference="r",
        kind="linear",
        axis="X",
        start=10,
        end=30,
        initial=20,
        samples=5,
        limit=True,
        checks=[{"requirement": "P1", "operation": "limits"}],
    )
    row = {
        "id": "P1",
        "rule": {"expected": "10 30"},
        "specification": "10 30",
        "parameter": "运动范围",
        "comparison": {"unit": "mm"},
    }
    run = {"id": "m", "unit": "mm", "limit": {"minimum": 10, "maximum": 30, "name": "lim"}}
    result = _check(row, spec.checks[0], run, [], {"document": "a", "model": "b", "snapshot": "v"}, spec)
    assert result["passed"] is True


def test_revision_links_only_unambiguous_sources():
    from solidworks_project import rule_migration

    first = {
        "id": "P1",
        "sourceId": "s1",
        "quote": "diameter 10",
        "parameter": "D",
        "target": "a",
        "specification": "10",
    }
    changed = {**first, "specification": "20"}
    same = {**first, "id": "P7"}
    assert rule_migration([first], [changed, same]) == {
        "matched": {"P1": "P7"},
        "review": ["P1"],
        "retired": [],
    }
    assert rule_migration([first], [same, first])["matched"] == {}


def test_saved_receipt_versions(tmp_path):
    from solidworks_project import verify_receipts

    a, p = tmp_path / "a.SLDASM", tmp_path / "p.SLDPRT"
    a.write_bytes(b"assembly")
    p.write_bytes(b"part")
    plan = {
        "mechanicalProject": {"mode": "build"},
        "parallelBuild": {"parts": [{"id": "pin"}]},
        "outputFolder": str(tmp_path),
    }
    result = {
        "files": [str(a), str(p)],
        "parts": [{"id": "pin", "path": str(p)}],
        "componentVersions": {"pin": digest(p)},
        "assemblyReference": {"path": str(a), "digest": digest(a), "parts": [str(p)]},
    }
    verify_receipts(plan, result, digest)
    result["files"] = [str(a.with_suffix(".sldasm")), str(p.with_suffix(".sldprt"))]
    result["assemblyReference"]["parts"] = [str(p.with_suffix(".sldprt"))]
    verify_receipts(plan, result, digest)
    with pytest.raises(HTTPException, match="引用清单"):
        verify_receipts(plan, {**result, "files": [str(tmp_path / "other" / a.name)]}, digest)
    p.write_bytes(b"edited")
    with pytest.raises(HTTPException):
        verify_receipts(plan, result, digest)


def test_component_pointer_and_repair_identity():
    from solidworks_parallel import normalize_references

    assert normalize_references([{"$result": "insert", "path": "/components/0/component"}]) == [
        {"$result": "insert#/components/0/component"}
    ]
    step = {"id": "bad", "tool": "add_mate", "arguments": {"input_data": {"reverse": False}}}
    changed = {"id": "prior", "tool": "add_mate", "arguments": {"input_data": {"reverse": True}}}
    assert (
        fault_record(step, "", [], operations=[step])["signature"]
        != fault_record(step, "", [], operations=[changed, step])["signature"]
    )


def test_checkpoint_before_motion_survives_failure(tmp_path, monkeypatch):
    import asyncio
    import engineering_runtime as runtime
    from solidworks_project import motion_summary

    store = TaskStore(tmp_path / "tasks")
    monkeypatch.setattr(runtime, "STORE", store)
    monkeypatch.setattr(runtime, "register_saved_output", lambda path: dict(savedPath=str(path)))
    asm, part, artifact = tmp_path / "machine.SLDASM", tmp_path / "pin.SLDPRT", tmp_path / "build.json"
    asm.write_bytes(b"assembly")
    part.write_bytes(b"part")
    artifact.write_bytes(b"{}")
    plan = {
        "mechanicalProject": {"mode": "build"},
        "outputFolder": str(tmp_path),
        "parallelBuild": {
            "parts": [{"id": "pin"}],
            "assembly": {"filename": asm.name, "motions": [{"samples": 5}]},
        },
    }
    task = {"id": "sample", "plan": plan}
    result = {
        "files": [str(part), str(asm)],
        "parts": [{"id": "pin", "path": str(part)}],
        "componentVersions": {"pin": digest(part)},
        "assemblyReference": {"path": str(asm), "digest": digest(asm), "parts": [str(part)]},
    }
    asyncio.run(runtime.checkpoint_assembly(task, result, artifact))
    result["motionStudies"] = [{"frames": [], "status": "failed", "total": 5}]
    assert motion_summary(plan, result)["status"] == "failed"
    require_delivery(plan, result)
    recovered = asyncio.run(runtime.recovered_delivery(task))
    assert recovered["primaryFile"] == str(asm)
    assert recovered["modelDelivery"]["status"] == "delivered"
    assert recovered["motionAcceptance"]["status"] == "incomplete"
    assert "motionStudies" not in recovered
    with pytest.raises(HTTPException):
        require_delivery(plan, {"files": [str(asm)]})
    part.write_bytes(b"edited")
    with pytest.raises(HTTPException):
        asyncio.run(runtime.recovered_delivery(task))


@pytest.mark.parametrize("blocker", ["staticOnly", "unavailableMotionTools"])
def test_motion_refusal_is_local_to_saved_model(blocker):
    import asyncio
    from solidworks_motion import inspect_motion

    spec = dict(
        name="slide", kind="linear", axis="Z", start=0, initial=0, end=10, driver="rod", reference="base"
    )
    manifest = {"assembly": {"motions": [spec], blocker: True if blocker == "staticOnly" else ["list_mates"]}}
    runs = []
    updates, summaries = asyncio.run(
        inspect_motion(manifest, {}, {}, {}, [], None, None, None, runs, lambda stage: None)
    )
    assert not updates and summaries[0]["status"] == "missing" and not runs[0]["frames"]
    assert ("固定布局" if blocker == "staticOnly" else "list_mates") in runs[0]["error"]


def test_mirrored_distance_requires_exact_initial_origin_and_single_axis():
    from solidworks_mechanism import mirrored_limit

    mate = dict(
        native={"type": "limit_distance", "value": 40, "suppressed": False},
        components=["base", "moving"],
        component_paths=["A", "B"],
        placement_mm={"moving": {"before": [3, 60, 2], "after": [3, -20, 2]}},
    )
    targets = {"b": {"origin": [3, 60, 2], "axis": 1}}
    assert mirrored_limit(mate, targets)["code"] == "LIMIT_SIDE_MIRRORED"
    assert mirrored_limit(mate, {}) is None
    mate["placement_mm"]["moving"]["after"] = [3, -20, 4]
    assert mirrored_limit(mate, targets) is None


def test_layout_fallback_keeps_all_references_and_one_save():
    from solidworks_parallel import static_assembly_draft, unavailable_motion_tools

    rows = [
        ("asm", "create_assembly", {"name": "machine"}),
        (
            "insert",
            "insert_components",
            {"components": [{"file_path": "pin.sldprt", "x": 4}, {"file_path": "pin.sldprt", "x": 8}]},
        ),
        ("joint", "add_mate", {"mate_type": "gear"}),
        ("save", "save_file", {"file_path": {"$output": "machine.sldasm"}}),
        ("inventory", "list_components", {}),
    ]
    catalog = {
        name: dict(name=name, schema={"type": "object"})
        for name in [r[1] for r in rows] + ["set_component_states"]
    }
    draft = {
        "assemblyInventory": "inventory",
        "operations": [
            dict(id=k, tool=name, arguments={"input_data": args} if args else {}) for k, name, args in rows
        ],
    }
    fixed = static_assembly_draft(draft, catalog)
    assert fixed["staticOnly"] and [row["tool"] for row in fixed["operations"]] == [
        "create_assembly",
        "insert_components",
        "set_component_states",
        "save_file",
        "list_components",
    ]
    states = fixed["operations"][2]["arguments"]["input_data"]["components"]
    assert states == [
        {"component": {"$result": f"insert#/components/{i}/component"}, "fixed": True} for i in (0, 1)
    ]
    assert draft["operations"][2]["tool"] == "add_mate"
    assert "set_component_pose" in unavailable_motion_tools(catalog, [{"coupling": "gear"}])


def test_static_rows_survive_an_unexpected_motion_error(monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    import solidworks_requirement_acceptance as acceptance

    events = []

    async def checkpoint(rows):
        events.append(("static", rows))

    async def fail(*args):
        events.append(("motion", None))
        raise RuntimeError("test interruption")

    monkeypatch.setattr(acceptance, "inspect_motion", fail)
    monkeypatch.setattr(acceptance, "run_react", AsyncMock(side_effect=TimeoutError))
    manifest = {"assembly": {"motions": [{"checks": [{"requirement": "M1"}]}]}}
    parameters = [
        dict(id="S1", parameter="单位", criteria=True),
        dict(id="M1", parameter="行程", specification="10 mm", rule={"op": "travel"}),
    ]
    result = asyncio.run(
        acceptance.accept_required_parameters(
            parameters,
            [],
            None,
            None,
            inventory_folder=tmp_path,
            manifest=manifest,
            on_static_complete=checkpoint,
        )
    )
    assert [key for key, _ in events] == ["static", "motion"]
    assert all(row.get("id") != "S1" for row in [*events[0][1], *result])
    assert result[0]["status"] == "missing" and "test interruption" in result[0]["detail"]
