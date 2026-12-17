import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.exceptions import HTTPException

import solidworks_parallel as parallel
from engineering_tasks import digest
from solidworks_background import SolidWorksWorkers
from solidworks_tools import prefix_digest, solidworks_output_paths
from solidworks_trace import SolidWorksTrace


def manifest():
    return parallel.parallel_plan_manifest(parallel.SolidWorksParallelPlan.model_validate({
        "output_title": "Fixture",
        "shared_requirements": "mm, separate components",
        "parts": [{"id": "base", "filename": "base.sldprt", "requirements": "base"},
                  {"id": "pin", "filename": "pin.sldprt", "requirements": "pin", "quantity": 2}],
        "assembly": {"filename": "fixture.sldasm", "requirements": "assemble the base and two pins"},
    }))


def test_manifest_rejects_casefolded_collisions_and_path_traversal():
    data = manifest()
    for name in ("BASE.SLDPRT", "../pin.sldprt"):
        data["parts"][1]["filename"] = name
        with pytest.raises(HTTPException):
            parallel.parallel_plan_manifest(parallel.SolidWorksParallelPlan.model_validate(data))


def test_rejects_part_writes_outside_its_declared_output():
    rows = [{"id": "part", "tool": "create_part"}, {"id": "save", "tool": "save_file",
            "arguments": {"input_data": {"file_path": {"$output": "other.sldprt"}}}}]
    drafts = parallel.ParallelUnitOperations.model_validate({"operations": rows})
    with pytest.raises(HTTPException, match="最后一个节点"):
        parallel.validate_unit(drafts, {}, {"create_part", "save_file"}, "base.sldprt", ())


def test_part_catalog_includes_native_profiles_and_excludes_drawing_and_document_switches():
    candidates = dict.fromkeys(("create_extruded_profile", "save_file", "open_model", "create_drawing_view", "insert_component"), {})
    assert set(parallel.scoped_catalog(candidates, False)) == {"create_extruded_profile", "save_file"}


def test_part_plan_does_not_require_the_model_verification_tool():
    catalog = {name: {"name": name, "schema": {"type": "object"}} for name in ("create_part", "save_file")}
    draft = parallel.ParallelUnitOperations.model_validate({"operations": [
        {"id": "part", "tool": "create_part"}, {"id": "save", "tool": "save_file",
         "arguments": {"input_data": {"file_path": {"$output": "base.sldprt"}}}},
    ]})
    plan = parallel.validate_unit(draft, catalog, catalog, "base.sldprt", ())
    assert plan["outputNames"] == ["base.sldprt"]
    assert "finalVerification" not in plan


def test_parallel_recovery_only_offers_a_checkpoint_with_a_matching_saved_prefix(tmp_path):
    report = tmp_path / "part.json"
    directory = report.with_suffix(".resume")
    directory.mkdir()
    model = directory / "saved.sldprt"
    model.write_bytes(b"saved native model")
    steps = [{"id": "extrude", "tool": "create_extruded_profile"}, {"id": "bore", "tool": "create_cut_profile"}]
    record = directory / "receipt.json"
    reference = {"path": str(model), "digest": digest(model)}
    record.write_text(json.dumps({"completed": 1, "prefix": prefix_digest(steps[:1]), "results": {"extrude": {}},
                                  "model": reference}), encoding="utf-8")
    (directory / "latest.json").write_text(json.dumps({"record": str(record), "digest": digest(record)}), encoding="utf-8")
    trace = SolidWorksTrace(tmp_path / "part.trace")
    failure = {"node": "bore", "error": "failed cut"}
    result = parallel.unit_recovery({"operations": steps}, report, trace, failure, use_checkpoint=True)
    assert result["model"] == reference
    assert result["saved_through"] == "extrude"
    model.write_bytes(b"changed checkpoint")
    assert "model" not in parallel.unit_recovery({"operations": steps}, report, trace, failure, use_checkpoint=True)


def test_assembly_reference_receipt_must_match_files_and_quantities(tmp_path):
    assembly = str(tmp_path / "fixture.SLDASM")
    a, b = (str(tmp_path / filename) for filename in ("a.sldprt", "b.sldprt"))
    file = tmp_path / "report.json"
    components = [{"path": a, "quantity": 1}, {"path": b, "quantity": 2}]

    def write(paths):
        file.write_text(json.dumps({"steps": [{"id": "inventory", "result": {
            "assembly_path": assembly, "instances": [{"file_path": path} for path in paths],
        }}]}), encoding="utf-8")

    write([a.upper(), b, b])
    parallel.verify_assembly_references(file, "inventory", assembly, components)
    write([a, a, b])
    with pytest.raises(HTTPException, match="总装引用"):
        parallel.verify_assembly_references(file, "inventory", assembly, components)


def test_service_serializes_only_the_requested_worker(tmp_path):
    import agent_backend as backend

    executable = tmp_path / "solidworks-mcp.exe"
    executable.touch()

    def connect(config):
        client = AsyncMock()
        client.config = config
        return client

    async def check():
        second_connection = asyncio.Event()

        async def reuse_first():
            async with backend.service("solidworks", solidworks_worker=1):
                second_connection.set()

        with (patch.object(backend, "DATA", tmp_path),
              patch.object(backend, "server_config", return_value=(executable, [])),
              patch.object(backend, "desktop_executable", return_value=None),
              patch.object(backend, "SOLIDWORKS_CONNECTIONS", {1: asyncio.Lock(), 2: asyncio.Lock()}),
              patch.object(backend, "background_pid", side_effect=lambda path, _exe: 115 if path.name == "background.json" else 216),
              patch.object(backend, "StdioClient", side_effect=connect)):
            async with backend.service("solidworks", solidworks_worker=1) as first:
                assert first.config.params["env"]["ENGINEER_SW_INSTANCE"] == "115"
                queued = asyncio.create_task(reuse_first())
                async with asyncio.timeout(2):
                    async with backend.service("solidworks", solidworks_worker=2) as second:
                        assert second.config.params["env"]["ENGINEER_SW_INSTANCE"] == "216"
                        assert not second_connection.is_set()
            await asyncio.wait_for(queued, 2)
            assert second_connection.is_set()

    asyncio.run(check())


@pytest.mark.parametrize("failure", [None, "part_save", "part_node", "assembly_verification"])
def test_parallel_instances_and_delivery_dependencies(tmp_path, failure):
    asyncio.run(check_parallel_delivery(tmp_path, failure))


async def check_parallel_delivery(tmp_path, failure):
    task = {"id": "parallel-test", "plan": {"parallelBuild": manifest(), "outputFolder": str(tmp_path)}}
    planning = set()
    started = set()
    planned_both, started_both = asyncio.Event(), asyncio.Event()
    updates = {}
    bound = {}
    recovery_requests = []
    phase = AsyncMock()

    async def plan_unit(unit, _manifest, _catalog, *, components=(), recovery=None):
        if recovery:
            recovery_requests.append((unit["id"], recovery["failed_node"]["id"], recovery["error"]))
        if components:
            assert failure != "part_save"
            assert all(updates[key]["status"] == "completed" for key in ("base", "pin"))
            assert [item["quantity"] for item in components] == [1, 2]
        else:
            planning.add(unit["id"])
            if len(planning) == 2:
                planned_both.set()
            await asyncio.wait_for(planned_both.wait(), 2)
        return {"operations": [{"id": "nativeStep", "tool": "save_file", **({"arguments": {"repaired": True}} if recovery else {})}],
                "outputNames": [unit["filename"]],
                **({"assemblyInventory": "inventory"} if components else {})}

    async def service(_name, *, solidworks_worker):
        return solidworks_worker

    async def execute(plan, report_file, service, _tool, phase, on_node, on_part_preview=None):
        bound[report_file.stem] = await service("solidworks")
        if report_file.stem in {"base", "pin"}:
            assert plan["verifyFinalModel"] is False
            assert on_part_preview is not None
            started.add(report_file.stem)
            if len(started) == 2:
                started_both.set()
            await asyncio.wait_for(started_both.wait(), 2)
        if failure == "part_node" and report_file.stem == "pin":
            on_node("nativeStep", "failed", "草图轮廓需要修复")
            raise HTTPException(422, "草图轮廓需要修复")
        files = list(solidworks_output_paths(plan).values())
        if report_file.stem == "_drawing":
            assert updates["_assembly"]["status"] == "completed"
            files = [tmp_path / "Fixture-parallel" / filename for filename in ("fixture.SLDDRW", "fixture.pdf")]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            if failure != "part_save" or report_file.stem != "pin":
                path.write_bytes(b"native file")
        report_file.write_text('{"steps": []}', encoding="utf-8")
        on_node("nativeStep", "completed", {})
        result = {"files": [str(file) for file in files]}
        if report_file.stem == "_assembly":
            assert plan["verifyFinalModel"] is True
            await phase("verifying")
            result["modelChecks"] = [{"step": "final", "result": {
                "verdict": "fail" if failure == "assembly_verification" else "pass",
            }}]
        return result

    def update(key, **values):
        updates.setdefault(key, {}).update(values)

    with (patch.object(parallel, "plan_unit", plan_unit), patch.object(parallel, "execute_sequence", execute),
          patch.object(parallel, "catalog_for", AsyncMock(return_value={"open_model": {}, "generate_drawing_package": {}})),
          patch.object(parallel, "validate_sequence"), patch.object(parallel, "verify_assembly_references"),
          patch.object(parallel, "WORKERS", SolidWorksWorkers(2))):
        pending = parallel.execute_parallel_build(task, tmp_path / "report.json", service, None, phase, update)
        if failure == "part_save":
            with pytest.raises(HTTPException, match="部分零件"):
                await pending
            assert updates["base"]["status"] == "completed"
            assert updates["pin"]["status"] == "failed"
            assert updates["_assembly"]["status"] == updates["_drawing"]["status"] == "waiting"
        elif failure == "assembly_verification":
            with pytest.raises(HTTPException, match="总装未通过"):
                await pending
            assert updates["base"]["status"] == updates["pin"]["status"] == "completed"
            assert updates["_assembly"]["status"] == "failed"
            assert updates["_drawing"]["status"] == "waiting"
        else:
            result = await pending
            assert len(result["files"]) == 5
            assert [check["document"] for check in result["modelChecks"]] == ["fixture.sldasm"]
            assert updates["_assembly"]["status"] == updates["_drawing"]["status"] == "completed"
            if failure == "part_node":
                assert recovery_requests == [("pin", "nativeStep", "草图轮廓需要修复")]
                assert "pin.retry" in bound and "base.retry" not in bound
        assert bound["base"] != bound["pin"]
