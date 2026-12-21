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
        "preflight": {"status": "passed"},
    }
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
