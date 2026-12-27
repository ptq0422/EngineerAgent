"""Manual retries use real task storage and scheduling with isolated model and CAD calls."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

import agent_backend as app
import engineering_runtime as runtime
import solidworks_parallel as parallel
from agent_react import ModelTemporarilyUnavailable
from engineering_tasks import TaskStore, digest
from solidworks_project import retry_targets
from solidworks_tools import solidworks_output_paths


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = TaskStore(tmp_path / "db")
    monkeypatch.setattr(app, "STORE", db)
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.setattr(runtime, "STORE", db)
    monkeypatch.setattr(runtime, "CONTINUATION_JOBS", {})
    monkeypatch.setattr(runtime, "JOBS", {})
    monkeypatch.setattr(runtime, "spawn", Mock())
    return db


def request(task, unit="_model"):
    return runtime.TaskRequest(user_id=task["owner"], thread_id=task["thread"], action="retry",
                               task_id=task["id"], version=task.get("attempt", 0),
                               retry_unit=unit, retry_generation=task.get("retryGeneration", 0))


async def retry(db, task, unit="_model"):
    pending = await runtime.request(request(task, unit))
    assert pending["continuation"]["status"] == "planning"
    assert pending["continuation"]["retryUnit"] == unit
    assert retry_targets(pending) == []
    await runtime.CONTINUATION_JOBS[task["id"]]
    source = db.get(task["owner"], task["id"])
    link = source["continuation"]
    return db.get(task["owner"], link["taskId"]) if link.get("taskId") else source


def test_outage_can_retry_repeatedly_and_queues_fresh_single_plan(store, tmp_path, monkeypatch):
    plan = {"outputTitle": "单件", "outputFolder": str(tmp_path), "outputNames": ["old.sldprt"],
            "operations": [{"id": "old", "tool": "create_part"}], "continuationDepth": 3}
    task = store.create("user", "chat", "first", "solidworks_mcp", plan, "queued")
    store.claim(task)
    task = store.state(task, "failed", retryable=False, error="bad plan",
                       nodeStates={"old": {"status": "failed"}}, continuation={"status": "failed"})
    new = {**plan, "operations": [{"id": "fixed", "tool": "create_part"}]}
    planner = AsyncMock(side_effect=[ModelTemporarilyUnavailable("gpt-6.2-sol"), (new, None)])
    monkeypatch.setattr(app, "replan_solidworks_task", planner)
    failed = asyncio.run(retry(store, task))
    assert "gpt-6.2-sol" in failed["continuation"]["reason"]
    assert retry_targets(failed) == ["_model"]
    with pytest.raises(HTTPException):
        asyncio.run(runtime.request(request(task)))
    child = asyncio.run(retry(store, failed))
    assert planner.await_count == 2
    assert child["id"] != task["id"] and child["status"] == "queued"
    assert child["plan"]["operations"] == new["operations"] and "nodeStates" not in child
    assert store.get("user", task["id"])["plan"] == plan
    runtime.spawn.assert_called_once_with(child)


def test_legacy_radial_part_submits_dimensions_to_fresh_planner(store, tmp_path, monkeypatch):
    radial = {"outer_diameter": 80, "thickness": 6, "bore_diameter": 12, "output_title": "法兰"}
    task = store.create(str(uuid4()), "chat", "radial", "solidworks",
                        {"outputTitle": "法兰", "outputFolder": str(tmp_path), "radialPart": radial}, "queued")
    task = store.state(task, "interrupted", stopRequestedAt="stopped")
    planner = AsyncMock(return_value=({"outputTitle": "法兰", "operations": [{"id": "new"}]}, None))
    monkeypatch.setattr(app, "chat", planner)
    child = asyncio.run(retry(store, task))
    assert planner.await_args.kwargs["continuation"]["progress"]["radialPart"] == radial
    assert child["kind"] == "solidworks_mcp" and child["status"] == "queued"


def failed_parts(store, root, assembly):
    parts = [{"id": name, "filename": name + ".sldprt", "quantity": 1, "requirements": name}
             for name in ("base", "rod", "pin")]
    build = {"output_title": "Fixture", "shared_requirements": "mm", "parts": parts,
             "assembly": {"filename": "fixture.sldasm", "requirements": "assemble"} if assembly else None}
    task = store.create("user", "chat", "fixture", "solidworks_mcp",
                        {"outputTitle": "Fixture", "outputFolder": str(root), "parallelBuild": build}, "queued")
    base = root / "base.sldprt"
    base.write_bytes(b"existing")
    progress = {"base": {"status": "completed", "savedPath": str(base), "digest": digest(base)},
                "pin": {"status": "failed", "error": "gpt-6.2-sol unavailable"},
                "rod": {"status": "failed", "operation": "cut", "operations": [{"id": "cut"}],
                        "nodeStates": {"cut": {"status": "failed", "detail": "invalid contour"}},
                        "error": "cut failed", "preview": {"id": "stale"}, "total": 8, "done": 4}}
    return store.state(task, "failed", parallelProgress=progress, retryable=False)


@pytest.mark.parametrize("assembly", [False, True])
def test_only_selected_part_replanned_and_assembly_waits_for_last_part(store, tmp_path, monkeypatch, assembly):
    task = failed_parts(store, tmp_path, assembly)
    planned = []
    executed = []

    async def plan(job, manifest, catalog, *, components, recovery):
        key = job.get("id", "_assembly")
        planned.append(key)
        if key == "rod":
            assert recovery["failed_node"]["id"] == "cut" and recovery["detail"] == "invalid contour"
        if key == "pin":
            assert "gpt-6.2-sol" in recovery["error"]
        return {"operations": [{"id": "fresh", "tool": "save_file", "arguments": {}}],
                "outputNames": [job["filename"]], **({"assemblyInventory": "saved"} if components else {})}

    async def execute(plan, path, *args, **kwargs):
        executed.append(path.stem)
        output = next(iter(solidworks_output_paths(plan).values()))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"new model")
        return {"files": [str(output)], "modelChecks": [{"result": {"verdict": "pass"}}]}

    monkeypatch.setattr(parallel, "plan_unit", plan)
    monkeypatch.setattr(parallel, "execute_sequence", execute)
    monkeypatch.setattr(parallel, "catalog_for", AsyncMock(return_value=dict.fromkeys(
        ["list_components", "verify_model", "open_model", "close_model", "check_interference"], {})))
    monkeypatch.setattr(parallel, "verify_assembly_references", lambda *args: {"verdict": "pass"})
    monkeypatch.setattr(parallel, "WORKERS", parallel.SolidWorksWorkers(2))

    async def run():
        assert retry_targets(task) == ["rod", "pin"]
        child = await retry(store, task, "rod")
        assert child["parallelProgress"]["rod"] == {"status": "queued"}
        assert child["parallelProgress"]["pin"]["error"] == "gpt-6.2-sol unavailable"
        assert child["parallelProgress"]["base"]["reused"]
        await runtime.execute_task(child)
        first = store.get("user", child["id"])
        assert planned == executed == ["rod"]
        assert first["status"] == "failed" and retry_targets(first) == ["pin"]
        rod = Path(first["parallelProgress"]["rod"]["savedPath"])
        assert rod.read_bytes() == b"new model"
        second = await retry(store, first, "pin")
        await runtime.execute_task(second)
        completed = store.get("user", second["id"])
        assert planned == executed == ["rod", "pin"] + (["_assembly"] if assembly else [])
        assert completed["status"] == "completed", completed.get("error")
        assert completed["parallelProgress"]["rod"]["savedPath"] == str(rod)
        assert (tmp_path / "base.sldprt").read_bytes() == b"existing"
        assert retry_targets(completed) == []
    asyncio.run(run())


def test_retry_guards_and_changed_part_never_schedule_writes(store, tmp_path):
    task = failed_parts(store, tmp_path, True)
    for scope in ("base", "unknown", "_assembly", "_model"):
        with pytest.raises(HTTPException):
            asyncio.run(runtime.request(request(task, scope)))
    (tmp_path / "base.sldprt").write_bytes(b"changed")
    refused = asyncio.run(retry(store, task, "rod"))
    assert "base.sldprt" in refused["continuation"]["reason"]
    store.save_parameters("user", "chat", 0, [])
    with pytest.raises(HTTPException):
        asyncio.run(runtime.request(request(refused, "rod")))
    runtime.spawn.assert_not_called()


def test_live_retries_finish_before_sibling_and_feed_assembly(store, tmp_path, monkeypatch):
    source = failed_parts(store, tmp_path, True)
    task = store.state(source, "queued", parallelProgress={})
    release = asyncio.Event()
    planned = []
    executed = []

    async def plan(job, manifest, catalog, *, components, recovery):
        key = job.get("id", "_assembly")
        planned.append(key)
        if key == "base":
            await release.wait()
        elif key in ("rod", "pin"):
            if not recovery:
                raise HTTPException(422, key + " failed")
            assert recovery["manual_retry"] and recovery["error"] == key + " failed"
        else:
            assert [part["part_id"] for part in components] == ["base", "rod", "pin"]
        return {"operations": [{"id": "fresh", "tool": "save_file", "arguments": {}}],
                "outputNames": [job["filename"]], **({"assemblyInventory": "saved"} if components else {})}

    async def execute(plan, path, *args, **kwargs):
        executed.append(path.stem)
        output = next(iter(solidworks_output_paths(plan).values()))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"new model")
        return {"files": [str(output)], "modelChecks": [{"result": {"verdict": "pass"}}]}

    monkeypatch.setattr(parallel, "plan_unit", plan)
    monkeypatch.setattr(parallel, "execute_sequence", execute)
    monkeypatch.setattr(parallel, "catalog_for", AsyncMock(return_value=dict.fromkeys(
        ["list_components", "verify_model", "open_model", "close_model", "check_interference"], {})))
    monkeypatch.setattr(parallel, "verify_assembly_references", lambda *args: {"verdict": "pass"})
    monkeypatch.setattr(parallel, "WORKERS", parallel.SolidWorksWorkers(2))

    async def wait_parts(status):
        while True:
            row = store.get("user", task["id"])
            if all(row["parallelProgress"].get(key, {}).get("status") == status for key in ("rod", "pin")):
                return row
            await asyncio.sleep(0.01)

    async def run():
        worker = asyncio.create_task(runtime.execute_task(task))
        try:
            active = await asyncio.wait_for(wait_parts("failed"), 5)
            leftover = tmp_path / "02_零件" / ("Fixture-" + task["id"][:8]) / "rod.sldprt"
            leftover.parent.mkdir(parents=True, exist_ok=True)
            leftover.write_bytes(b"partial")
            pending = await runtime.request(request(active, "rod"))
            assert pending["parallelProgress"]["rod"]["status"] == "planning"
            assert pending["solidworksRetryTargets"] == ["pin"]
            assert not pending.get("continuation")
            with pytest.raises(HTTPException):
                await runtime.request(request(active, "rod"))
            await runtime.request(request(active, "pin"))
            await asyncio.wait_for(wait_parts("completed"), 5)
            assert sorted(executed) == ["pin", "rod"]
            assert leftover.read_bytes() == b"partial"
        finally:
            release.set()
            await worker
        assert executed[-2:] == ["base", "_assembly"]
        assert planned.count("base") == 1
        assert task["id"] not in parallel.ACTIVE_PART_RETRIES
        assert store.get("user", task["id"])["status"] == "completed"

    asyncio.run(run())


def test_assembly_retry_replans_even_if_failed_draft_has_a_saved_receipt(store, tmp_path):
    task = failed_parts(store, tmp_path, True)
    progress = task["parallelProgress"]
    for key in ("rod", "pin", "_assembly"):
        file = tmp_path / ("fixture.sldasm" if key == "_assembly" else f"{key}.sldprt")
        file.write_bytes(key.encode())
        progress[key] = {"status": "completed", "savedPath": str(file), "digest": digest(file)}
    progress["_assembly"].update(status="failed", verifiedReferences=True, error="mate failed")
    source = store.state(task, "failed", parallelProgress=progress)
    assert retry_targets(source) == ["_assembly"]
    child = asyncio.run(retry(store, source, "_assembly"))
    assert set(child["plan"]["mechanicalProject"]["inputs"]) == {"rod", "pin", "base"}
    assert child["parallelProgress"]["_assembly"] == {"status": "queued"}
    assert child["manualRetry"]["evidence"]["error"] == "mate failed"
    assert not retry_targets(store.get("user", task["id"]))


def test_manual_retry_uses_failed_plan_arguments_but_no_checkpoint(tmp_path):
    folder = tmp_path / "source.units"
    folder.mkdir()
    cut = {"id": "cut", "tool": "cut", "arguments": {"depth": 123}}
    (folder / "rod.retry.plan.json").write_text(json.dumps({"operations": [cut]}))
    evidence = parallel.manual_retry_evidence(tmp_path / "result.json", {
        "sourceId": "source", "unit": "rod",
        "evidence": {"failed_node": {"id": "cut"}, "error": "invalid depth", "attempt": 2},
    })
    assert evidence["failed_node"] == cut
    assert evidence["manual_retry"] and "model" not in evidence


def test_failed_manual_planning_keeps_same_delivery_stage_and_can_be_stopped(store, tmp_path, monkeypatch):
    task = store.create("user", "chat", "assembly", "solidworks_mcp", {
        "outputFolder": str(tmp_path), "outputTitle": "assembly", "operations": [{"id": "create"}],
        "deliveryProgress": {"current": 1, "titles": ["assembly"]}}, "queued")
    source = store.state(task, "completed", error="failed verification")
    planner = AsyncMock(side_effect=[(None, "temporary outage"), ({"operations": [{"id": "fresh"}]}, None)])
    monkeypatch.setattr(app, "replan_solidworks_task", planner)
    first = asyncio.run(retry(store, source))
    second = asyncio.run(retry(store, first))
    assert second["plan"]["deliveryProgress"]["current"] == 1
    source = store.state(second, "failed", error="stopped")
    pending = store.begin_solidworks_retry(source, 1, 0, "_model", 0)
    runtime.stop_thread("user", "chat")
    assert store.queue_solidworks_continuation(pending, {}) is None
    assert retry_targets(store.get("user", source["id"])) == ["_model"]
