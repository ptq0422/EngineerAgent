import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.exceptions import HTTPException

import solidworks_parallel as parallel
from agent_activity import activity, capture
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
        "assembly": {"filename": "fixture.sldasm", "requirements": "assemble the base and two pins", "drawing": True},
    }))


def test_mate_retry_keeps_proven_wall_points_and_maps_renamed_insertions():
    def plan(node, radius, ratio):
        ref = lambda i: {"$result": f"{node}#/components/{i}/component"}
        return [
            {"id": node, "tool": "insert_components", "arguments": {"components": [{"file_path": "A"}, {"file_path": "B"}]}},
            {"id": "seat", "tool": "add_mate", "arguments": {"input_data": {
                "mate_type": "concentric", "component_a": ref(0), "component_b": ref(1),
                "face_a": [radius, 0, 20], "face_b": [radius + .1, 0, 7]}}},
            {"id": "drive", "tool": "add_mate", "arguments": {"mate_type": "gear", "numerator": ratio}},
        ]
    original, retry = plan("insert", 6, 40), plan("new", 0, 80)
    fault = {"code": "MATE_PARAMETER_MISMATCH", "mate": "gear", "field": "ratio", "rollback": "restored"}
    locked = parallel.confirmed_mate_prefix(original, "drive", fault)
    parallel.preserve_confirmed_mates(retry, locked)
    assert retry == plan("new", 6, 80)
    assert original == plan("insert", 6, 40)
    retry[0]["arguments"]["components"].reverse()
    with pytest.raises(ValueError):
        parallel.preserve_confirmed_mates(retry, locked)
    assert not parallel.confirmed_mate_prefix(original, "drive", {"code": "INITIAL_POSE_MISMATCH"})
    old = dict(fault, field="numerator")
    unsafe = dict(old, rollback="partial")
    assert parallel.active_mate_failures({"failures": [old, unsafe, fault]}) == [unsafe, fault]


def test_manifest_rejects_casefolded_collisions_and_path_traversal():
    data = manifest()
    for name in ("BASE.SLDPRT", "../pin.sldprt"):
        data["parts"][1]["filename"] = name
        with pytest.raises(HTTPException):
            parallel.parallel_plan_manifest(parallel.SolidWorksParallelPlan.model_validate(data))


def test_distinguish_referenced_files_instances_and_global_length_unit():
    from solidworks_assembly_acceptance import check_component_types
    from solidworks_measurement_engine import measured_acceptance
    from solidworks_requirement_plan import measurement_table

    unit = dict(source="升降台.xlsx", target="LT-100", parameter="统一长度单位", specification="mm", quote="长度用 mm。")
    total = dict(source=unit["source"], target="LT-100", frame="assembly", quote="共 4 种零件、5 个实例")
    length = dict(source=unit["source"], target="Base", parameter="底座长度", specification="160", quote="D23=160")
    table = measurement_table({"parameters": [
        unit, dict(total, parameter="装配引用零件种类数", specification="4 种零件"),
        dict(total, parameter="装配零件实例总数", specification="5 个实例"), length,
        dict(length, source="其他.xlsx"), dict(length, parameter="转角"),
    ]})
    types, count, size, unrelated, angle = table["parameters"]
    instances = [dict(name=f"{name}-{i}", file_path=f"{name}.SLDPRT", suppressed=False)
                 for i, name in enumerate(("Base", "Post", "Post", "Lift", "Block"))]
    models = {"5": dict(model="5", snapshot="digest", document="LT-100.SLDASM", instances=instances)}
    assert types["rule"]["op"] == "component_type_count"
    assert check_component_types(types, models)["passed"]
    assert measured_acceptance(count, dict(actual=5, unit="count"))["passed"]
    assert not measured_acceptance(count, dict(actual=4, unit="count"))["passed"]
    assert measured_acceptance(size, dict(actual=160, unit="mm"))["passed"]
    assert not measured_acceptance(size, dict(actual=161, unit="mm"))["passed"]
    assert unrelated["rule"]["unit"] is angle["rule"]["unit"] is None


def test_agent_quantity_hint_requires_an_unambiguous_cited_unit():
    from solidworks_requirement_acceptance import review_exceptions

    unit = dict(source="表", parameter="统一长度单位", specification="mm", quote="长度用 mm。")
    row = dict(id="P1", parameter="有效跨幅", specification="160", source="表", quote="有效跨幅 160",
               actual=160, unit="mm", rule={"op": "scalar"}, status="missing", passed=None, reasonCode="comparison")
    reply = '{"reviews":[{"requirement":"P1","quantity":"length","reason":"核对统一长度单位。"}]}'
    conflict = dict(unit, specification="cm", quote="长度用 cm。")
    with patch("solidworks_requirement_acceptance.run_react", AsyncMock(return_value=reply)):
        for conditions, expected in (([], None), ([unit, conflict], None), ([unit], True)):
            item = dict(row)
            asyncio.run(review_exceptions([item], {}, conditions, None, None))
            assert item["passed"] is expected and item["agentReview"]


def test_static_axial_restraint_and_unresolved_bindings_are_independent():
    from solidworks_requirement_plan import prepare_static

    data = manifest()
    data["assembly"].pop("motions")
    row = {"id": "P040", "parameter": "摆臂相对支座的轴向固定", "specification": "禁止轴向窜动",
           "constraint": "axial_fixed", "frame": "assembly", "rule": {}}
    rows = [row, {**row, "id": "P041"}, {**row, "id": "P042"}]
    pair = {"requirement": "P040", "operation": "axial_fixed",
            "left": {"part": "pin", "selector": "plane_min", "axis": "Z"},
            "right": {"part": "base", "selector": "plane_shoulder", "axis": "Z"}}
    data["assembly"]["interfaces"] = [pair, {**pair, "requirement": "P041", "right": None}]
    build = parallel.static_plan_manifest(data, rows)
    plan = {"parallelBuild": build, "modelRequirements": {"parameters": rows}}
    prepare_static(plan)
    assert [r["requirement"] for r in build["assembly"]["interfaces"]] == ["P040"]
    assert set(build["staticDeferred"]) == {"P041", "P042"}
    with patch("solidworks_requirement_acceptance.run_react", AsyncMock(return_value='{"reviews":[]}')) as review:
        report = asyncio.run(parallel.accept_required_parameters(rows[1:], [], None, None,
                                                                inventory_folder=None, manifest=build))
    assert [r["id"] for r in json.loads(review.await_args.args[0])["reviewItems"]] == ["P041", "P042"]
    assert all(r.get("reviewError") for r in report)
    assert all(r["status"] == "missing" and r["passed"] is None for r in report)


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


def planning_catalog():
    catalog = {name: {"name": name, "description": name, "schema": {"type": "object"}}
               for name in ("create_part", "list_bodies", "save_file", "create_loft", "create_sketch",
                            "create_extrusion", "create_cut_profile", "create_reference_plane", "add_spline")}
    catalog["save_file"]["schema"].update(required=["input_data"], properties={
        "input_data": {"type": "object", "required": ["file_path"], "properties": {"file_path": {"type": "string"}}}
    })
    return catalog


@pytest.mark.parametrize("args", [{}, {"input_data": {"file_path": {"$output": "lower-stage-1.sldprt"}}},
                                  {"file_path": "C:/elsewhere.sldprt"}])
def test_unit_validates_and_submits_one_complete_plan_without_iteration_cap(args):
    data = manifest()
    job = {**data["parts"][0], "filename": "GP-002_下壳.sldprt"}

    async def plan(query, instructions, *abilities, completed, max_iterations):
        assert max_iterations is None
        assert "submit_solidworks_phase" not in {tool.name for tool in abilities}
        submit = next(t for t in abilities if t.name == "submit_solidworks_unit")
        assert "maxItems" not in submit.card.input_params["properties"]["operations"]
        submit = submit.func
        start = {"id": "start", "tool": "create_part"}
        save = {"id": "save", "tool": "save_file", "arguments": args}
        assert "error" in await submit(operations=[start, save, {**save, "id": "other"}])
        assert not completed()
        assert await submit(operations=[start, save]) == {"status": "planned"}

    with patch.object(parallel, "run_react", plan):
        draft = asyncio.run(parallel.plan_unit(job, data, planning_catalog()))
    assert draft["outputNames"] == [job["filename"]]
    assert draft["operations"][-1]["arguments"] == {"input_data": {"file_path": {"$output": job["filename"]}}}


def test_schema_loading_is_scoped_deduplicated_and_recoverable_after_compaction():
    data = manifest()
    catalog = planning_catalog()

    async def plan(query, instructions, *abilities, completed, max_iterations):
        assert [s["name"] for s in json.loads(query)["schemas"]] == ["create_part"]
        tools = {t.name: t.func for t in abilities}
        find = tools["find_solidworks_tools"]
        first = await find(names=["create_part", "create_loft", "CREATE_LOFT"])
        assert [s["name"] for s in first["tools"]] == ["create_loft"]
        assert first["already_provided"] == ["create_part"]
        assert not (await find(query="CREATE_LOFT"))["tools"]
        assert len((await find(query="create"))["tools"]) <= 4
        token = parallel.CONTEXT_USAGE.set({"compacted": True})
        try:
            assert [s["name"] for s in (await find(names=["CREATE_LOFT"]))["tools"]] == ["create_loft"]
        finally:
            parallel.CONTEXT_USAGE.reset(token)
        await tools["submit_solidworks_unit"](operations=[
            {"id": "start", "tool": "create_part"}, {"id": "save", "tool": "save_file"}])
        assert completed()

    with patch.object(parallel, "run_react", plan):
        for job in data["parts"]:
            asyncio.run(parallel.plan_unit(job, data, catalog))


def test_part_planner_reads_global_tasks_and_conversation_on_demand():
    data = manifest()
    data["parts"][0]["requirements"] = "孔中心与配合件一致"
    data["parts"][1]["requirements"] = "配合件中心 (33,-10.5) mm"
    data["planning_conversation"] = [
        {"role": "user", "content": "接口尺寸以本轮澄清为准。" * 500},
        {"role": "assistant", "content": "请确认孔深。"},
    ]

    async def reply_without_submission(query, instructions, *abilities, completed, max_iterations):
        context = json.loads(query)
        assert context["task_list"] == [
            {"id": "base", "filename": "base.sldprt", "quantity": 1},
            {"id": "pin", "filename": "pin.sldprt", "quantity": 2},
        ]
        assert context["job"]["requirements"] == "孔中心与配合件一致"
        assert context["shared_requirements"] == data["shared_requirements"]
        assert context["conversation_message_count"] == 2
        assert "配合件中心" not in query and "本轮澄清" not in query
        assert "只规划、提交并保存 job 指定的当前零件" in instructions
        tools = {tool.name: tool.func for tool in abilities}
        full = await tools["read_global_solidworks_plan"](ids=["pin"], include_assembly=True)
        assert full["parts"] == [data["parts"][1]]
        assert full["assembly"] == data["assembly"]
        read = tools["read_solidworks_conversation"]
        assert [row["role"] for row in (await read())["messages"]] == ["user", "assistant"]
        start = await read(message=1)
        tail = await read(message=1, offset=start["next_offset"])
        assert start["content"] + tail["content"] == data["planning_conversation"][0]["content"]
        assert "error" in await read(message=3)
        assert not completed()
        return "请补充孔深。"

    with patch.object(parallel, "run_react", reply_without_submission):
        with pytest.raises(HTTPException, match="模型未调用工作单提交工具。请补充孔深。"):
            asyncio.run(parallel.plan_unit(data["parts"][0], data, planning_catalog()))


def test_assembly_planner_can_resolve_saved_parts_with_local_origins():
    data = manifest()
    data["parts"][1]["requirements"] = "局部原点在底面中心，两实例放置于 (6,0,2) 和 (-6,0,2)。"
    components = [{"part_id": "base", "path": r"C:\test\base.sldprt", "quantity": 1},
                  {"part_id": "pin", "path": r"C:\test\pin.sldprt", "quantity": 2}]
    catalog = {name: {"name": name, "description": name, "schema": {"type": "object"}}
               for name in ("create_assembly", "insert_components", "save_file")}

    async def react(query, prompt, *abilities, completed, max_iterations):
        saved = json.loads(query)["saved_components"]
        tools = {item.name: item.func for item in abilities}
        read = await tools["read_global_solidworks_plan"](ids=[saved[1]["part_id"]])
        assert "(6,0,2) 和 (-6,0,2)" in read["parts"][0]["requirements"]
        assert "总装保存后由后台生成选定的工程图和 PDF" in prompt
        inserts = [{"file_path": saved[index]["file_path"], "x": x, "y": 0, "z": z}
                   for index, x, z in ((0, 0, 0), (1, 6, 2), (1, -6, 2))]
        assert await tools["submit_solidworks_unit"]([
            {"id": "start", "tool": "create_assembly"},
            {"id": "insert", "tool": "insert_components", "arguments": {"input_data": {"components": inserts}}},
            {"id": "save", "tool": "save_file"},
        ]) == {"status": "planned"}
        assert completed()

    with patch.object(parallel, "run_react", react):
        result = asyncio.run(parallel.plan_unit(data["assembly"], data, catalog, components=components))
    assert result["finalVerification"]["component_count"] == 3


@pytest.mark.parametrize("failure", [parallel.PlanningTimeout(), parallel.ModelTemporarilyUnavailable("test")])
def test_part_does_not_restart_the_agent_after_model_failure(failure):
    data = manifest()
    with patch.object(parallel, "run_react", AsyncMock(side_effect=failure)) as react:
        with pytest.raises(type(failure)):
            asyncio.run(parallel.plan_unit(data["parts"][0], data, planning_catalog()))
        react.assert_awaited_once()


@pytest.mark.parametrize("anchor_tool,failed_tool,can_resume", [
    ("create_extruded_profile", "create_cut_profile", True),
    ("exit_sketch", "create_loft", True),
    ("transform_points", "create_loft", True),
    ("exit_sketch", "create_cut_profile", False),
])
def test_parallel_recovery_only_offers_eligible_checkpoints(tmp_path, anchor_tool, failed_tool, can_resume):
    report = tmp_path / "part.json"
    directory = report.with_suffix(".resume")
    directory.mkdir()
    model = directory / "saved.sldprt"
    model.write_bytes(b"saved native model")
    steps = [{"id": "saved", "tool": anchor_tool}, {"id": "failed", "tool": failed_tool}]
    record = directory / "receipt.json"
    reference = {"path": str(model), "digest": digest(model)}
    record.write_text(json.dumps({"completed": 1, "prefix": prefix_digest(steps[:1]), "results": {"saved": {}},
                                  "model": reference}), encoding="utf-8")
    (directory / "latest.json").write_text(json.dumps({"record": str(record), "digest": digest(record)}), encoding="utf-8")
    trace = SolidWorksTrace(tmp_path / "part.trace")
    failure = {"node": "failed", "error": "failed operation"}
    result = parallel.unit_recovery({"operations": steps}, report, trace, failure, use_checkpoint=True)
    assert ("model" in result) == can_resume
    if can_resume:
        assert result["model"] == reference
        assert result["saved_through"] == "saved"
    model.write_bytes(b"changed checkpoint")
    assert "model" not in parallel.unit_recovery({"operations": steps}, report, trace, failure, use_checkpoint=True)


@pytest.mark.parametrize("save_options", [{}, {"as_copy": True}])
def test_selected_motion_checks_the_saved_assembly_instead_of_the_source(tmp_path, save_options):
    source = {"sourceAssembly": str(tmp_path / "guide.sldasm"), "digest": "source", "staticMates": []}
    output = tmp_path / "guide_motion.sldasm"
    components = [{"path": str(tmp_path / f"{part}.sldprt"), "part_id": part, "quantity": 1}
                  for part in ("base", "slide")]
    catalog = {name: {"name": name, "schema": {"type": "object"}} for name in ("list_components", "save_as")}
    draft = parallel.ParallelAssemblyOperations.model_validate({"operations": [
        {"id": "savedInventory0", "tool": "list_components"},
        {"id": "save", "tool": "save_as",
         "arguments": {"input_data": {"file_path": {"$output": output.name}, **save_options}}},
    ]})
    plan = parallel.validate_unit(draft, catalog, catalog, output.name, components, motion_source=source)
    before, save, after = plan["operations"]
    assert save["tool"] == "save_as" and after["tool"] == "list_components"
    assert not save["arguments"]["input_data"].get("as_copy")
    assert plan.get("assemblyInventory") == after["id"] != before["id"]
    instances = [{"name": c["part_id"] + "-1", "file_path": c["path"], "configuration": "Default",
                  "suppressed": False, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]}
                 for c in components]
    report = tmp_path / "report.json"

    def verify(saved):
        report.write_text(json.dumps({"steps": [
            {"id": before["id"], "result": {"assembly_path": source["sourceAssembly"], "instances": instances}},
            {"id": after["id"], "result": {"assembly_path": str(output), "instances": saved}},
        ]}), encoding="utf-8")
        return parallel.verify_assembly_references(report, plan["assemblyInventory"], str(output), components)

    result = verify(instances)
    assert result["verdict"] == "pass"
    assert [row["part"] for row in result["instances"]] == ["base", "slide"]
    assert verify(instances[:1])["verdict"] == "fail"


def test_assembly_reference_receipt_reports_files_and_quantity_mismatches(tmp_path):
    assembly = str(tmp_path / "fixture.SLDASM")
    a, b = (str(tmp_path / filename) for filename in ("a.sldprt", "b.sldprt"))
    file = tmp_path / "report.json"
    components = [{"path": a, "quantity": 1}, {"path": b, "quantity": 2}]

    def write(paths):
        file.write_text(json.dumps({"steps": [{"id": "inventory", "result": {
            "assembly_path": assembly, "instances": [{"file_path": path} for path in paths],
        }}]}), encoding="utf-8")

    write([a.upper(), b, b])
    assert parallel.verify_assembly_references(file, "inventory", assembly, components)["verdict"] == "pass"
    write([a, a, b])
    assert parallel.verify_assembly_references(file, "inventory", assembly, components)["verdict"] == "fail"
    assert parallel.verify_assembly_references(file, "missing", assembly, components)["verdict"] == "inconclusive"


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
              patch.object(backend, "ensure_solidworks", AsyncMock(side_effect=lambda worker: 115 if worker == 1 else 216)),
              patch.object(backend, "StdioClient", side_effect=connect)):
            async with backend.service("solidworks") as first:
                assert first.config.params["env"]["ENGINEER_SW_INSTANCE"] == "115"
                queued = asyncio.create_task(reuse_first())
                async with asyncio.timeout(2):
                    async with backend.service("solidworks", solidworks_worker=2) as second:
                        assert second.config.params["env"]["ENGINEER_SW_INSTANCE"] == "216"
                        assert second.config.params["env"]["SOLIDWORKS_MCP_HEADLESS"] == "0"
                        assert not second_connection.is_set()
            await asyncio.wait_for(queued, 2)
            assert second_connection.is_set()

    asyncio.run(check())


@pytest.mark.parametrize("failure", [None, "part_save", "part_node", "assembly_verification", "missing_verification",
                                     "assembly_references", "drawing_save", "assembly_only", "references_rewritten", "parts_only"])
def test_parallel_instances_and_delivery_dependencies(tmp_path, failure):
    asyncio.run(check_parallel_delivery(tmp_path, failure))


async def check_parallel_delivery(tmp_path, failure):
    task = {"id": "parallel-test", "plan": {"parallelBuild": manifest(), "outputFolder": str(tmp_path)}}
    task["plan"]["acceptanceRules"] = [
        {"rule": "part-thickness", "output": "base.sldprt", "measure": "bbox_z"},
        {"rule": "assembly-height", "output": "fixture.sldasm", "measure": "bbox_z"},
        {"rule": "assembly-count", "measure": "component_count"},
    ]
    if failure == "assembly_only":
        task["plan"]["parallelBuild"]["assembly"]["drawing"] = False
    if failure == "parts_only":
        task["plan"]["parallelBuild"]["assembly"] = None
    planning = set()
    started = set()
    planned_both, started_both = asyncio.Event(), asyncio.Event()
    updates = {}
    bound = {}
    recovery_requests = []
    events = []
    phase = AsyncMock()
    batch = "Fixture-parallel"

    async def plan_unit(unit, _manifest, _catalog, *, components=(), recovery=None):
        with activity("model", "test-planner"):
            pass
        if recovery:
            recovery_requests.append((unit["id"], recovery["failed_node"]["id"], recovery["error"]))
        if components:
            assert failure != "part_save"
            assert all(updates[key]["status"] == "completed" for key in ("base", "pin"))
            assert [item["quantity"] for item in components] == [1, 2]
            assert [Path(item["path"]) for item in components] == [
                tmp_path / "02_零件" / batch / unit["filename"] for unit in manifest()["parts"]
            ]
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

    async def execute(plan, report_file, service, _tool, phase, on_node, on_part_preview=None, snapshot_artifact=None):
        bound[report_file.stem] = await service("solidworks")
        if report_file.stem in {"base", "pin"}:
            assert plan["verifyFinalModel"] is False
            assert not plan["acceptanceRules"]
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
            assert updates["_assembly"]["status"] == "drawing"
            assert plan["operations"][0]["arguments"]["input_data"]["file_path"] == updates["_assembly"]["savedPath"]
            files = [tmp_path / "04_工程图" / batch / filename for filename in ("fixture.SLDDRW", "fixture.pdf")]
            if failure == "drawing_save":
                files.pop()
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            if failure != "part_save" or report_file.stem != "pin":
                path.write_bytes(b"native file")
        report_file.write_text('{"steps": []}', encoding="utf-8")
        for row in plan["operations"]:
            on_node(row["id"], "running", None)
            with activity("mcp", row["tool"]):
                pass
            on_node(row["id"], "completed", {})
        result = {"files": [str(file) for file in files]}
        if report_file.stem == "_assembly":
            assert plan["verifyFinalModel"] is True
            assert [rule["rule"] for rule in plan["acceptanceRules"]] == ["assembly-height", "assembly-count"]
            if failure == "references_rewritten":
                Path(updates["base"]["savedPath"]).write_bytes(b"updated by the assembly save")
            await phase("verifying")
            if failure != "missing_verification":
                result["modelChecks"] = [{"step": "final", "tool": "verify_model", "result": {
                    "verdict": "fail" if failure == "assembly_verification" else "pass",
                }}]
        return result

    def update(key, **values):
        updates.setdefault(key, {}).update(values)

    with (patch.object(parallel, "plan_unit", plan_unit), patch.object(parallel, "execute_sequence", execute),
          patch.object(parallel, "catalog_for", AsyncMock(return_value={
              "open_model": {}, "close_model": {}, "list_components": {}, "verify_model": {},
              "check_interference": {}, "generate_drawing_package": {},
          })),
          patch.object(parallel, "validate_sequence"), patch.object(parallel, "verify_assembly_references", return_value={
              "verdict": "fail" if failure == "assembly_references" else "pass", "message": "reference check",
          }),
          patch.object(parallel, "WORKERS", SolidWorksWorkers(2)), capture(events)):
        pending = parallel.execute_parallel_build(task, tmp_path / "report.json", service, None, phase, update)
        if failure == "part_save":
            with pytest.raises(HTTPException, match="部分零件"):
                await pending
            assert updates["base"]["status"] == "completed"
            assert Path(updates["base"]["savedPath"]).parent == tmp_path / "02_零件" / batch
            assert updates["pin"]["status"] == "failed"
            assert updates["_assembly"]["status"] == "waiting"
        elif failure in {"assembly_references", "references_rewritten"}:
            with pytest.raises(HTTPException, match="总装任务未能完成"):
                await pending
            assert updates["_assembly"]["status"] == "failed"
            assert "_drawing" not in bound and not updates["_assembly"].get("verifiedReferences")
            expected = "reference check" if failure == "assembly_references" else "文件发生变化"
            assert expected in updates["_assembly"]["error"]
        elif failure == "drawing_save":
            with pytest.raises(HTTPException, match="总装任务未能完成"):
                await pending
            assert updates["_assembly"]["status"] == "failed"
            assert Path(updates["_assembly"]["savedPath"]).is_file()
            assert "工程图和 PDF" in updates["_assembly"]["error"]
        elif failure == "parts_only":
            result = await pending
            assert len(result["files"]) == 2
            assert result["modelChecks"] == []
            assert "_assembly" not in updates
            phase.assert_not_awaited()
        else:
            result = await pending
            assert len(result["files"]) == (3 if failure == "assembly_only" else 5)
            assert ("_drawing" in bound) == (failure != "assembly_only")
            assert Path(updates["_assembly"]["savedPath"]).parent == tmp_path / "03_装配" / batch
            assert updates["_assembly"]["status"] == "completed"
            assert updates["_assembly"]["done"] == updates["_assembly"]["total"]
            assert "assemblyReference" in result
            if failure == "assembly_verification":
                assert result["modelChecks"][0]["result"]["verdict"] == "fail"
                assert result["modelChecks"][0]["document"] == "fixture.sldasm"
            if failure == "part_node":
                assert recovery_requests == [("pin", "nativeStep", "草图轮廓需要修复")]
                assert "pin.retry" in bound and "base.retry" not in bound
        assert bound["base"] != bound["pin"]
        assert "_drawing" not in updates
        for part in ("base", "pin"):
            assert updates[part]["nodeStates"]["nativeStep"] == {"status": "completed", "attempts": 1}
            assert [event["kind"] for event in events if event.get("unit") == part] == (
                ["model", "model", "mcp"] if part == "pin" and failure == "part_node" else ["model", "mcp"]
            )


def test_dispatch_preserves_targets_and_uses_original_rows_in_each_worker():
    def row(target, value, frame="part"):
        return dict(target=target, parameter="尺寸", specification=value, frame=frame, sourceIds=["ref1"])

    table = {"dispatch": {"parts": ["底座", "Pin.SLDPRT"], "assemblies": ["滑台"],
                          "quantities": {"底座": 1, "pin": 2}, "drawing_spec": {"source": "图纸", "fits": ["H7"]}},
             "conditions": [{"parameter": "单位", "specification": "毫米"}],
             "parameters": [row("底座", "20"), row("Pin", "OTHER-SIZE"), row("底座", "30"),
                            row("滑台", "配合", "assembly")]}
    data = parallel.checklist_manifest(table, assemble=True)
    base, pin = data["parts"]
    assert base["filename"] == "底座.sldprt" and pin["id"] == "Pin" and pin["quantity"] == 2
    assert data["assembly"]["drawing_spec"]["fits"] == ["H7"]
    assert "OTHER-SIZE" not in json.dumps(data)
    data["solidworks_requirements"] = table

    async def planner(query, instructions, *tools, **kwargs):
        scoped = json.loads(query)["solidworks_requirements"]
        assert scoped["conditions"] == table["conditions"]
        assert scoped["parameters"] == [table["parameters"][i] for i in (0, 2, 3)]
        assert "OTHER-SIZE" not in query
        read = next(t.func for t in tools if t.name == "read_global_solidworks_plan")
        assert (await read(ids=["Pin"]))["parts"][0]["parameters"] == [table["parameters"][1]]
        return "检查完毕"

    with patch.object(parallel, "run_react", planner), pytest.raises(HTTPException, match="检查完毕"):
        asyncio.run(parallel.plan_unit(base, data, planning_catalog()))
    assert parallel.unit_requirements(table, data["assembly"])["parameters"] == table["parameters"]
    del table["dispatch"]["quantities"]["pin"]
    with pytest.raises(HTTPException, match="实例数量"):
        parallel.checklist_manifest(table, assemble=True)
