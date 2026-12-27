"""In-memory solver and disposable fixture files. No running CAD application required."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from starlette.exceptions import HTTPException

import solidworks_motion_task as planning
from engineering_tasks import digest
from solidworks_background import SolidWorksWorkers
from solidworks_inspection_skills import guidance as inspection_guidance
from solidworks_motion_drives import compile_drives, expand_native_groups
from solidworks_motion_source import check_motion_instances, on_motion_worker, require_motion_layout
from solidworks_native_preview import capture_native_preview
from solidworks_parallel import SelectedMotionOperations


def instance(name, z=0):
    return {"name": name, "part": name, "fixed": name == "base", "configuration": "Default",
            "suppressed": False, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, z, 1, 0, 0, 0]}


SLIDE = dict(name="X", driver="table", reference="base", axis="X", kind="linear",
             initial=0, start=-10, end=10, samples=5, drive_mode="free")


@pytest.mark.parametrize("change,reason", [
    ({"configuration": ""}, "缺少引用配置"), ({"suppressed": True}, "已被抑制"),
    ({"suppressed": None}, "抑制状态"), ({"name": "BASE"}, "重复"),
    ({"file_path": ""}, "路径"), ({"file_path": "child.sldasm"}, "嵌套总装"),
])
def test_motion_input_identifies_invalid_component(change, reason):
    rows = [{**instance(n), "file_path": n + ".sldprt"} for n in ("base", "table")]
    rows[1].update(change)
    with pytest.raises(HTTPException) as error:
        check_motion_instances(rows)
    assert reason in error.value.detail and rows[1]["name"] in error.value.detail


@pytest.mark.parametrize("change,reason", [
    ({"configuration": "Other"}, "配置"), ({"file_path": "other.sldprt"}, "路径"),
    ({"transform": instance("slide", .01)["transform"]}, "初始位姿"),
])
def test_motion_checks_each_occurrence_before_editing(change, reason):
    saved = [{**instance(name), "file_path": "slide.sldprt"} for name in ("slide-1", "slide-2")]
    require_motion_layout(saved, list(reversed(saved)))
    with pytest.raises(HTTPException) as error:
        require_motion_layout(saved, [saved[0], {**saved[1], **change}])
    assert reason in error.value.detail and "slide-2" in error.value.detail


def test_motion_only_uses_saved_files_on_a_clean_worker(tmp_path, monkeypatch):
    assembly = tmp_path / "fixture.SLDASM"
    assembly.write_bytes(b"saved assembly")
    rows = []
    for name in ("base", "XBeam"):
        part = tmp_path / (name + ".SLDPRT")
        part.write_bytes(name.encode())
        rows.append({**instance(name), "file_path": str(part)})
    workers = SolidWorksWorkers(2)
    monkeypatch.setattr(planning, "WORKERS", workers)
    events = []

    @asynccontextmanager
    async def service(_, *, solidworks_worker):
        assert list(workers.active) == [solidworks_worker]
        yield {"worker": solidworks_worker}

    async def tool(client, name, input_data=None, **options):
        worker = client["worker"]
        active = client.get("copy")
        if name == "list_open_documents":
            return {"documents": [{"is_active": True, "path": active}] if active else []}
        events.append((worker, name))
        if name == "open_model":
            assert input_data["read_only"] and input_data["file_path"] != str(assembly)
            client["copy"] = input_data["file_path"]
        elif name == "list_components":
            return {"assembly_path": active, "instances": [rows[0], {**rows[1], "dirty": worker == 1}]}
        elif name == "list_mates":
            assert worker == 2
            return {"assembly_path": active, "mates": []}
        elif name == "close_model":
            assert active and input_data == {"save": False}
            client.clear()
        else:
            raise AssertionError(name)
        return {}

    calls = []
    docs = [{"path": "guide.xlsx", "content": "X 轴 0至10 mm"}]

    async def respond(query, instructions, **options):
        assert not workers.active
        assert inspection_guidance("motion") not in instructions
        calls.append(json.loads(query))
        assert planning.REQUEST_MODEL.get() == "main"
        assert planning.REQUEST_REASONING_EFFORT.get() == "high"
        return '{"motions":[{"name":"X","kind":"linear","driver":"part2","reference":"part1","axis":"X","initial":0,"start":0,"end":10}]}'

    monkeypatch.setattr(planning, "run_react", respond)
    async def run():
        planning.REQUEST_MODEL.set("main")
        planning.REQUEST_REASONING_EFFORT.set("high")
        return await planning.plan_selected_motion(assembly, tmp_path, {"rows": [], "version": 1},
                                                   "X 轴 0至10 mm", "", service, tool,
                                                   planning_context={"planningDocuments": docs})

    plan = asyncio.run(run())
    assert plan["repairProfile"] == "main" and plan["reasoningEffort"] == "high"
    assert plan["motionWorker"] == 2 and plan["motionTask"]["selectedAssembly"]
    assert plan["solidworksRequirementReview"] is False
    assert len(calls) == 1 and calls[0]["referenceDocuments"] == docs
    assert "motionRequirements" not in calls[0]
    assert not {"modelRequirements", "acceptanceRules", "acceptanceSources", "operations"}.intersection(plan)
    assert plan["motionTask"]["sourceId"] is None
    assert events == [(1, "open_model"), (1, "list_components"), (1, "close_model"),
                      (2, "open_model"), (2, "list_components"), (2, "list_mates"), (2, "close_model")]
    assert assembly.read_bytes() == b"saved assembly" and not list(tmp_path.glob("~*.sldasm"))


def test_all_dirty_workers_stop_once_per_slot():
    pool = SolidWorksWorkers(2)
    calls = []

    async def read(worker):
        calls.append(worker)
        check_motion_instances([{**instance(n), "file_path": n + ".sldprt", "dirty": n == "XBeam"}
                                for n in ("base", "XBeam")])

    with pytest.raises(HTTPException) as exc:
        asyncio.run(on_motion_worker(pool, "test", read, preferred=2))
    assert calls == [2, 1] and not pool.active
    assert "XBeam.sldprt" in exc.value.detail and "2 个前台实例" in exc.value.detail


def test_native_recipes_preserve_guide_freedom():
    source = {"initialInstances": [instance("base"), instance("table", .04), instance("jaw", .06)],
              "staticMates": []}
    payload = {"operations": [{"id": "read", "tool": "list_components"}, {"id": "save", "tool": "save_as"}],
               "linear_guides": [1], "rigid_groups": [{"anchor": "table", "members": ["jaw"]}]}
    draft = SelectedMotionOperations.model_validate(payload)
    expand_native_groups(draft, source, [SLIDE], {"add_mate": {"schema": {"properties": {"input_data": {}}}}})
    mates = [op.arguments["input_data"] for op in draft.operations if op.tool == "add_mate"]
    assert len(mates) == 5
    assert [a["entity_a"] for a in mates[-2:]] == ["Top Plane", "Front Plane"]
    assert [a.get("distance") for a in mates] == [None, None, 20, None, 40]
    assert compile_drives([SLIDE], source, draft.model_dump()["operations"], []) == []
    with pytest.raises(ValueError, match="独立驱动"):
        expand_native_groups(SelectedMotionOperations.model_validate(payload), source,
                             [SLIDE, {**SLIDE, "driver": "jaw", "reference": "table", "axis": "Y"}], {})
    with pytest.raises(ValueError, match="缺少原生"):
        compile_drives([SLIDE], source, [], [])
    with pytest.raises(ValueError, match="缺少原生"):
        compile_drives([SLIDE], source, draft.model_dump()["operations"][:4], [])


@pytest.mark.parametrize("dirty_first", [False, True])
@pytest.mark.parametrize("batched", [False, True])
def test_preview_keeps_native_group_readbacks_and_other_side(tmp_path, dirty_first, batched):
    from types import SimpleNamespace

    class BatchClient(dict):
        async def list_tools(self, timeout):
            return [SimpleNamespace(name="set_component_poses")]
    assembly = tmp_path / "output.SLDASM"
    assembly.write_bytes(b"fixture")
    saved = [instance(n) for n in ("table", "base", "jaw")]
    parts, versions = [], {}
    for row in saved:
        path = tmp_path / (row["part"] + ".sldprt")
        path.write_text(row["part"])
        row["file_path"] = str(path)
        parts.append({"id": row["part"], "quantity": 1, "path": str(path)})
        versions[row["part"]] = digest(path)
    result = {"assemblyReference": {"path": str(assembly), "digest": digest(assembly)},
              "assemblyPlacement": {"instances": saved, "driveMates": {}},
              "parts": parts, "componentVersions": versions}
    active, calls = None, []

    opened = []

    @asynccontextmanager
    async def service(_, *, solidworks_worker=None):
        opened.append(solidworks_worker)
        yield BatchClient(worker=solidworks_worker) if batched else {"worker": solidworks_worker}

    async def tool(client, name, input_data=None, **options):
        nonlocal active
        calls.append(name)
        if name == "list_open_documents":
            return {"documents": [{"is_active": True, "path": active}] if active else []}
        if name == "open_model":
            active = input_data["file_path"]
            assert active != str(assembly) and input_data["read_only"]
        elif name == "close_model":
            assert input_data["save"] is False
            active = None
        elif name == "list_components":
            rows = [{**i, "transform": i["transform"].copy()} for i in saved]
            rows[0]["dirty"] = client["worker"] == 1
            rows[0]["transform"][9] = client.get("x", 0)
            rows[2]["transform"][9] = client.get("x", 0) * .5
            return {"assembly_path": active, "instances": rows}
        elif name == "list_mates":
            return {"assembly_path": active, "mates": [{"name": "guide", "type": "coincident",
                    "components": ["table", "base"], "suppressed": False}]}
        elif name == "set_component_poses":
            assert options["wait_seconds"] == 360 and input_data["assembly_path"] == active
            assert client["worker"] != 1 and len(input_data["targets"]) == 2
            initial = {i["name"]: i["transform"] for i in saved}
            reply = {"assembly_path": active, "component": "table", "frames": [], "initial": initial,
                     "configurations": {i["name"]: i["configuration"] for i in saved}}
            for i, target in enumerate(input_data["targets"]):
                x = target["transform"][9]
                if x > 0 and i:
                    return {**reply, "failure": "blocked", "failed_index": i}
                poses = {k: v.copy() for k, v in initial.items()}
                poses["table"][9], poses["jaw"][9] = x, x * .5
                reply["frames"].append({"index": i, "transforms": poses, "receipt": {
                    "component": "table", "assembly_path": active, "transform": poses["table"]}})
            return reply
        elif name == "set_component_pose":
            assert options["wait_seconds"] == 360
            assert client["worker"] != 1
            assert input_data["assembly_path"] == active
            client["x"] = input_data["transform"][9]
            if client["x"] > 0:
                raise ValueError("blocked")
        else:
            raise AssertionError(name)
        return {}

    workers = SolidWorksWorkers(2) if dirty_first else None
    preview = asyncio.run(capture_native_preview([SLIDE], result, tmp_path, service, tool, lambda _: None,
                                                 workers=workers))
    assert opened == ([1, 2, 2] if dirty_first else [None, None])
    run = preview["runs"][0]
    assert run["warnings"] == ["blocked"]
    assert [f["target"] for f in run["frames"]] == ([-10, -5, 0, 5] if batched else [-10, -5, 0])
    if batched:
        assert calls.count("set_component_poses") == 2 and "set_component_pose" not in calls
        assert calls.count("list_components") == len(opened)
    assert run["frames"][0]["transforms"]["jaw"][9] == -.005
    assert "motionStudies" not in result and "verify_model" not in calls
    assert calls.count("close_model") == len(opened) and assembly.read_bytes() == b"fixture"


def test_mechanism_compiles_instance_groups_without_locking_slide():
    from solidworks_motion_drives import apply_mechanism, mechanism_plan

    rows = [instance("base"), {**instance("table", .04), "fixed": True},
            {**instance("jaw-1", .05), "part": "jaw", "fixed": True},
            {**instance("jaw-2", .07), "part": "jaw", "fixed": True}]
    groups = {"fixed_group": ["base"], "rigid_groups": [{"anchor": "table", "members": ["jaw-1", "jaw-2"]}]}
    source = {"initialInstances": rows, "staticMates": [], "mechanism": mechanism_plan([SLIDE], rows, groups)}
    draft = SelectedMotionOperations.model_validate({"operations": [
        {"id": "read", "tool": "list_components"}, {"id": "save", "tool": "save_as"}], "linear_guides": [1]})
    catalog = {name: {"schema": {"properties": {"input_data": {}}}}
               for name in ("set_component_states", "add_mates", "add_mate")}
    apply_mechanism(draft, source, catalog)
    expand_native_groups(draft, source, [SLIDE], catalog)
    assert source["mechanism"]["joints"][0]["type"] == "prismatic_joint"
    assert draft.operations[1].arguments["input_data"]["components"] == [
        {"component": n, "fixed": False} for n in ["jaw-1", "jaw-2", "table"]]
    mates = [op.arguments["input_data"] for op in draft.operations if op.tool == "add_mate"]
    assert mates[:2] == [{"mate_type": "lock", "component_a": "table", "component_b": n}
                         for n in ["jaw-1", "jaw-2"]]
    assert [m["entity_a"] for m in mates[2:]] == ["Top Plane", "Front Plane"]
    assert compile_drives([SLIDE], source, draft.model_dump()["operations"], []) == []
    with pytest.raises(ValueError, match="冲突"):
        mechanism_plan([SLIDE], rows, {**groups, "fixed_group": ["jaw-2"]})


@pytest.mark.parametrize("count,expected", [(32, [32]), (50, [50]), (52, [50, 2])])
def test_lock_batch_capacity(tmp_path, count, expected):
    from solidworks_motion_stages import MotionStages

    ops = [{"tool": "add_mate", "id": f"lock{i}", "arguments": {"input_data": {
        "mate_type": "lock", "component_a": "base", "component_b": f"block-{i}"}}} for i in range(count)]
    # A non-lock with the same phase label must never disable the native lock path.
    ops.append({"tool": "add_mate", "id": "plane", "description": "刚性组 · plane",
                "arguments": {"mate_type": "coincident"}})
    stages = MotionStages({"operations": ops, "motionInputs": [], "inputCheckpoint": {}}, tmp_path)
    calls = []

    async def tool(_, name, *, input_data, wait_seconds):
        assert name == "add_mates" and wait_seconds == 360
        mates = input_data["mates"]
        calls.append(len(mates))
        return {"status": "success", "results": [{"status": "success", "part": m["component_b"]} for m in mates]}

    async def run():
        for i in range(count + 1):
            result = await stages.batch(i, "C:/test.sldasm", None, tool,
                                        {"add_mates": {}, "add_mate": {}}, lambda *_: None)
            if i == count:
                assert result is None
            else:
                assert result["part"] == f"block-{i}"

    asyncio.run(run())
    assert calls == expected and not stages.pending


def test_saved_pose_guides_batch_by_phase_and_stop_before_drives(tmp_path):
    from solidworks_motion_stages import MotionStages

    ops = []
    for label, count in [("直线导向", 6), ("被动转动副", 9), ("被动转动副", 1)]:
        for i in range(count):
            args = {"component_a": "table", "component_b": "base", "alignment": "closest",
                    "entity_a": "Origin" if label == "被动转动副" else "Top Plane", "entity_b": "Top Plane",
                    "mate_type": "distance" if i % 2 else "coincident"}
            ops.append({"id": f"m{len(ops)}", "tool": "add_mate", "description": label + " · test",
                        "arguments": {"input_data": args}})
    stages = MotionStages({"operations": ops, "motionInputs": [], "inputCheckpoint": {},
                           "driveBindings": [{"operation": "m15"}]}, tmp_path)
    calls = []

    async def tool(_, name, *, input_data, wait_seconds):
        assert name == "add_mates" and input_data["preserve_pose"] and wait_seconds == 360
        calls.append(len(input_data["mates"]))
        return {"status": "success", "results": [{"status": "success"} for _ in input_data["mates"]]}

    async def run():
        for i in range(len(ops)):
            receipt = await stages.batch(i, "C:/test.sldasm", None, tool,
                                         {"add_mates": {}, "add_mate": {}}, lambda *_: None)
            assert (receipt is None) == (i == 15)

    asyncio.run(run())
    assert calls == [6, 9]


def test_rotary_joint_keeps_gear_transmission_and_passive_follower():
    rows = [instance(n) for n in ("base", "small", "large")]
    manifest = {"output_title": "带轮", "shared_requirements": "保留已保存的零件",
                "parts": [{"id": n, "filename": n + ".SLDPRT", "quantity": 1,
                           "requirements": "复用原零件", "targets": [n]} for n in ("base", "small", "large")],
                "assembly": {"filename": "belt.SLDASM", "requirements": "带轮传动"}}
    study = dict(name="K4", driver="small", reference="base", follower="large", axis="Z",
                 kind="rotary", joint="revolute", coupling="gear", pivot_mm=[0, 0, 0],
                 initial=0, start=0, end=90)
    data = {"motions": [study], "passive_joints": [{"component": "large", "reference": "base", "axis": "Z"}]}
    built, issues, _ = planning._bind_native(data, manifest, rows)
    assert not issues
    plan = planning.mechanism_plan(built["assembly"]["motions"], rows, data)
    assert [j["type"] for j in plan["joints"]] == ["revolute_joint"]
    assert plan["transmissions"] == [{"motion": 1, "type": "gear", "driver": "small", "follower": "large"}]
    assert plan["passive_joints"][0]["component"] == "large"
    assert planning.mechanism_plan([{**study, "joint": "gear"}], rows, data) == plan


def test_passive_shaft_follows_table_without_rotation_lock():
    from solidworks_motion_drives import apply_mechanism, mechanism_plan

    rows = [instance("base"), instance("table"), {**instance("shaft", -.012), "fixed": True}]
    data = {"passive_joints": [{"component": "shaft", "reference": "table", "axis": "X"}]}
    source = {"initialInstances": rows, "staticMates": [], "mechanism": mechanism_plan([SLIDE], rows, data)}
    draft = SelectedMotionOperations.model_validate({"operations": [
        {"id": "read", "tool": "list_components"}, {"id": "save", "tool": "save_as"}], "linear_guides": [1]})
    catalog = {"set_component_states": {"schema": {}}}
    apply_mechanism(draft, source, catalog)
    expand_native_groups(draft, source, [SLIDE], catalog)
    assert draft.operations[1].arguments["components"] == [{"component": "shaft", "fixed": False}]
    mates = [op.arguments for op in draft.operations if op.arguments.get("component_a") == "shaft"]
    assert [(m["entity_a"], m["entity_b"], m.get("distance")) for m in mates] == [
        ("Right Plane", "Right Plane", None), ("Origin", "Top Plane", None), ("Origin", "Front Plane", 12)]
    assert all(m["component_b"] == "table" and m["mate_type"] != "lock" for m in mates)
    assert compile_drives([SLIDE], source, draft.model_dump()["operations"], []) == []
    with pytest.raises(ValueError, match="刚性随动"):
        mechanism_plan([SLIDE], rows, {**data, "rigid_groups": [{"anchor": "table", "members": ["shaft"]}]})


def test_motion_batch_failure_resumes_previous_stage_without_extra_mesh(tmp_path, monkeypatch):
    from pathlib import Path
    import solidworks_tools as tools
    from solidworks_motion_stages import MotionStages
    from solidworks_live_preview import LivePartPreview

    raw = tmp_path / "source.SLDASM"
    raw.write_bytes(b"original")
    rows, deps = [], {}
    for name in ("base", "table", "jaw", "shoe"):
        path = tmp_path / (name + ".SLDPRT")
        path.write_bytes(name.encode())
        deps[str(path)] = digest(path)
        rows.append({**instance(name), "file_path": str(path)})
    ops = [{"id": "read", "tool": "list_components", "arguments": {}}]
    for i, (mate, name) in enumerate([("lock", "jaw"), ("lock", "shoe"),
                                      ("concentric", "base"), ("coincident", "base")]):
        ops.append({"id": f"mate{i}", "tool": "add_mate", "arguments": {"input_data": {
            "component_a": "table", "component_b": name, "mate_type": mate}}})
    ops.append({"id": "save", "tool": "save_as", "arguments": {"input_data": {"file_path": {"$output": "out.SLDASM"}}}})
    plan = {"operations": ops, "inputCheckpoint": {"path": str(raw), "digest": digest(raw)},
            "assemblyDependencyDigests": deps, "assemblyDependencies": list(deps), "motionInputs": rows,
            "outputFolder": str(tmp_path), "outputNames": ["out.SLDASM"], "verifyFinalModel": False}
    active, calls, events, attempts = None, [], [], []
    catalog = {n: {"name": n, "schema": {"type": "object"}} for n in
               ["list_components", "add_mates", "add_mate", "list_mates", "save_as", "export_stl", "list_open_documents"]}

    @asynccontextmanager
    async def service(_):
        yield None

    async def fetch(_):
        return catalog

    async def tool(_, name, input_data=None, **options):
        nonlocal active
        calls.append(name)
        receipt = {"status": "success"}
        if name == "open_model":
            active = input_data["file_path"]
        elif name == "list_open_documents":
            receipt["documents"] = [{"is_active": True, "path": active}] if active else []
        elif name == "list_components":
            receipt.update(instances=rows, assembly_path=active)
        elif name == "list_mates":
            receipt.update(mates=[], assembly_path=active)
        elif name == "add_mates":
            assert options["wait_seconds"] == 360
            attempts.append([m["mate_type"] for m in input_data["mates"]])
            receipt["results"] = [{"status": "success", "mate": {"geometry_moved": False}}] * 2
            if len(attempts) == 2:
                receipt.update(status="error", failed_index=1, results=receipt["results"][:1],
                               message='MATE_FAILURE {"code": "MATE_FACE_NOT_FOUND"}')
        elif name == "save_as":
            path = input_data["file_path"]
            Path(path).write_bytes(b"stage")
            if input_data.get("as_copy"):
                receipt.update(kept_original=True, current_path=active, file_path=path)
            else:
                active = path
        elif name == "close_model":
            active = None
        elif name == "export_stl":
            Path(input_data["file_path"]).write_bytes(b"solid facet " + b" " * 90)
        else:
            pytest.fail(name)
        return receipt

    monkeypatch.setattr(tools, "fetch_catalog", fetch)
    preview = LivePartPreview(tmp_path / "model.stl", tool, lambda *args: None)
    def execute():
        return asyncio.run(tools.execute_sequence(plan, tmp_path / "report.json", service, tool, None,
                           on_node=lambda *args: events.append(args), on_part_preview=preview.snapshot))

    with pytest.raises(HTTPException) as err:
        execute()
    assert "mate3" in err.value.detail and "MATE_FACE_NOT_FOUND" in err.value.detail
    assert ("mate2", "completed", None) in events
    assert MotionStages({**plan, "assemblyDependencyDigests": {}}, tmp_path).checkpoint() is None
    ops[1]["id"] = "renamed"
    ops[4]["arguments"]["input_data"]["entity_a"] = "Top Plane"
    assert execute()["stepCount"] == len(ops)
    assert any(s == "stage" and d.get("restored") == 2 for _, s, d in events)
    assert attempts == [["lock", "lock"], ["concentric", "coincident"], ["concentric", "coincident"]]
    assert calls.count("export_stl") == 1
    assert raw.read_bytes() == b"original"
    assert any(s == "restored" and "renamed" in d for _, s, d in events)
    # Corruption of the last checkpoint leaves the preceding phase usable.
    latest = MotionStages(plan, tmp_path).checkpoint()
    Path(latest["path"]).write_bytes(b"changed")
    earlier = MotionStages(plan, tmp_path)
    assert earlier.checkpoint() and len(earlier.restore["results"]) == 2



def test_motion_reuses_only_matching_mesh(tmp_path):
    from solidworks_live_preview import LivePartPreview

    rows = [instance("base"), instance("table", .04)]
    for folder in ("old.units", "new.units"):
        (tmp_path / folder).mkdir()
    old = LivePartPreview(tmp_path / "old.units/_assembly.preview.stl", None, None)
    old.path.write_bytes(b"solid facet " + b" " * 90)
    old.last_operation = "save_as"
    old.record_mesh({"path": "model.sldasm", "digest": "saved"}, {"p": "version"}, rows)
    events = []
    new = LivePartPreview(tmp_path / "new.units/_assembly.preview.stl", None, events.append)
    new.reuse_source(["old"], "saved", {"p": "changed"}, rows)
    new.reuse_source(["old"], "saved", {"p": "version"}, [rows[0], instance("table", .05)])
    assert not events and not new.path.exists()
    new.reuse_source(["old"], "saved", {"p": "version"}, rows)
    assert len(events) == 1 and new.path.read_bytes() == old.path.read_bytes()


def test_motion_group_only_submission(monkeypatch):
    import solidworks_parallel as parallel
    from solidworks_motion_drives import mechanism_plan

    rows = [instance(n) for n in ("base", "table", "jaw")]
    mechanism = mechanism_plan([SLIDE], rows, {"rigid_groups": [{"anchor": "table", "members": ["jaw"]}]})
    source = {"sourceAssembly": "original.sldasm", "digest": "v1", "staticMates": [],
              "initialInstances": rows, "mechanism": mechanism}
    job = {"filename": "move.sldasm", "motions": [SLIDE]}
    manifest = {"assembly": job, "shared_requirements": "", "motion_task": source}
    catalog = {n: {"name": n, "schema": {"type": "object"}, "description": "", "verification": ""}
               for n in ("add_mate", "add_mates", "list_components", "save_as")}

    async def respond(query, instructions, *abilities, **kwargs):
        assert await abilities[0].func(linear_guides=[1]) == {"status": "planned"}

    monkeypatch.setattr(parallel, "run_react", respond)
    plan = asyncio.run(parallel.plan_unit(job, manifest, catalog, components=[
        {"path": row["name"] + ".sldprt", "quantity": 1} for row in rows]))
    assert [op["tool"] for op in plan["operations"]] == [
        "list_components", "add_mate", "add_mate", "add_mate", "save_as", "list_components"]


@pytest.mark.parametrize("partial", [False, True])
def test_sampled_motion_review_uses_relative_solver_values(tmp_path, monkeypatch, partial):
    import json
    from solidworks_native_preview import review_tracks

    path = tmp_path / "motion.sldasm"
    path.write_bytes(b"fixture")
    reference = {"path": str(path), "digest": digest(path)}
    plan = {"modelRequirements": {"parameters": [
        dict(id="P001", frame="motion", target="table", parameter="行程", specification="10 mm"),
        dict(id="P002", frame="motion", target="table", parameter="无干涉", specification="全程"),
        dict(id="P003", frame="motion", target="table", parameter="随动", specification="同步")],
        "conditions": []}}
    track = dict(id="motion-1", name="Z", driverPart="table", referencePart="base", axis="Z",
                 initialIndex=1, direction=1, kind="linear", total=3 if partial else 2,
                 snapshot=reference["digest"], warnings=[], instances=[instance("table")],
                 frames=[dict(index=i+1, actual=30+10*i, target=99, reached=True,
                              transforms={"table": instance("table", i*.01)["transform"]}) for i in range(2)])
    delivery = {"nativePreview": {"runs": [track]}, "assemblyReference": reference, "parts": []}

    async def respond(query, prompt, *tools, **kwargs):
        assert [t.name for t in tools] == ["read_measurements"]
        assert json.loads(query)["inventory"][0]["readings"][0]["actual"] == [0, 10]
        return json.dumps({"decisions": [dict(requirement=k, status="passed", readings=["motion-1.1"],
                                             reason="采样覆盖") for k in ("P001", "P002", "P003")]})

    monkeypatch.setattr("solidworks_checklist_review.run_react", respond)
    travel, interference, follower = asyncio.run(review_tracks(plan, delivery, lambda _: None))
    assert travel["status"] == ("missing" if partial else "passed")
    assert interference["status"] == follower["status"] == "missing"

def test_motion_mesh_requests_share_service_and_release_worker(tmp_path):
    from solidworks_live_preview import _mesh_request, _mesh_sessions
    workers = SolidWorksWorkers(1)
    sessions = []

    @asynccontextmanager
    async def service(name, *, solidworks_worker):
        sessions.append(solidworks_worker)
        yield object()

    async def export(client):
        return client

    async def run():
        first = await _mesh_request(tmp_path, workers, service, export)
        assert await _mesh_request(tmp_path, workers, service, export) is first
        assert sessions == [1]
        await _mesh_sessions[asyncio.get_running_loop(), tmp_path][1]
        assert not workers.active

    asyncio.run(run())

def test_shared_preview_batches_only_missing_parts(tmp_path):
    import struct
    from pathlib import Path
    from types import SimpleNamespace
    from solidworks_live_preview import cache_part_mesh, cached_mesh, finished_mesh

    workers = SolidWorksWorkers(1)
    calls = []
    box = {"min": [-2, -1, 0], "size": [2, 3, 4]}
    mesh = tmp_path / "part.preview.stl"
    mesh.write_bytes(bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 2, 0, 4, 0, 3, 0, 0))
    refs = []
    for i in range(4):
        path = tmp_path / f"{i}.sldprt"
        path.write_bytes(bytes([i]))
        refs.append({"path": str(path), "digest": digest(path)})
    version = refs[0]["digest"]
    assert not cache_part_mesh(tmp_path, mesh, version, "A", {**box, "size": [9, 3, 4]})
    assert cache_part_mesh(tmp_path, mesh, version, "A", box)
    assert not cached_mesh(tmp_path, version, "B")

    class Client:
        async def list_tools(self, timeout):
            return [SimpleNamespace(name="export_part_meshes")]

    @asynccontextmanager
    async def service(name, **kwargs):
        yield Client()

    async def tool(client, name, input_data, **kwargs):
        assert name == "export_part_meshes"
        rows = input_data["parts"]
        calls.append([r["digest"] for r in rows])
        for r in rows:
            Path(r["output"]).write_bytes(mesh.read_bytes())
        return {"meshes": [{"error": "missing"} if r["digest"] == refs[2]["digest"]
                           else {**r, "box": box} for r in rows]}

    async def run():
        results = await asyncio.gather(*(finished_mesh(tmp_path / "one.json", r, "A", workers, service, tool)
                                         for r in refs), return_exceptions=True)
        assert len(calls) == 1 and set(calls[0]) == {r["digest"] for r in refs[1:]}
        assert isinstance(results[2], HTTPException)
        for i in (0, 1, 3):
            assert results[i][1] == box
            assert (await finished_mesh(tmp_path / "two.json", refs[i], "A", None, None, None))[1] == box
        results[0][0].write_bytes(b"corrupted")
        assert not cached_mesh(tmp_path, version, "A")

    asyncio.run(run())

def test_model_preview_throttles_intermediate_features_but_always_exports_save(tmp_path, monkeypatch):
    from pathlib import Path
    import solidworks_live_preview as preview
    clock = [0]
    monkeypatch.setattr(preview, "monotonic", lambda: clock[0])
    events = []

    async def tool(client, name, **params):
        if name == "list_open_documents":
            return {"documents": [{"is_active": True, "title": "Part"}]}
        assert name == "export_stl"
        Path(params["input_data"]["file_path"]).write_bytes(bytes(80) + (1).to_bytes(4, "little") + bytes(50))
        return {}

    async def run():
        viewer = preview.LivePartPreview(tmp_path / "part.stl", tool, events.append)
        for t in (0, 1, 2, 3, 16, 32, 33):
            clock[0] = t
            await viewer.snapshot(None, {"export_stl": {}}, "create_cut_profile", str(t), "Part")
        await viewer.snapshot(None, {"export_stl": {}}, "save_file", "save", "Part")

    asyncio.run(run())
    assert [event["step"] for event in events] == ["0", "16", "save"]
