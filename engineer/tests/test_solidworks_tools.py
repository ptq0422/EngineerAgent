
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from starlette.exceptions import HTTPException

from engineering_tasks import digest
from solidworks_graph import compile_graph, group_native_calls
from solidworks_trace import SolidWorksTrace
from solidworks_tools import (active_document, apply_repair_proposal, concentric_profile_repair, execute_sequence, fetch_catalog,
                              inspect_checkpoint, inspect_saved_model, inspect_sharp_edges, intersecting_sketch_contours, modeling_operations, planning_tool_names,
                              rectangle_profile_repair, resume_info, reuse_principal_plane,
                              review_operations, rounding_edge_reference, search_catalog, stage_body_evidence, validate_sequence, verify_body_change)
from workflow_intent import workflow_intent
from solidworks_tools import SolidWorksSequence, SolidWorksToolQuery, normalize_plane_arguments, tool_definition, validate_arguments
from solidworks_tools import body_reference_arguments, guarded_targets, unique_native_output_paths
from solidworks_tools import is_intermediate_output, primary_solidworks_file, solidworks_output_paths


def card(name, argument=None):
    return SimpleNamespace(name=name, description=name, input_params={
        "type": "object", "properties": {argument: {"type": "string"}} if argument else {},
        "required": [argument] if argument else [], "additionalProperties": False,
    })


def call(step, tool, **arguments):
    return {"id": step, "tool": tool, "arguments": arguments}


class SolidWorksToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_final_verification_uses_flat_mcp_expectations(self):
        from solidworks_tools import read_saved_checks

        expected = {"bounding_box_mm": [264, 144, 38], "solid_body_count": 1, "length_tolerance_mm": 0.1}
        plan = dict(output_title="XS-842", operations=[call("verify", "verify_model", input_data=expected)])
        self.assertEqual({}, SolidWorksSequence(**plan).final_verification.explicit_inputs())
        for invalid in ({"input_data": expected}, {"bounding_box_mm": [264, 144]}, {"mate_count": -1},
                        {"relative_tolerance": -0.1}, {"volume": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                SolidWorksSequence(**plan, final_verification=invalid)
        verification = SolidWorksSequence(**plan, final_verification=expected).final_verification
        read = AsyncMock(return_value={"verdict": "pass"})
        await read_saved_checks(read, True, verification.explicit_inputs(), [])
        read.assert_awaited_once_with("verify_model", {"input_data": expected})

    def test_batch_circles_require_separate_center_coordinates(self):
        for name in ("create_extruded_profile", "create_cut_profile", "add_sketch_entities", "create_section_profiles"):
            with self.subTest(tool=name):
                tool = {"name": name, "schema": {"type": "object"}}
                circles = [{"tool": "add_circle", "params": {"center": [x, 60], "radius": r}}
                           for x, r in [(-59, 39), (52, 45)]]
                profile = {"entities": circles}
                inputs = {"sections": [profile]} if name == "create_section_profiles" else profile
                for i, circle in enumerate(circles):
                    with self.assertRaisesRegex(HTTPException, rf"entities\[{i}\].*center_x.*center_y"):
                        validate_arguments(tool, {"input_data": inputs})
                    params = circle["params"]
                    params["center_x"], params["center_y"] = params.pop("center")
                validate_arguments(tool, {"input_data": inputs})
                del circles[1]["params"]["center_y"]
                with self.assertRaisesRegex(HTTPException, "center_y"):
                    validate_arguments(tool, {"input_data": inputs})

    def test_shell_does_not_silently_ignore_an_unregistered_face_selector(self):
        catalog = {"create_shell": {"name": "create_shell", "schema": {"type": "object"}}}
        bad = call("shell", "create_shell", input_data={"thickness": 2.4, "face_points": [[0, 0, 0]]})
        with self.assertRaisesRegex(HTTPException, "face_points.*用 faces"):
            validate_sequence([bad], catalog)
        good = call("shell", "create_shell", input_data={"thickness": 2.4, "faces": [[0, 0, 0]]})
        self.assertEqual([], validate_sequence([good], catalog))

    def test_shell_probe_uses_measured_hole_diameter_and_distinguishes_missing_readings(self):
        from solidworks_requirement_acceptance import measured_acceptance
        from solidworks_shell_acceptance import evaluate_shell

        plan = {"openingZ": 0, "stations": [], "thicknessSamples": [], "thickness": 2.4,
                "openingSamples": [[0, 0]], "holeSearchRadius": 5, "holes": [{"id": "J1", "x": 10, "y": 0}]}
        plane = {"id": "base", "type": "plane", "normal": [0, 0, -1], "point_mm": [0, 0, 0]}
        hole = {"id": "hole", "type": "cylinder", "role": "hole", "axis": [0, 0, 1],
                "axis_point_mm": [10.1, 0, 20], "radius_mm": 11.5, "box_mm": [0, 0, 19, 20, 10, 22]}
        rays = {"SH.OPEN.1": [{"id": "base", "point_mm": [0, 0, 0]}]}
        readings = evaluate_shell(plan, [plane, hole], rays, {})
        self.assertFalse(readings["SH.OPEN"]["actual"])
        self.assertNotIn("J1.THROUGH", readings)
        self.assertEqual("failed", measured_acceptance({"specification": "24 mm"}, readings["J1.D"])["status"])
        self.assertEqual("passed", measured_acceptance(
            {"specification": "10", "comparison": {"unit": "mm", "tolerance": 0.2}}, readings["J1.X"])["status"])

    async def test_half_ellipse_trim_recipe_is_rejected_before_touching_the_model(self):
        operations = [
            call("part", "create_part"), call("sk3", "create_sketch", plane="Top"),
            call("el3", "add_ellipse", major_axis=170, minor_axis=56),
            call("ln3", "add_line", x1=-87, y1=0, x2=87, y2=0),
            call("trim3", "sketch_trim", point=[0, 28]),
            call("left3", "sketch_trim", point=[-86, 0]),
            call("right3", "sketch_trim", point=[86, 0]),
            call("exit3", "exit_sketch"),
        ]
        catalog = {name: {"name": name, "schema": {"type": "object"}} for name in
                   {*(row["tool"] for row in operations), "add_equation_curve"}}
        with self.assertRaisesRegex(HTTPException, r"trim3.*add_equation_curve"):
            validate_sequence(operations, catalog)
        # A previously queued plan is checked before the executor opens a native session.
        service, tool, phase = AsyncMock(), AsyncMock(), AsyncMock()
        plan = {"operations": operations}
        update = Mock()
        with self.assertRaisesRegex(HTTPException, r"trim3.*add_equation_curve"):
            await execute_sequence(plan, Path("unused.json"), service, tool, phase, on_node=update)
        service.assert_not_called()
        tool.assert_not_called()
        update.assert_called_once()
        self.assertEqual(("trim3", "failed"), update.call_args.args[:2])
        repaired = operations[:2] + [
            call("el3", "add_equation_curve", x_expression="85*cos(t)", y_expression="-28*sin(t)",
                 range_start=0, range_end="pi"),
            call("ln3", "add_line", x1=-85, y1=0, x2=85, y2=0),
        ] + operations[-1:]
        self.assertEqual([], validate_sequence(repaired, catalog))
        self.assertEqual([], validate_sequence(operations[:5] + operations[-1:], catalog))

    def test_plan_validates_known_fields_with_nested_result_references(self):
        catalog = {
            "list_components": {"name": "list_components", "schema": {"type": "object"}},
            "set_component_states": {"name": "set_component_states", "schema": {
                "type": "object", "required": ["input_data"],
                "properties": {"input_data": {"$ref": "#/$defs/Input"}},
                "$defs": {"Input": {
                    "type": "object", "required": ["components"],
                    "properties": {"components": {"type": "array", "items": {
                        "type": "object", "required": ["component"],
                        "properties": {"component": {"type": "string"}, "fixed": {"type": "boolean"}},
                    }}},
                }},
            }},
        }
        item = {"component": {"$result": "parts#/instances/0/name"}, "fixed": True}
        for field, fixed, error in [("states", True, "components"), ("components", "true", "boolean"),
                                    ("components", True, None)]:
            with self.subTest(field=field, fixed=fixed):
                operations = [call("parts", "list_components"), call(
                    "fixKeys", "set_component_states", input_data={field: [{**item, "fixed": fixed}]},
                )]
                if error:
                    with self.assertRaisesRegex(HTTPException, error):
                        validate_sequence(operations, catalog)
                else:
                    validate_sequence(operations, catalog)

    async def test_delivery_acceptance_only_runs_after_final_stage_and_is_advisory(self):
        from PIL import Image

        from engineering_runtime import solidworks_completion_text
        from solidworks_snapshot import model_snapshot_path
        from solidworks_tools import review_saved_parts

        for stage, verification in [
            (1, None),
            (2, {"status": "success", "verdict": "pass"}),
            (2, {"status": "success", "verdict": "fail"}),
            (2, RuntimeError("测量通道中断")),
        ]:
            with self.subTest(stage=stage, verification=verification), TemporaryDirectory() as directory:
                output = Path(directory) / "part.sldprt"
                active = "Part1"
                verify_calls = []
                closed = []
                copies = []
                snapshots = []
                client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                    SimpleNamespace(name=name, description=name, input_params={})
                    for name in ("create_part", "save_file", "list_open_documents", "verify_model", "open_model", "export_image")
                ] + [SimpleNamespace(name="close_model", description="close_model", input_params={
                    "properties": {"input_data": {"properties": {"file_path": {"type": "string"}}}},
                })]))

                @asynccontextmanager
                async def service(_):
                    yield client

                async def tool(_, name, **kwargs):
                    nonlocal active
                    if name == "list_open_documents":
                        return {"documents": [{"path": active, "is_active": True}]}
                    if name == "save_file":
                        active = kwargs["input_data"]["file_path"]
                        Path(active).write_bytes(b"model")
                        return {"status": "success", "file_path": active}
                    if name == "open_model":
                        active = kwargs["input_data"]["file_path"]
                        self.assertTrue(kwargs["input_data"]["read_only"])
                        self.assertNotEqual(output, Path(active))
                        self.assertEqual(output.read_bytes(), Path(active).read_bytes())
                        copies.append(Path(active))
                        return {"status": "success"}
                    if name == "export_image":
                        self.assertEqual(copies[-1], Path(active))
                        snapshots.append(Path(kwargs["input_data"]["file_path"]))
                        Image.new("RGB", (32, 24)).save(snapshots[-1])
                        return {"status": "success"}
                    if name == "verify_model":
                        self.assertTrue(output.is_file())
                        self.assertTrue(closed)
                        self.assertEqual(copies[-1], Path(active))
                        verify_calls.append(kwargs["input_data"])
                        if isinstance(verification, Exception):
                            raise verification
                        return verification
                    if name == "close_model":
                        self.assertTrue(output.is_file())
                        if kwargs["input_data"] == {"save": False}:
                            self.assertEqual(copies[-1], Path(active))
                            active = str(output)
                            return {"status": "success"}
                        self.assertEqual({"file_path": str(output)}, kwargs["input_data"])
                        closed.append(str(output))
                        return {"status": "success", "window": "closed"}
                    return {"status": "success"}

                plan = {
                    "operations": [
                        call("build", "create_part"),
                        call("save", "save_file", input_data={"file_path": {"$output": output.name}}),
                    ],
                    "outputFolder": directory,
                    "outputNames": [output.name],
                    "deliveryProgress": {"titles": ["零件", "交付"], "current": stage},
                    "finalVerification": {"solid_body_count": 1},
                }
                phase = AsyncMock()
                report = Path(directory) / "task.json"
                result = await execute_sequence(plan, report, service, tool, phase)
                self.assertEqual([str(output)], result["files"])
                self.assertFalse(copies)
                self.assertFalse(verify_calls)
                phase.assert_not_awaited()
                self.assertEqual([str(output)], closed)
                self.assertEqual([{"file_path": str(output), "window": "closed"}], result["closedPartWindows"])
                result.update(await review_saved_parts(result, report, service, tool))
                self.assertEqual(1, len(copies))
                self.assertEqual(1, len(snapshots))
                self.assertFalse(snapshots[0].exists())
                self.assertEqual({str(output): digest(output)}, result["modelSnapshots"])
                self.assertTrue(model_snapshot_path(report, digest(output)).is_file())
                self.assertTrue(all(not copy.exists() for copy in copies))
                message = solidworks_completion_text({"plan": plan, "result": result})
                if stage == 1:
                    self.assertEqual([], verify_calls)
                    self.assertNotIn("modelChecks", result)
                    self.assertNotIn("验收结果", message)
                    phase.assert_not_awaited()
                else:
                    self.assertEqual([{"solid_body_count": 1}], verify_calls)
                    expectation = "inconclusive" if isinstance(verification, Exception) else verification["verdict"]
                    evidence = result["modelChecks"][0]
                    self.assertEqual(expectation, evidence["result"]["verdict"])
                    self.assertEqual({"path": str(output), "digest": digest(output), "method": "saved_copy"},
                                     evidence["evidence"])
                    self.assertIn({"inconclusive": "未确认", "fail": "未通过", "pass": "测量已完成"}[expectation], message)

    def test_default_assembly_delivery(self):
        from solidworks_tools import default_assembly_drawing

        catalog = {"generate_drawing_package": {}}
        target = {"$output": "最终总装.SLDASM"}
        saved = [{"id": "finish", "tool": "save_assembly", "arguments": {"input_data": {"file_path": target}}}]
        plan = default_assembly_drawing(saved, catalog, "需要装配图")
        self.assertEqual(plan[-1]["arguments"]["input_data"], {"model_path": target, "write_model_properties": False})
        self.assertEqual(compile_graph(plan)[1][plan[-1]["id"]], ["finish"])
        self.assertEqual(default_assembly_drawing(plan, catalog, "需要装配图"), plan)
        self.assertEqual(default_assembly_drawing(saved, catalog, "建模"), saved)
        self.assertEqual(default_assembly_drawing(saved, catalog, "只要模型，不用出图"), saved)
        self.assertEqual(default_assembly_drawing(saved, catalog, "需要装配图", {"titles": ["A", "B"], "current": 1}), saved)

    async def test_snapshot_write_failure_keeps_previous_verified_snapshot(self):
        from solidworks_tools import save_partial_progress
        with TemporaryDirectory() as folder:
            artifact = Path(folder) / "result.json"
            snapshots = artifact.with_suffix(".resume")
            snapshots.mkdir()
            latest = snapshots / "latest.json"
            latest.write_text("previous")
            repairs = []
            source = "C:/Models/workpiece.sldprt"
            invoke = AsyncMock(side_effect=HTTPException(502, "No copy was written at scratch.sldprt"))
            inspect = AsyncMock(return_value=source)
            args = (artifact, [call("prior", "create_part")], 1, {}, {}, repairs, invoke, inspect, source)
            self.assertFalse(await save_partial_progress(*args))
            self.assertEqual("previous", latest.read_text())
            self.assertEqual("prior", repairs[0]["step"])
            inspect.side_effect = [source, "C:/Models/other.sldprt"]
            with self.assertRaises(HTTPException):
                await save_partial_progress(*args)

    def test_preflight_rejects_known_reducer_failure_inputs(self):
        pressure = call("pressure", "set_equation", input_data={"name": "PressureAngle", "expression": "20deg"})
        blank = call("blank", "create_sketch", input_data={"plane": "Front"})
        exit_step = call("closed", "exit_sketch")
        mapping = call("map", "transform_points", input_data={"source": "part", "target": "sketch",
                       "sketch": {"$result": "closed#/sketch/name"}, "points_mm": [[0, 0, 0]]})
        ball = call("ball", "create_revolve", input_data={"merge_result": False})
        pattern = call("copy", "pattern_circular", input_data={"features": [{"$result": "ball#/revolve/name"}]})
        macro = call("macro", "execute_macro", input_data={"vba_source": 'name = "负Y端盖"'})
        cases = [
            ([pressure], "", "PressureAngle_deg"),
            ([blank, exit_step, mapping], "", "空草图"),
            ([ball, pattern], "", "move_copy_body"),
            ([macro], "VBA source mode: off.", "未声明允许"),
            ([macro], "VBA source mode: restricted.", "Windows-1252"),
        ]
        for operations, description, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex(HTTPException, error):
                catalog = {op["tool"]: {"name": op["tool"], "schema": {}, "description": description}
                           for op in operations}
                validate_sequence(operations, catalog)

    def test_empty_solid_queries_explain_upstream_before_cut(self):
        with self.assertRaisesRegex(HTTPException, "没有可加工的实体"):
            guarded_targets({}, "create_cut_profile", {})
        report = {"body_report": {"count": 0, "bodies": []}}
        with self.assertRaisesRegex(HTTPException, "upperBodies 实测到 0 个实体"):
            body_reference_arguments({"bodies": [{"$result": "upperBodies#/body_report/bodies/0/name"}]},
                                     [call("upperBodies", "inspect_model_state")], {"upperBodies": report})

    def test_batch_fillet_rejects_reference_to_face_id_before_execution(self):
        rows = [call("faces", "list_faces"), call("round", "apply_fillets", input_data={
            "groups": [{"radius": 2.5, "edge_names": [{"$result": "faces#/faces/0/id"}]}],
        })]
        catalog = {row["tool"]: {"name": row["tool"], "schema": {}} for row in rows}
        with self.assertRaisesRegex(HTTPException, "不能直接使用拓扑 ID"):
            validate_sequence(rows, catalog)

    def test_native_copy_uses_unique_title_across_workspaces(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "上壳.SLDPRT"
            outputs = {path.name: path}
            mapping = unique_native_output_paths(outputs, [{"path": "C:/previous/上壳.SLDPRT"}])
            self.assertNotEqual(path, mapping[path.name])
            self.assertEqual(path.parent, mapping[path.name].parent)
            self.assertEqual(path.suffix, mapping[path.name].suffix)

    def test_batch_only_independent_sketch_entities_and_rays(self):
        catalog = {"add_sketch_entities": {}, "list_ray_hits_batch": {}}
        rows = [call("sk", "create_sketch", input_data={"plane": "Front"}),
                *[call(f"d{i}", "add_line", input_data={"x1": i, "y1": 0, "x2": i+1, "y2": 0})
                  for i in range(12)], call("end", "exit_sketch"),
                *[call(f"ray{i}", "list_ray_hits", input_data={"origin": [0, i, 0], "direction": [1, 0, 0]})
                  for i in range(4)]]
        grouped = group_native_calls(rows, catalog)
        self.assertEqual(["create_sketch", "add_sketch_entities", "exit_sketch", "list_ray_hits_batch"],
                         [row["tool"] for row in grouped])
        self.assertEqual(12, len(grouped[1]["arguments"]["input_data"]["entities"]))
        rows.append(dict(call("check", "inspect", point={"$result":"ray1#/hits/0"}), depends_on=["d2"]))
        grouped, graph = compile_graph(group_native_calls(rows, catalog))
        self.assertEqual(["d2", "ray1"], graph["check"])
        self.assertEqual("add_line", next(r["tool"] for r in grouped if r["id"] == "d2"))

    def test_transform_conditions_checked_even_with_result_references(self):
        catalog = {name: {"name": name, "schema": {}} for name in ("create_sketch", "transform_points")}
        args = {"source": "part", "target": "sketch", "points_mm": [[0, 0, -11]]}
        rows = [call("jack_sk", "create_sketch", input_data={"plane": "Top"}),
                call("jack_xz", "transform_points", input_data=args)]
        with self.assertRaises(HTTPException) as error:
            validate_sequence(rows, catalog)
        self.assertIn("jack_sk#/sketch/name", error.exception.detail)
        args["sketch"] = {"$result": "jack_sk#/sketch/name"}
        validate_sequence(rows, catalog)
        args["source"] = "assembly"
        with self.assertRaises(HTTPException) as error:
            validate_sequence(rows, catalog)
        self.assertIn("component", error.exception.detail)

    def test_suspended_native_tool_rejected_before_dispatch(self):
        name = "create_boundary_surface"
        row = {"name": name, "description": "Surface", "schema": {}, "blocked": True,
               "verification": "当前阶段原生调用已失败 2 次，暂停使用。"}
        self.assertEqual(row["verification"], tool_definition(row)["verification"])
        with self.assertRaises(HTTPException) as error:
            validate_sequence([{"id": "trial", "tool": name, "arguments": {}}], {name: row})
        self.assertIn("暂停使用", error.exception.detail)

    async def test_executor_waits_ten_minutes_for_modeling_and_inventory(self):
        with TemporaryDirectory() as folder:
            active = None
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                card("create_assembly"), card("list_bodies"), card("list_features"),
            ]))

            @asynccontextmanager
            async def service(_):
                yield client

            observed = {}

            async def tool(_, name, **arguments):
                nonlocal active
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}] if active else []}
                if name == "create_assembly":
                    active = "Assembly1"
                observed[name] = arguments["wait_seconds"]
                return {"status": "success"}

            plan = {"operations": [call("assembly", "create_assembly"), call("layout", "list_bodies"),
                                    call("features", "list_features")], "outputFolder": folder, "outputNames": []}
            await execute_sequence(plan, Path(folder) / "report.json", service, tool, AsyncMock())
            self.assertEqual({"create_assembly": 600, "list_bodies": 600, "list_features": 600}, observed)

    async def test_batch_circles_uses_activation_path_and_unsaved_title(self):
        with TemporaryDirectory() as folder:
            title = "Part1.sldprt"
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                card("open_model", "file_path"), card("create_part"), card("activate_document", "title_or_path"),
                card("add_circles", "document"),
            ]))

            @asynccontextmanager
            async def service(_):
                yield client

            for path in (str(Path(folder) / title), ""):
                with self.subTest(path=path):
                    identity = path or title
                    start = call("open_u", "open_model", file_path=path) if path else call("open_u", "create_part")
                    circles = call("cir_u", "add_circles", document={"$result": "active_u#/data/activated"})
                    plan = {"operations": [start, call("active_u", "activate_document", title_or_path=identity), circles],
                            "outputFolder": folder, "outputNames": []}
                    seen = []

                    async def tool(_, name, **arguments):
                        if name == "list_open_documents":
                            return {"documents": [{"title": title, "path": path, "is_active": True}]}
                        if name == "activate_document":
                            return {"status": "success", "data": {"activated": title, "path": path, "verified": True}}
                        if name == "add_circles":
                            seen.append(arguments["document"])
                        return {"status": "success"}

                    await execute_sequence(plan, Path(folder) / "report.json", service, tool, AsyncMock())
                    self.assertEqual([identity], seen)

    async def test_inspect_saved_model_opens_exact_read_only_path_and_restores_focus(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "gear.sldprt"
            source.write_bytes(b"saved geometry")
            previous = str(Path(folder) / "other.sldprt")
            active = previous
            calls = []

            @asynccontextmanager
            async def service(_):
                yield None

            async def tool(_, name, **kwargs):
                nonlocal active
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]}
                calls.append(name)
                if name == "open_model":
                    self.assertEqual({"file_path": str(source), "read_only": True}, kwargs["input_data"])
                    active = str(source)
                    return {"status": "success", "model": {"path": active, "was_open": False}}
                if name == "list_features":
                    self.assertEqual(str(source), active)
                    return {"status": "success", "features": [{"name": "Keyway"}]}
                if name == "close_model":
                    self.assertEqual({"save": False}, kwargs["input_data"])
                    active = previous
                    return {"status": "success"}
                self.fail(f"Unexpected tool: {name}")

            result = await inspect_saved_model({"path": str(source), "digest": digest(source)}, service, tool)
            self.assertEqual([{"name": "Keyway"}], result["features"])
            self.assertEqual(["open_model", "list_features", "close_model"], calls)
            self.assertEqual(previous, active)

    async def test_active_document_rejects_ambiguous_response(self):
        old = {"title": "FrontShell.SLDPRT", "path": r"C:\old\FrontShell.SLDPRT", "is_active": True}
        new = {"title": "FrontShell.SLDPRT", "path": r"C:\new\FrontShell.SLDPRT", "is_active": True}
        tool = AsyncMock(return_value={"documents": [old, new]})
        with self.assertRaisesRegex(HTTPException, "多条活动文档记录"):
            await active_document(None, tool)
        old["is_active"] = False
        self.assertEqual(new["path"], await active_document(None, tool))

    async def test_confirmed_save_recovers_focus_by_full_path_without_rewriting(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "FrontShell.sldprt"
            unrelated = root / "old" / target.name
            active = None
            writes = []
            activated = []
            save_schema = {"type": "object", "properties": {"input_data": {
                "type": "object", "properties": {"file_path": {}, "expected_document": {}},
            }}}
            catalog = [card("create_part"), card("list_features"), card("activate_document", "input_data"),
                       SimpleNamespace(name="save_file", description="", input_params=save_schema)]
            catalog[2].input_params["properties"]["input_data"]["type"] = "object"

            @asynccontextmanager
            async def service(_):
                yield SimpleNamespace(list_tools=AsyncMock(return_value=catalog))

            async def tool(_, name, **kwargs):
                nonlocal active
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}] if active else []}
                if name == "create_part":
                    active = "零件5"
                if name == "save_file":
                    inputs = kwargs["input_data"]
                    self.assertEqual("零件5", inputs["expected_document"])
                    writes.append(inputs["file_path"])
                    target.write_bytes(b"saved")
                    active = str(unrelated)
                    return {"status": "success", "data": {
                        "source_document": "零件5", "saved_document_path": str(target),
                    }}
                if name == "activate_document":
                    active = kwargs["input_data"]["title_or_path"]
                    activated.append(active)
                if name == "list_features":
                    self.assertEqual(str(target), active)
                return {"status": "success"}

            plan = {"operations": [
                call("part", "create_part"), call("save", "save_file", input_data={"file_path": {"$output": target.name}}),
                call("inspect", "list_features"),
            ], "outputFolder": folder, "outputNames": [target.name]}
            result = await execute_sequence(plan, root / "report.json", service, tool, AsyncMock())
            self.assertEqual([str(target)], writes)
            self.assertEqual([str(target)], activated)
            self.assertEqual(3, result["stepCount"])

    async def test_revolve_failure_after_save_repairs_current_and_pending_nodes_together(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "part.sldprt"
            artifact = Path(folder) / "report.json"
            active = None
            native_calls = []
            operations = [
                call("part", "create_part"),
                call("save", "save_file", file_path={"$output": output.name}),
                call("revolve", "create_revolve", axis_entity="Centerline_1"),
                call("next", "get_model_info"),
            ]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                card("create_part"), card("save_file", "file_path"),
                card("create_revolve", "axis_entity"), card("get_model_info"), card("list_features"),
            ]))

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **arguments):
                nonlocal active
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]} if active else {"documents": []}
                native_calls.append(name)
                if name == "create_part":
                    active = "Part"
                elif name == "save_file":
                    output.write_bytes(b"existing geometry")
                    active = str(output)
                elif name == "create_revolve" and arguments["axis_entity"] == "Centerline_1":
                    raise HTTPException(502, "Centerline_1 is neither a sketch line's id nor a reference axis")
                return {"status": "success"}

            async def repair(context):
                self.assertEqual("live", context["recoveryMode"])
                self.assertEqual("revolve", context["step"])
                self.assertEqual(operations, context["_task"]["operations"])
                self.assertEqual({"part", "save"}, set(context["_results"]))
                return {"reason": "根据已核实的模型轴修订旋转，随后查询特征。",
                        "edits": [
                            {"node": "revolve", "operation": {"arguments": {"axis_entity": "Axis1"}}},
                            {"node": "next", "operation": {"tool": "list_features", "arguments": {}}},
                        ]}

            suggest = AsyncMock(side_effect=repair)
            plan = {"operations": operations, "outputFolder": folder, "outputNames": [output.name]}
            await execute_sequence(plan, artifact, service, tool, AsyncMock(), suggest)

            suggest.assert_awaited_once()
            self.assertEqual(["create_part", "save_file", "create_revolve", "create_revolve", "list_features"], native_calls)
            self.assertEqual(b"existing geometry", output.read_bytes())
            report = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual("list_features", report["steps"][-1]["tool"])

    async def test_extrusion_preflight_rejection_can_insert_repair_nodes(self):
        with TemporaryDirectory() as folder:
            active = None
            executed = []
            plan = {"operations": [call("part", "create_part"), call("b1x", "create_extrusion", sketch_name="Original"),
                                   call("check", "get_model_info")],
                    "taskGraph": {"part": [], "b1x": ["part"], "check": ["b1x"]},
                    "outputFolder": folder, "outputNames": []}
            batch_sketch = card("add_sketch_entities", "input_data")
            batch_sketch.input_params["properties"]["input_data"] = {
                "type": "object", "properties": {"entities": {"type": "array"}}, "required": ["entities"],
            }
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                card("create_part"), card("create_extrusion", "sketch_name"),
                card("create_sketch", "plane"), batch_sketch,
                card("exit_sketch"), card("get_model_info"),
            ]))

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **arguments):
                nonlocal active
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]} if active else {"documents": []}
                executed.append(name)
                if name == "create_part":
                    active = "Part"
                if name == "create_extrusion" and arguments["sketch_name"] == "Original":
                    raise HTTPException(502, "Extrusion sketch 'Original' failed BossExtrude CheckFeatureUse (16): double nesting.")
                if name == "exit_sketch":
                    return {"status": "success", "name": "Repaired"}
                return {"status": "success"}

            async def repair(context):
                self.assertEqual("live", context["recoveryMode"])
                return {"reason": "将复杂轮廓分开", "edits": [
                    {"node": "b1x", "insert_before": [call("ring", "create_sketch", plane="Front Plane"),
                                                      call("profile", "add_sketch_entities", input_data={"entities": [
                                                          {"tool": "add_circle", "params": {
                                                              "center_x": 0, "center_y": 0, "radius": 5}},
                                                      ]}),
                                                      call("closed", "exit_sketch")],
                     "operation": {"arguments": {"sketch_name": {"$result": "closed#/name"}}}},
                ]}

            events = []
            await execute_sequence(plan, Path(folder) / "report.json", service, tool, AsyncMock(), repair,
                                   on_node=lambda *event: events.append(event))
            self.assertEqual(["create_part", "create_extrusion", "create_sketch", "add_sketch_entities", "exit_sketch",
                              "create_extrusion", "get_model_info"], executed)
            detail = next(detail for _, status, detail in events if status == "replanned")
            self.assertEqual(["part", "ring", "profile", "closed", "b1x", "check"],
                             [row["id"] for row in detail["operations"]])
            self.assertEqual(["part", "closed"], detail["taskGraph"]["b1x"])

    def test_task_trace_pages_mcp_replies_and_native_logs(self):
        with TemporaryDirectory() as directory:
            trace = SolidWorksTrace(Path(directory))
            session = trace.new_session()
            session.write_text("startup\n", encoding="utf-8")
            trace.step = "controlSolid"
            with trace.call(session, "create_extrusion", {"depth": 3.5}) as response:
                with session.open("a", encoding="utf-8") as logfile:
                    logfile.write("COM 草图相交\n")
                response["reply"] = {"error": "草图轮廓相交"}
            trace.step = "save"
            with trace.call(session, "save_file", {}):
                pass
            page = trace.read("mcp", node="controlSolid", limit=59)
            chunks = [page["text"]]
            while page["next_offset"] is not None:
                page = trace.read("mcp", node="controlSolid", offset=page["next_offset"], limit=59)
                chunks.append(page["text"])
            calls = [json.loads(line) for line in "".join(chunks).splitlines()]
            self.assertEqual({"error": "草图轮廓相交"}, calls[1]["reply"])
            self.assertEqual({"depth": 3.5}, calls[0]["arguments"])
            self.assertIn("COM 草图相交", trace.read("com", node="controlSolid")["text"])
            self.assertFalse(trace.read("com", node="save")["available"])
            self.assertIn("startup", trace.read("com", session=session.stem)["text"])

    def test_legacy_plane_arguments_and_dag_result_dependency(self):
        plane = call("plane", "create_reference_plane", input_data={"plane": "Right", "offset_distance": -30.5})
        sketch = {**call("sketch", "create_sketch", plane={"$result": "plane#/plane/name"}), "depends_on": []}
        ordered, edges = compile_graph([sketch, {**plane, "depends_on": []}])
        self.assertEqual(["plane", "sketch"], [node["id"] for node in ordered])
        self.assertEqual(["plane"], edges["sketch"])
        self.assertEqual({"input_data": {"reference": "Right", "offset": -30.5}},
                         normalize_plane_arguments(plane["tool"], plane["arguments"]))
        with self.assertRaisesRegex(HTTPException, "循环依赖"):
            compile_graph([sketch, {**plane, "depends_on": ["sketch"]}])
    def test_loft_preflight_rejects_same_plane_and_bad_sketch_reference(self):
        names = ("create_sketch", "exit_sketch", "create_reference_plane", "create_loft")
        catalog = {name: {"name": name, "schema": {}} for name in names}
        operations = [
            call("bottom", "create_sketch", plane="Front", sketch_name="Bottom"),
            call("exit_bottom", "exit_sketch"),
            call("offset", "create_reference_plane", reference="Front", offset=20),
            call("middle", "create_sketch", plane="XY", sketch_name="Middle"),
            call("exit_middle", "exit_sketch"),
            call("loft", "create_loft", profiles=["Bottom", "Middle"]),
        ]
        with self.assertRaisesRegex(HTTPException, "同一草图基准面"):
            validate_sequence(operations, catalog)
        operations[3]["arguments"]["plane"] = {"$result": "offset#/plane/name"}
        profiles = operations[-1]["arguments"]["profiles"]
        profiles[:] = [{"$result": "exit_bottom#/sketch/name"}, {"$result": "exit_middle#/name"}]
        with self.assertRaisesRegex(HTTPException, "exit_middle#/sketch/name"):
            validate_sequence(operations, catalog)
        profiles[1] = {"$result": "exit_middle#/sketch/name"}
        self.assertEqual([], validate_sequence(operations, catalog))

    def test_list_edges_preflight_requires_a_face_id_or_body(self):
        names = ("list_faces", "list_edges", "list_ray_hits")
        catalog = {name: {"name": name, "schema": {}} for name in names}
        for face in ("face_mm:-46,NaN,23", "E1", {"$result": "faces#/faces/0"}):
            with self.subTest(face=face), self.assertRaisesRegex(HTTPException, "face"):
                validate_sequence([call("faces", "list_faces"), call("edges", "list_edges", face=face)], catalog)
        with self.assertRaisesRegex(HTTPException, "只能填写其中一项"):
            validate_sequence([call("edges", "list_edges", face="F1", body="Main")], catalog)
        self.assertEqual([], validate_sequence([
            call("faces", "list_faces"), call("edges", "list_edges", face={"$result": "faces#/faces/0/id"}),
        ], catalog))

    def test_loft_preflight_identifies_spline_contact_inside_a_closing_line(self):
        names = ("create_sketch", "add_spline", "add_line", "exit_sketch", "create_reference_plane", "create_loft")
        catalog = {name: {"name": name, "schema": {}} for name in names}
        points = [{"x": -76.45, "y": -50.95}, {"x": -60, "y": -50.95},
                  {"x": -40, "y": 0}, {"x": -60, "y": 50.95}, {"x": -76.45, "y": 50.95}]
        line = call("bottom_close", "add_line", start_x=-76.45, start_y=-50.95, end_x=76.45, end_y=-50.95)
        operations = [
            call("bottom", "create_sketch", plane="Front", sketch_name="Bottom"),
            call("left_side", "add_spline", points=points), line,
            call("bottom_exit", "exit_sketch"),
            call("offset", "create_reference_plane", reference="Front", offset=20),
            call("upper", "create_sketch", plane={"$result": "offset#/plane/name"}, sketch_name="Upper"),
            call("upper_exit", "exit_sketch"),
            call("loft", "create_loft", profiles=[{"$result": "bottom_exit#/sketch/name"}, "Upper"]),
        ]
        with self.assertRaisesRegex(HTTPException, r"bottom_exit.*left_side.*-60, -50\.95.*bottom_close"):
            validate_sequence(operations, catalog)
        points[1]["y"] += 1
        self.assertEqual([], validate_sequence(operations, catalog))
        points[1]["y"] -= 1
        line["arguments"]["construction"] = True
        self.assertEqual([], validate_sequence(operations, catalog))

    def test_new_loft_plans_prepare_natural_ends_without_changing_saved_or_explicit_splines(self):
        names = ("create_sketch", "add_spline", "add_line", "exit_sketch", "create_loft")
        catalog = {name: {"name": name, "schema": {}} for name in names}
        catalog["add_spline"]["schema"] = {
            "properties": {"input_data": {"$ref": "#/$defs/AddSplineInput"}},
            "$defs": {"AddSplineInput": {"properties": {"natural_ends": {"type": "boolean"}}}},
        }
        points = [{"x": 0, "y": 0}, {"x": -5, "y": 10}, {"x": 0, "y": 20}]
        operations = []
        for index, plane in enumerate(("Front", "Offset1", "Offset2")):
            ops = [
                call(f"s{index}", "create_sketch", plane=plane, sketch_name=f"Section{index}"),
                call(f"curve{index}", "add_spline", input_data={"points": points}),
                call(f"line{index}", "add_line", x1=0, y1=0, x2=0, y2=20),
                call(f"e{index}", "exit_sketch"),
            ]
            operations.extend(ops)
        operations[5]["arguments"]["input_data"]["natural_ends"] = False
        operations.append(call("loft", "create_loft", profiles=[{"$result": "e0#/sketch/name"}, "Section1", "Section2"]))

        validate_sequence(operations, catalog, legacy_result_prefix=4)
        self.assertNotIn("natural_ends", operations[9]["arguments"]["input_data"])
        validate_sequence(operations, catalog, legacy_result_prefix=4, prepare_loft_splines=True)
        self.assertNotIn("natural_ends", operations[1]["arguments"]["input_data"])
        self.assertIs(operations[5]["arguments"]["input_data"]["natural_ends"], False)
        self.assertEqual({"points": points, "natural_ends": True}, operations[9]["arguments"]["input_data"])

    async def test_scoped_edge_query_resolves_only_a_unique_face_in_current_document(self):
        point = [-46, 22, 23]
        for mode in ("unique", "ambiguous", "boundary", "miss", "reconnect"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                rays, edge_calls = [], []
                schemas = {
                    "list_ray_hits": {"type": "object"},
                    "list_edges": {"properties": {"face": {"type": "string", "pattern": r"^F[1-9]\d*$"}}},
                }
                cards = [SimpleNamespace(name=name, description=name, input_params={
                    "properties": {"input_data": schema},
                }) for name, schema in schemas.items()]
                connections = []

                @asynccontextmanager
                async def service(_):
                    client = SimpleNamespace(list_tools=AsyncMock(return_value=cards), number=len(connections))
                    connections.append(client)
                    yield client

                async def tool(client, name, **args):
                    if name == "list_open_documents":
                        return {"documents": [{"title": "Part", "is_active": True}]}
                    if name == "list_ray_hits":
                        rays.append(args["input_data"]["direction"])
                        rows = [{"id": "F5", "on": "face", "point_mm": [10, 22, 23]}]
                        if mode == "ambiguous" and len(rays) == 2:
                            rows.append({"id": "F7", "on": "face", "point_mm": point})
                        elif mode != "miss":
                            rows.append({"id": "F3" if not client.number else "F4",
                                         "on": "edge" if mode == "boundary" else "face", "point_mm": point})
                        return {"hits": rows}
                    edge_calls.append(args["input_data"])
                    if not client.number and mode == "reconnect":
                        raise ConnectionResetError("Connection reset")
                    return {"edges": [{"id": "E2"}], "edge_ids": ["E2"]}

                operations = [call("rim", "list_edges", input_data={"face": "face_mm:-46,22,23", "curve": "circle"})]
                plan = {"operations": operations, "outputFolder": folder, "outputNames": [], "expectedDocument": "Part"}
                artifact = Path(folder) / "report.json"
                with patch("solidworks_tools.asyncio.sleep", new_callable=AsyncMock):
                    if mode in ("unique", "reconnect"):
                        result = await execute_sequence(plan, artifact, service, tool, AsyncMock())
                        expected = [{"face": "F3", "curve": "circle"}]
                        if mode == "reconnect":
                            expected.append({"face": "F4", "curve": "circle"})
                        self.assertEqual(expected, edge_calls)
                        self.assertEqual(3 * len(expected), len(rays))
                        self.assertEqual("rim", result["repairs"][0]["step"])
                    else:
                        message = {"ambiguous": "多个面", "boundary": "面边界", "miss": "未命中任何面"}[mode]
                        with self.assertRaisesRegex(HTTPException, message):
                            await execute_sequence(plan, artifact, service, tool, AsyncMock())
                        self.assertEqual([], edge_calls)

    async def test_first_loft_failure_preserves_completed_sketches(self):
        names = ("create_part", "create_sketch", "exit_sketch", "create_loft", "save_as")
        cards = [SimpleNamespace(name=name, description=name, input_params={"type": "object"}) for name in names]
        client = SimpleNamespace(list_tools=AsyncMock(return_value=cards))
        calls = []

        @asynccontextmanager
        async def service(_):
            yield client

        async def tool(_, name, **params):
            if name == "list_open_documents":
                return {"documents": [{"is_active": True, "title": "Part"}]}
            calls.append(name)
            if name == "save_as":
                Path(params["input_data"]["file_path"]).write_bytes(b"verified sketch prefix")
            if name == "create_loft":
                raise HTTPException(502, "SolidWorks rejected the solid loft")
            return {"status": "success"}

        operations = [call("part", "create_part"), call("sketch", "create_sketch"), call("exit", "exit_sketch"),
                      call("loft", "create_loft")]
        with TemporaryDirectory() as directory:
            artifact = Path(directory) / "result.json"
            plan = {"operations": operations, "outputFolder": directory, "outputNames": []}
            repair = AsyncMock(return_value={"unable": "当前无法确认放样是否写入模型。"})
            with self.assertRaisesRegex(HTTPException, "当前无法确认放样是否写入模型"):
                await execute_sequence(plan, artifact, service, tool, AsyncMock(), repair)
            repair.assert_awaited_once()
            self.assertEqual("diagnosis", repair.await_args.args[0]["recoveryMode"])
            self.assertEqual(3, resume_info(plan, artifact)["completed"])
            self.assertEqual(["create_part", "create_sketch", "exit_sketch", "save_as", "create_loft"], calls)

    async def test_guided_loft_preserves_already_executed_guide(self):
        names = ("create_part", "open_model", "close_model", "create_sketch",
                 "add_line", "exit_sketch", "create_loft", "save_as")
        client = SimpleNamespace(list_tools=AsyncMock(return_value=[card(name) for name in names]))
        document = "Part"
        guide_ends = []
        created = []

        @asynccontextmanager
        async def service(_):
            yield client

        async def tool(_, name, **params):
            nonlocal document
            inputs = params.get("input_data", {})
            if name == "list_open_documents":
                return {"documents": [{"is_active": True, "path": document, "title": document}]}
            if name == "create_part":
                created.append(document)
            if name == "open_model":
                document = inputs["file_path"]
            if name == "save_as":
                Path(inputs["file_path"]).write_bytes(b"verified part")
            if name == "add_line":
                guide_ends.append(inputs["x2"])
            if name == "exit_sketch":
                return {"status": "success", "sketch": {"name": "Guide"}}
            if name == "create_loft" and guide_ends[-1] == 5:
                raise HTTPException(502, "Guide cannot intersect the last profile")
            return {"status": "success"}

        def operation(step, name, **inputs):
            return call(step, name, input_data=inputs)

        operations = [call("part", "create_part"), operation("sketch", "create_sketch", plane="Right", sketch_name="Guide"),
                      operation("line", "add_line", x1=0, y1=0, x2=5, y2=0), call("exit", "exit_sketch"),
                      operation("loft", "create_loft", profiles=["FrontSection", "RearSection"],
                                guide_curves=[{"$result": "exit#/sketch/name"}])]
        # The fake MCP accepts native schemas without enumerating input fields.
        for item in await client.list_tools():
            item.input_params = {"type": "object"}
        repair = AsyncMock(return_value={"unable": "现有引导线无法贯穿截面，需要修改已完成的草图。"})
        with TemporaryDirectory() as directory:
            plan = {"operations": operations, "outputFolder": directory, "outputNames": [], "autonomous": True}
            with self.assertRaisesRegex(HTTPException, "需要修改已完成的草图"):
                await execute_sequence(plan, Path(directory) / "result.json", service, tool, AsyncMock(), repair)
        self.assertEqual([5], guide_ends)
        self.assertEqual(["Part"], created)
        self.assertEqual("Part", document)
        self.assertIn("line", repair.await_args.args[0]["_results"])


    def test_fillet_plan_rejects_nested_and_unscoped_edge_results(self):
        lookup = call("rim", "list_edges")
        round_step = call("fillet", "add_fillet", edge_names=[{"$result": "rim#/edges"}])
        catalog = {name: {"name": name, "schema": {}} for name in ("list_edges", "add_fillet")}
        with self.assertRaisesRegex(HTTPException, "一维选择器"):
            validate_sequence([lookup, round_step], catalog)
        with self.assertRaisesRegex(HTTPException, "一维选择器"):
            rounding_edge_reference(round_step["arguments"], {"rim": {}}, legacy=True)
        self.assertEqual("rim", rounding_edge_reference(
            round_step["arguments"], {"rim": {"body": "Main"}}, legacy=True))
        round_step["arguments"]["edge_names"] = [{"$result": "rim#/edges/0/id"}]
        self.assertEqual([], validate_sequence([lookup, round_step], catalog))
        round_step["arguments"]["edge_names"] = {"$result": "rim#/edge_ids"}
        with self.assertRaisesRegex(HTTPException, "一维选择器"):
            validate_sequence([lookup, round_step], catalog)
        lookup["arguments"]["body"] = "Main"
        self.assertEqual([], validate_sequence([lookup, round_step], catalog))

    async def test_reviewed_sequence_resolves_prior_results_and_exports_once(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "demo.step"
            (root / "source.sldprt").write_bytes(b"part")
            catalog = [card("open_model", "file_path"), card("locate"),
                       card("export_step", "file_path"), card("check", "component")]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))
            operations = [call("open", "open_model", file_path={"$workspace": "source.sldprt"}),
                          call("locate", "locate"), call("export", "export_step", file_path={"$output": "demo.step"}),
                          call("check", "check", component={"$result": "locate#/a~1b"})]
            written = []

            @asynccontextmanager
            async def service(name):
                self.assertEqual("solidworks", name)
                yield client

            async def tool(_, name, **args):
                if name == "list_open_documents":
                    return {"documents": [{"is_active": True, "title": "Demo" if written else "Other"}]}
                written.append(name)
                if name == "open_model":
                    self.assertEqual(str(root / "source.sldprt"), args["file_path"])
                if name == "locate":
                    return {"a/b": "component A"}
                if name == "export_step":
                    self.assertEqual(str(destination), args["file_path"])
                    destination.write_bytes(b"step")
                if name == "check":
                    self.assertEqual("component A", args["component"])
                return {"status": "success"}

            phase = AsyncMock()
            report = root / "report.json"
            result = await execute_sequence({"operations": operations, "outputNames": [destination.name],
                                             "outputFolder": directory, "expectedDocument": "Demo"},
                                            report, service, tool, phase)
            self.assertEqual(["open_model", "locate", "export_step", "check"], written)
            self.assertEqual([str(destination)], result["files"])
            self.assertEqual("component A", json.loads(report.read_text(encoding="utf8"))["steps"][1]["result"]["a/b"])
            phase.assert_awaited_once_with("verifying")

    async def test_document_switch_blocks_first_mutating_operation(self):
        with TemporaryDirectory() as directory:
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[card("edit")]))
            tool = AsyncMock(return_value={"documents": [{"is_active": True, "title": "Other"}]})

            @asynccontextmanager
            async def service(_):
                yield client

            with self.assertRaises(HTTPException) as caught:
                await execute_sequence({
                    "operations": [call("edit", "edit")], "outputNames": [], "outputFolder": directory,
                    "expectedDocument": "Original",
                }, Path(directory) / "report.json", service, tool, AsyncMock())
            self.assertEqual(409, caught.exception.status_code)
            tool.assert_awaited_once_with(client, "list_open_documents")

    def test_unknown_tool_and_forward_reference_are_rejected_at_planning(self):
        catalog = {"check": {"name": "check", "schema": card("check", "component").input_params}}
        for operation in (call("step", "unregistered"), call("step", "check", component={"$result": "later#/path"}),
                          call("step", "check", component=9)):
            with self.assertRaises(HTTPException):
                validate_sequence([operation], catalog)

    def test_body_reference_checks_real_result_shape_before_execution(self):
        catalog = {name: {"name": name, "schema": {"type": "object"}}
                   for name in ("list_bodies", "move_copy_body")}
        read = call("AlignBodies", "list_bodies")
        for pointer, valid in (("body_names", False), ("bodies/0/name", True)):
            bodies = [{"$result": f"AlignBodies#/{pointer}"}]
            plan = [read, call("AlignMove", "move_copy_body", input_data={"bodies": bodies})]
            if valid:
                self.assertEqual([], validate_sequence(plan, catalog))
            else:
                with self.assertRaisesRegex(HTTPException, "bodies/0/name"):
                    validate_sequence(plan, catalog)

    async def test_partial_checkpoint_reads_are_retained_and_reused(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "model.sldprt"
            source.write_bytes(b"source")
            checkpoint = {"path": str(source), "digest": digest(source)}
            active = None
            calls = []

            @asynccontextmanager
            async def service(_):
                yield object()

            async def tool(_, name, **params):
                nonlocal active
                if name == "open_model":
                    active = params["input_data"]["file_path"]
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]}
                calls.append(name)
                if name == "list_bodies":
                    return {"bodies": [{"name": "Chassis"}]}
                if name == "list_features":
                    return {"features": [{"name": "Boss"}]}
                if name == "list_model_dimensions":
                    self.assertEqual({"feature_name": "Boss"}, params["input_data"])
                    raise HTTPException(504, "模型尺寸读取超时")
                return {"status": "success"}

            cache = {}
            result = await inspect_checkpoint(checkpoint, root, service, tool, cache=cache,
                                              sections=["dimensions", "bodies", "features"], dimension_features=["Boss"])
            self.assertEqual(["open_model", "list_bodies", "list_features", "list_model_dimensions", "close_model"], calls)
            self.assertEqual([{"name": "Chassis"}], result["bodies"])
            self.assertEqual([{"name": "Boss"}], result["features"])
            self.assertEqual([{"section": "dimensions", "feature": "Boss", "error": "模型尺寸读取超时"}], result["errors"])
            calls.clear()
            result = await inspect_checkpoint(checkpoint, root, service, tool, cache=cache, sections=["bodies"])
            self.assertEqual([{"name": "Chassis"}], result["bodies"])
            self.assertEqual([], calls)
            # A fresh turn can use both persisted sections without opening SolidWorks.
            result = await inspect_checkpoint(checkpoint, root, service, tool, sections=["bodies", "features"])
            self.assertEqual({"bodies": 1, "features": 1}, result["counts"])
            self.assertEqual([], calls)
            source.write_bytes(b"changed model")
            with self.assertRaisesRegex(HTTPException, "阶段模型已变化"):
                await inspect_checkpoint(checkpoint, root, service, tool, sections=["bodies"])
            self.assertEqual([], calls)

    def test_body_evidence_keeps_cut_baseline_distinct_from_new_extrusions(self):
        def body(name, width):
            return {"name": name, "volume_mm3": width, "bounding_box_mm": {"min": [0, 0, 0], "max": [width, 1, 1]}}

        operations = [call("Before", "list_bodies"), call("Cut", "create_cut_extrude"),
                      call("Door", "create_extrusion")]
        results = [
            {"bodies": [body("Floor", 10), body("Wheel", 8)]},
            {"measured_change": {"solid_body_count_before": 2, "solid_body_count_after": 2}},
            {"extrusion": {"name": "Door", "sketch": "DoorSketch"},
             "measured_change": {"solid_body_count_before": 2, "solid_body_count_after": 3}},
        ]
        with TemporaryDirectory() as directory:
            report = Path(directory) / "stage.json"
            report.write_text(json.dumps({"steps": [{**op, "result": result}
                                                    for op, result in zip(operations, results, strict=True)]}))
            evidence = stage_body_evidence(report, operations, [body("CutFloor", 9), body("RenamedWheel", 8), body("Door", 3)])
        self.assertEqual(["RenamedWheel"], evidence["matches_baseline_geometry"])
        self.assertEqual(["Floor"], evidence["baseline_changed_or_missing"])
        self.assertEqual([{"name": "Door", "sketch": "DoorSketch", "step": "Door"}], evidence["named_new_extrusions"])

    async def test_guarded_s04_cut_discards_collateral_damage_and_resumes_from_verified_copy(self):
        def body(name, width, volume):
            return {"name": name, "volume_mm3": volume,
                    "bounding_box_mm": {"min": [0, 0, 0], "max": [width, 10, 10]}}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "s04.sldprt"
            source.write_text("clean")
            output = root / "delivery.sldprt"
            report = root / "task.json"
            operations = [
                call("Open", "open_model", input_data={"file_path": str(source)}),
                call("Arch", "create_cut_extrude", input_data={"bodies": ["Shell"], "depth": 20}),
                call("Save", "save_as", input_data={"file_path": {"$output": output.name}}),
            ]
            plan = {"operations": operations, "geometryGuard": True, "outputNames": [output.name],
                    "outputFolder": directory}
            catalog = [SimpleNamespace(name=name, description=name, input_params={"type": "object"})
                       for name in ("open_model", "close_model", "list_bodies", "create_cut_extrude", "save_as")]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))
            active = None
            version = None
            corrupt = True
            opened = []
            closed = []
            original = [body("Chassis", 20, 200), body("Shell", 30, 300)]

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **params):
                nonlocal active, version
                inputs = params.get("input_data", {})
                if name == "open_model":
                    active = Path(inputs["file_path"])
                    version = active.read_text()
                    opened.append(active)
                if name == "list_open_documents":
                    return {"documents": [{"path": str(active), "is_active": True}] if active else []}
                if name == "list_bodies":
                    bodies = original if version == "clean" else [
                        body("Chassis", 20, 80 if version == "bad" else 200), body("CutShell", 30, 250)]
                    return {"bodies": bodies}
                if name == "create_cut_extrude":
                    self.assertEqual(["Shell"], inputs["bodies"])
                    version = "bad" if corrupt else "good"
                if name == "save_as":
                    destination = Path(inputs["file_path"])
                    destination.write_text(version)
                    if not inputs.get("as_copy"):
                        active = destination
                if name == "close_model":
                    self.assertFalse(inputs["save"])
                    closed.append(active)
                    active = None
                return {"status": "success"}

            with self.assertRaisesRegex(HTTPException, "受保护实体「Chassis」"):
                await execute_sequence(plan, report, service, tool, AsyncMock())
            self.assertEqual("clean", source.read_text())
            self.assertFalse(output.exists())
            self.assertEqual(opened, closed)
            self.assertNotEqual(source, opened[0])
            self.assertEqual(1, resume_info(plan, report)["completed"])

            corrupt = False
            await execute_sequence(plan, report, service, tool, AsyncMock())
            self.assertEqual("good", output.read_text())
            checked = json.loads(report.read_text(encoding="utf8"))["steps"][1]["result"]["body_verification"]
            self.assertEqual(["Shell"], checked["targets"])
            self.assertEqual(1, checked["protected_count"])

    async def test_guarded_task_saves_multiple_documents_and_assembles_them(self):
        def node(step, name, **inputs):
            return call(step, name, input_data=inputs)

        front, rear, assembly = "front.sldprt", "rear.sldprt", "case.sldasm"
        operations = [
            call("Front", "create_part"), node("SaveFront", "save_file", file_path={"$output": front}),
            node("CutFront", "create_cut_extrude", depth=2), node("UpdateFront", "save_file"),
            call("Rear", "create_part"), node("CutRear", "create_cut_extrude", depth=3),
            node("SaveRear", "save_file", file_path={"$output": rear}),
            call("Assembly", "create_assembly"),
            node("InsertFront", "insert_component", file_path={"$result": "SaveFront#/file_path"}),
            node("InsertRear", "insert_component", file_path={"$result": "SaveRear#/file_path"}),
            node("SaveAssembly", "save_file", file_path={"$output": assembly}),
        ]
        names = {row["tool"] for row in operations} | {"list_bodies", "save_as", "close_model"}
        client = SimpleNamespace(list_tools=AsyncMock(return_value=[
            SimpleNamespace(name=name, description=name, input_params={}) for name in names
        ]))
        active, volume, count = None, 100, 0
        inserted, saved = [], []

        @asynccontextmanager
        async def service(_):
            yield client

        async def tool(_, name, **params):
            nonlocal active, volume, count
            inputs = params.get("input_data", {})
            if name == "list_open_documents":
                return {"documents": [{"path": active, "is_active": True}] if active else []}
            if name in {"create_part", "create_assembly"}:
                count += 1
                active, volume = f"Document{count}", 100
            if name == "list_bodies":
                return {"bodies": [{"name": "Body", "volume_mm3": volume,
                                    "bounding_box_mm": {"min": [0, 0, 0], "max": [10, 10, 10]}}]}
            if name == "create_cut_extrude":
                volume -= inputs["depth"]
            if name == "insert_component":
                inserted.append(Path(inputs["file_path"]).name)
            if name in {"save_file", "save_as"}:
                path = Path(inputs["file_path"])
                path.write_text(str(volume))
                if name == "save_file":
                    saved.append((path.name, inputs.get("overwrite", False)))
                    active = str(path)
                return {"status": "success", "file_path": str(path)}
            return {"status": "success"}

        with TemporaryDirectory() as directory:
            plan = {"operations": operations, "geometryGuard": True, "outputNames": [front, rear, assembly],
                    "outputFolder": directory}
            result = await execute_sequence(plan, Path(directory) / "task.json", service, tool, AsyncMock())
            self.assertEqual("98", (Path(directory) / front).read_text())
            self.assertEqual("97", (Path(directory) / rear).read_text())
        self.assertEqual([front, rear], inserted)
        self.assertEqual([(front, False), (front, True), (rear, False), (assembly, False)], saved)
        self.assertEqual({front, rear, assembly}, {Path(path).name for path in result["files"]})

    def test_guarded_move_checks_the_actual_translation_and_protects_other_bodies(self):
        before = {"shell": ("Shell", (0, 0, 10, 20, 20, 30), 200.0),
                  "chassis": ("Chassis", (0, 0, -20, 20, 20, 0), 100.0)}
        after = {**before, "shell": ("Shell", (0, 0, 5, 20, 20, 25), 200.0)}
        checked = verify_body_change("move_copy_body", {"translate": [0, 0, -5]}, ["shell"], before, after)
        self.assertEqual([0, 0, 5], checked["target_measurements_after"][0]["min_mm"])
        with self.assertRaisesRegex(HTTPException, "未到达预定位置"):
            verify_body_change("move_copy_body", {"translate": [0, 0, -10]}, ["shell"], before, after)
        copies = {**before, "copy1": ("Copy1", (0, 0, 5, 20, 20, 25), 200.0),
                  "copy2": ("Copy2", (0, 0, 0, 20, 20, 20), 200.0)}
        inputs = {"translate": [0, 0, -5], "as_copy": True, "copies": 2}
        self.assertEqual(4, verify_body_change("move_copy_body", inputs, ["shell"], before, copies)["after_count"])
        copies["copy2"] = ("Copy2", (0, 0, -1, 20, 20, 19), 200.0)
        with self.assertRaisesRegex(HTTPException, "未到达预定位置"):
            verify_body_change("move_copy_body", inputs, ["shell"], before, copies)

    async def test_guarded_body_reference_checks_scope_against_live_model_before_mutation(self):
        def body(name, z=0):
            return {"name": name, "volume_mm3": 100,
                    "bounding_box_mm": {"min": [0, 0, z], "max": [10, 10, z + 20]}}

        for mode in ("unique_legacy", "multi_legacy", "changed_body", "verified_index"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                root = Path(folder)
                source, target = root / "source.sldprt", root / "final.sldprt"
                source.write_bytes(b"source")
                checkpoint = {"path": str(source), "digest": digest(source)}
                active = None
                query_count = 0
                mutations = []
                names = ("open_model", "close_model", "save_as", "list_bodies", "move_copy_body")
                catalog = [SimpleNamespace(name=name, description=name, input_params={}) for name in names]
                client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))

                @asynccontextmanager
                async def service(_):
                    yield client

                async def tool(_, name, **params):
                    nonlocal active, query_count
                    inputs = params.get("input_data", {})
                    if name == "open_model":
                        active = inputs["file_path"]
                    elif name == "list_open_documents":
                        return {"documents": [{"path": active, "is_active": True}]}
                    elif name == "list_bodies":
                        query_count += 1
                        offset = 5 if mutations or (mode == "changed_body" and query_count > 1) else 0
                        rows = [body("Shell", offset)]
                        if mode in ("multi_legacy", "verified_index"):
                            rows.append(body("Chassis", -30))
                        return {"bodies": rows, "count": len(rows)}
                    elif name == "move_copy_body":
                        mutations.append(inputs)
                    elif name == "save_as":
                        Path(inputs["file_path"]).write_bytes(b"model")
                    return {"status": "success"}

                legacy = mode.endswith("legacy")
                reference = {"$result": "Inspect#/body_names" if legacy else "Inspect#/bodies/0/name"}
                plan = {"operations": [call("Inspect", "list_bodies"),
                                       call("Move", "move_copy_body", input_data={
                                           "bodies": reference if legacy else [reference], "translate": [0, 0, 5]}),
                                       call("Save", "save_as", input_data={"file_path": {"$output": target.name}})],
                        "outputFolder": folder, "outputNames": [target.name], "inputCheckpoint": checkpoint, "geometryGuard": True}
                if mode in ("unique_legacy", "verified_index"):
                    result = await execute_sequence(plan, root / "report.json", service, tool, AsyncMock())
                    self.assertEqual([{"bodies": ["Shell"], "translate": [0, 0, 5]}], mutations)
                    self.assertEqual("Move", result["repairs"][0]["step"] if legacy else result["bodyVerifications"][0]["step"])
                    self.assertTrue(target.exists())
                else:
                    with self.assertRaisesRegex(HTTPException, "无法唯一确定目标" if legacy else "包络或体积已变化"):
                        await execute_sequence(plan, root / "report.json", service, tool, AsyncMock())
                    self.assertEqual([], mutations)
                    self.assertFalse(target.exists())
                self.assertEqual(b"source", source.read_bytes())

    def test_solidworks_engineering_drawing_stays_in_native_workflow(self):
        from workflow_intent import solidworks_drawing_requested

        self.assertEqual(((), False), workflow_intent("请用 SolidWorks 建模并生成工程图", False))
        self.assertEqual((("solidworks", "cad"), True), workflow_intent("先生成 SLDASM，再生成 AutoCAD 二维图纸", False))
        self.assertEqual((("solidworks", "cad"), False), workflow_intent("生成 SolidWorks 三维装配体和二维零件图", False))
        self.assertTrue(solidworks_drawing_requested("请出一张装配图"))
        self.assertTrue(solidworks_drawing_requested("请用 SolidWorks 生成二维 DWG"))
        self.assertFalse(solidworks_drawing_requested("创建三维装配体，不要生成装配图"))
        self.assertFalse(solidworks_drawing_requested("请用 AutoCAD 画装配图"))

    def test_discovery_returns_full_schemas_in_one_batch_without_resending(self):
        tools = [card("add_rectangle", "size"), card("export_step", "file"),
                 card("create_hole", "diameter"), card("list_open_documents")]
        catalog = {tool.name: {"name": tool.name, "description": tool.description, "schema": tool.input_params}
                   for tool in tools}
        delivered = set()
        first = search_catalog(catalog, names=["EXPORT_STEP", "unknown"], queries=["矩形", "hole"],
                               delivered=delivered)
        self.assertEqual(["export_step", "add_rectangle", "create_hole"], [row["name"] for row in first["tools"]])
        self.assertEqual(["unknown"], first["unknown"])
        self.assertEqual(["file"], first["tools"][0]["schema"]["required"])
        second = search_catalog(catalog, names=["export_step"], queries=["矩形"], delivered=delivered)
        self.assertFalse(second["tools"])
        self.assertEqual(["export_step", "add_rectangle"], second["already_provided"])

    def test_modeling_limits_and_mixed_workflow_defaults(self):
        operations = [call(f"node{i}", "create_part") for i in range(200)]
        self.assertEqual(200, len(SolidWorksSequence(output_title="test", operations=operations).operations))
        names = [f"tool{i}" for i in range(50)]
        query = SolidWorksToolQuery(names=names)
        catalog = {name: {"name": name, "description": name, "schema": {}} for name in names}
        self.assertEqual(names, [item["name"] for item in search_catalog(catalog, names=query.names)["tools"]])
        actual = planning_tool_names("用 SolidWorks 创建零件、装配体和工程图并导出 STEP")
        self.assertTrue({"create_loft", "insert_component", "create_drawing_view", "export_step"} <= set(actual))
        info = tool_definition({"name": "insert_component", "description": "Insert part", "schema": {"type": "object"}})
        self.assertIn("/component/component", info["result_fields"])

    def test_native_context_covers_geometry_and_export_but_skips_simple_radial_parts(self):
        self.assertFalse(planning_tool_names("用 SolidWorks 创建 6 个均布通孔的轮毂"))
        self.assertFalse(planning_tool_names("如何用 SolidWorks 生成矩形安装板？"))
        plate = planning_tool_names("用 SolidWorks 拉伸一块矩形安装板，加四个通孔并导出 STEP")
        self.assertTrue({"create_part", "add_rectangle", "create_cut_extrude", "save_part", "export_step"} <= set(plate))
        hub = planning_tool_names("用 SolidWorks 创建轮毂并导出 STEP")
        self.assertTrue({"create_sketch", "create_extrusion", "export_step"} <= set(hub))

    async def test_sketch_uses_live_name_for_created_reference_plane(self):
        with TemporaryDirectory() as folder:
            catalog = [card("create_part"), card("create_reference_plane", "reference"), card("create_sketch", "plane")]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))
            calls = []

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **arguments):
                if name == "list_open_documents":
                    return {"documents": [{"title": "Part", "is_active": True}]}
                calls.append((name, arguments))
                if name == "create_reference_plane":
                    return {"status": "success", "plane": {"name": "基准面4"}}
                return {"status": "success"}

            operations = [call("part", "create_part"), call("left_plane", "create_reference_plane", reference="Front"),
                          call("left_wheel_sketch", "create_sketch", plane="Plane1")]
            plan = {"operations": operations, "outputNames": [], "outputFolder": folder}
            report = Path(folder) / "result.json"
            with self.assertRaises(HTTPException) as caught:
                validate_sequence(operations, await fetch_catalog(client))
            self.assertIn("left_plane#/plane/name", caught.exception.detail)
            self.assertEqual([], calls)

            operations[-1]["arguments"]["plane"] = {"$result": "left_plane#/name"}
            with self.assertRaises(HTTPException) as caught:
                validate_sequence(operations, await fetch_catalog(client))
            self.assertIn("left_plane#/plane/name", caught.exception.detail)
            self.assertEqual([], calls)

            operations[-1]["arguments"]["plane"] = {"$result": "left_plane#/plane/name"}
            await execute_sequence(plan, report, service, tool, AsyncMock())
            self.assertEqual("基准面4", calls[-1][1]["plane"])

    async def test_profile_sketch_uses_created_plane_result(self):
        with TemporaryDirectory() as folder:
            profiles = ("create_extruded_profile", "create_cut_profile", "create_hole_group")
            plane_tool = card("create_reference_plane", "reference")
            plane_tool.input_params["properties"]["offset"] = {"type": "number"}
            tools = [card("create_part"), plane_tool]
            tools.extend(SimpleNamespace(name=name, description=name, input_params={
                "type": "object", "required": ["input_data"],
                "properties": {"input_data": {"type": "object", "required": ["sketch"], "properties": {
                    "sketch": {"type": "object", "required": ["plane"], "properties": {"plane": {"type": "string"}}},
                }}},
            }) for name in profiles)
            client = SimpleNamespace(list_tools=AsyncMock(return_value=tools))
            catalog = await fetch_catalog(client)
            calls = []

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **arguments):
                if name == "list_open_documents":
                    return {"documents": [{"title": "Part", "is_active": True}]}
                calls.append((name, arguments))
                if name == "create_reference_plane":
                    return {"plane": {"name": "基准面4"}}
                return {"status": "success"}

            for name in profiles:
                with self.subTest(tool=name):
                    sketch = {"plane": "Top"}
                    operations = [
                        call("part", "create_part"),
                        call("top_plane", "create_reference_plane", reference="Top", offset=2),
                        call("profile", name, input_data={"sketch": sketch, "feature": {"depth": 2}}),
                    ]
                    validate_sequence(operations, catalog)
                    for invalid in ("Plane1", "基准面1", {"$result": "top_plane#/name"}):
                        sketch["plane"] = invalid
                        with self.assertRaisesRegex(HTTPException, r"sketch\.plane.*top_plane#/plane/name"):
                            validate_sequence(operations, catalog)
                    sketch["plane"] = {"$result": "top_plane#/plane/name"}
                    validate_sequence(operations, catalog)
            self.assertEqual([], calls)
            operations[-1]["tool"] = "create_extruded_profile"
            await execute_sequence({"operations": operations, "outputFolder": folder, "outputNames": []},
                                   Path(folder) / "result.json", service, tool, AsyncMock())
            self.assertEqual("create_extruded_profile", calls[-1][0])
            self.assertEqual("基准面4", calls[-1][1]["input_data"]["sketch"]["plane"])

    async def test_legacy_left_wheel_sketch_repairs_once_using_live_feature_tree(self):
        with TemporaryDirectory() as folder:
            names = [card("create_part"), card("create_reference_plane", "reference"), card("create_sketch", "plane")]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=names))
            attempts = []

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **arguments):
                if name == "list_open_documents":
                    return {"documents": [{"title": "Vehicle", "is_active": True}]}
                if name == "list_features":
                    return {"features": [{"name": plane, "type": "RefPlane"} for plane in ("基准面4", "基准面5")]}
                if name == "create_reference_plane":
                    return {"plane": {"name": "基准面4" if arguments["reference"] == "Front" else "基准面5"}}
                if name == "create_sketch":
                    attempts.append(arguments["plane"])
                    if arguments["plane"] == "Plane1":
                        raise HTTPException(502, "Failed to select plane: Plane1: not found in the document.")
                return {"status": "success"}

            operations = [call("part", "create_part"), call("left_wheel_plane", "create_reference_plane", reference="Front"),
                          call("right_wheel_plane", "create_reference_plane", reference="Top"),
                          call("left_wheel_sketch", "create_sketch", plane="Plane1")]
            plan = {"operations": operations, "outputNames": [], "outputFolder": folder}
            result = await execute_sequence(plan, Path(folder) / "result.json", service, tool, AsyncMock())
            self.assertEqual(["Plane1", "基准面4"], attempts)
            self.assertEqual("left_wheel_sketch", result["repairs"][0]["step"])

    async def test_reconnect_retries_read_but_never_replays_unknown_write(self):
        for name in ("get_model_info", "edit"):
            with self.subTest(tool=name), TemporaryDirectory() as folder:
                client = SimpleNamespace(list_tools=AsyncMock(return_value=[card(name)]))
                connections, attempts = [], []

                @asynccontextmanager
                async def service(_):
                    connections.append(client)
                    yield client

                async def tool(_, operation, **arguments):
                    if operation == "list_open_documents":
                        return {"documents": [{"title": "Demo", "is_active": True}]}
                    attempts.append(operation)
                    if len(attempts) == 1:
                        if name == "get_model_info":
                            raise ConnectionResetError("Connection reset")
                        return {"status": "error", "message": "COM error (-2147023170, RPC failed)"}
                    return {"status": "success"}

                plan = {"operations": [call("step", name)], "outputNames": [], "outputFolder": folder,
                        "expectedDocument": "Demo"}
                artifact = Path(folder) / "report.json"
                with patch("solidworks_tools.asyncio.sleep", new_callable=AsyncMock):
                    if name == "edit":
                        with self.assertRaisesRegex(HTTPException, "写入结果未确认"):
                            await execute_sequence(plan, artifact, service, tool, AsyncMock())
                        self.assertEqual([name], attempts)
                    else:
                        await execute_sequence(plan, artifact, service, tool, AsyncMock())
                        self.assertEqual([name, name], attempts)
                self.assertEqual(2, len(connections))

    async def test_interrupted_save_recovers_from_disk_or_retries_once(self):
        for mode in ("confirmed", "closed", "retry", "empty"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                root = Path(folder)
                artifact, output = root / "report.json", root / "final.sldprt"
                active, saves = None, []
                catalog = [card("create_part"), card("open_model")]
                entry = card("save_file", "input_data")
                entry.input_params["properties"]["input_data"] = {"type": "object"}
                catalog.append(entry)

                @asynccontextmanager
                async def service(_):
                    client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog), connected=True)
                    try:
                        yield client
                    finally:
                        client.connected = False

                async def tool(client, name, **args):
                    nonlocal active
                    if not client.connected:
                        raise ConnectionResetError("Connection reset")
                    if name == "list_open_documents":
                        return {"documents": [{"path": active, "is_active": True}] if active else []}
                    if name == "create_part":
                        active = "Unsaved part"
                    if name == "open_model":
                        self.assertEqual(str(output), args["input_data"]["file_path"])
                        active = str(output)
                    if name == "save_file":
                        saves.append(name)
                        if mode == "empty":
                            output.touch()
                            active = None
                            return {"status": "error", "message": "COM error in save_file: (-2147023170, RPC failed)"}
                        if mode in {"confirmed", "closed"}:
                            output.write_bytes(b"model")
                            active = str(output) if mode == "confirmed" else None
                            raise ConnectionResetError("Connection reset after save")
                        if len(saves) == 1:
                            raise ConnectionResetError("Connection reset before save")
                        output.write_bytes(b"model")
                        active = str(output)
                    return {"status": "success"}

                operations = [call("part", "create_part"),
                              call("save", "save_file", input_data={"file_path": {"$output": output.name}})]
                plan = {"operations": operations, "outputNames": [output.name], "outputFolder": folder}
                with patch("solidworks_tools.asyncio.sleep", new_callable=AsyncMock):
                    if mode == "empty":
                        with self.assertRaisesRegex(HTTPException, "已重连，写入结果未确认"):
                            await execute_sequence(plan, artifact, service, tool, AsyncMock())
                    else:
                        await execute_sequence(plan, artifact, service, tool, AsyncMock())
                self.assertEqual(2 if mode == "retry" else 1, len(saves))
                self.assertEqual(b"" if mode == "empty" else b"model", output.read_bytes())

    async def test_lost_checkpoint_source_is_reopened_only_if_no_model_write_followed_open(self):
        for edited in (False, True):
            with self.subTest(edited=edited), TemporaryDirectory() as folder:
                root = Path(folder)
                source = root / "source.sldprt"
                source.write_bytes(b"original")
                active, opened, saves = None, [], []
                calls = ("open_model", "close_model", "list_open_documents", "get_model_info",
                         "save_as", "create_loft", "set_equation")
                catalog = [SimpleNamespace(name=name, description=name, input_params={}) for name in calls]

                @asynccontextmanager
                async def service(_):
                    yield SimpleNamespace(list_tools=AsyncMock(return_value=catalog))

                async def tool(_, name, **args):
                    nonlocal active
                    inputs = args.get("input_data", {})
                    if name == "list_open_documents":
                        return {"documents": [{"path": str(active), "is_active": True}] if active else []}
                    if name == "open_model":
                        active = Path(inputs["file_path"])
                        opened.append(active)
                    elif name == "close_model":
                        active = None
                    elif name == "save_as":
                        saves.append(Path(inputs["file_path"]))
                        if len(saves) == 1:
                            active = None
                            raise ConnectionResetError("Connection reset during checkpoint")
                        saves[-1].write_bytes(active.read_bytes())
                    return {"status": "success"}

                operations = [
                    call("edit", "set_equation", input_data={"name": "Dim", "expression": "2"})
                    if edited else call("read", "get_model_info")
                ]
                operations.append(call("loft", "create_loft", input_data={}))
                plan = {"operations": operations, "outputNames": [], "outputFolder": folder,
                        "inputCheckpoint": {"path": str(source), "digest": digest(source)}}
                with patch("solidworks_tools.asyncio.sleep", new_callable=AsyncMock):
                    if edited:
                        with self.assertRaisesRegex(HTTPException, "写入结果未确认"):
                            await execute_sequence(plan, root / "task.json", service, tool, AsyncMock())
                    else:
                        result = await execute_sequence(plan, root / "task.json", service, tool, AsyncMock())
                        self.assertEqual(2, result["stepCount"])
                self.assertEqual(1 if edited else 2, len(opened))
                self.assertEqual(1 if edited else 3, len(saves))
                if not edited:
                    self.assertEqual(saves[0], saves[1])
                    self.assertNotEqual(saves[1], saves[2])
                self.assertNotEqual(source, opened[0])
                self.assertEqual(b"original", source.read_bytes())

    def test_rigid_body_rotation_tolerates_measured_volume_drift(self):
        before = {"source": ("Source", (0, 0, 0, 1, 2, 3), 315931.12)}
        after = {"moved": ("Moved", (0, 0, 0, 3, 2, 1), 315931.107)}
        receipt = verify_body_change("move_copy_body", {"rotate": [0, 90, 0]}, ["source"], before, after)
        self.assertEqual(315931.107, receipt["target_volume_after_mm3"])
        after["moved"] = ("Moved", (0, 0, 0, 3, 2, 1), 315930.0)
        with self.assertRaises(HTTPException):
            verify_body_change("move_copy_body", {"rotate": [0, 90, 0]}, ["source"], before, after)

    async def test_uncertain_feature_write_is_diagnosed_without_reopening_model(self):
        for failure in ("output_exists", "in_place_save"):
            with self.subTest(failure=failure), TemporaryDirectory() as folder:
                root = Path(folder)
                artifact, output = root / "report.json", root / "final.sldprt"
                active = None
                models, writes, copies = {}, [], []
                catalog = [card("create_part"), card("create_extrusion", "depth")]
                for name in ("save_as", "open_model", "save_file"):
                    entry = card(name, "input_data")
                    entry.input_params["properties"]["input_data"] = {"type": "object"}
                    catalog.append(entry)

                @asynccontextmanager
                async def service(_):
                    client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog), connected=True)
                    try:
                        yield client
                    finally:
                        client.connected = False

                async def tool(client, name, **args):
                    nonlocal active
                    if not client.connected:
                        raise ConnectionResetError("Connection reset")
                    if name == "list_open_documents":
                        return {"documents": [{"path": active, "is_active": True}]}
                    if name == "create_part":
                        active = "Unsaved part"
                        models[active] = b""
                    if name == "open_model":
                        active = args["input_data"]["file_path"]
                        copies.append(active)
                        models[active] = Path(active).read_bytes()
                    if name == "create_extrusion":
                        feature = args["depth"]
                        writes.append((active, feature))
                        models[active] += feature.encode()
                        if feature == "boss" and (not copies or failure == "repeated"):
                            if failure == "output_exists":
                                output.write_bytes(b"existing output")
                            raise ConnectionResetError("Connection reset after mutation")
                    if name == "save_as":
                        Path(args["input_data"]["file_path"]).write_bytes(models[active])
                    if name == "save_file":
                        output.write_bytes(models[active])
                        active = str(output)
                    if name == "close_model":
                        active = None
                    return {"status": "success"}

                operations = [call("part", "create_part"), call("base", "create_extrusion", depth="base"),
                              call("boss", "create_extrusion", depth="boss"),
                              call("save", "save_file", input_data={} if failure == "in_place_save"
                                   else {"file_path": {"$output": output.name}})]
                plan = {"operations": operations, "outputNames": [output.name], "outputFolder": folder}
                draft = {"reason": "修正拉伸参数", "blocked_on": "先确认 boss 是否已写入。",
                         "edits": [{"node": "boss", "operation": {"arguments": {"depth": "new"}}}]}
                suggest = AsyncMock(return_value=draft)
                events = []
                with patch("solidworks_tools.asyncio.sleep", new_callable=AsyncMock):
                    with self.assertRaisesRegex(HTTPException, "已生成修复任务草案"):
                        await execute_sequence(plan, artifact, service, tool, AsyncMock(), suggest,
                                               on_node=lambda *event: events.append(event))
                suggest.assert_awaited_once()
                self.assertEqual("diagnosis", suggest.await_args.args[0]["recoveryMode"])
                self.assertIn(("boss", "repair_draft", draft), events)
                self.assertFalse(artifact.exists())
                self.assertEqual([], copies)
                self.assertEqual([("Unsaved part", "base"), ("Unsaved part", "boss")], writes)
                if failure == "output_exists":
                    self.assertEqual(b"existing output", output.read_bytes())
                else:
                    self.assertFalse(output.exists())


    async def test_loft_failure_preserves_prior_sketches_without_replay(self):
        points = [{"x": 0, "y": 0}, {"x": 10, "y": 8}, {"x": 0, "y": 20}]
        for mode in ("fresh_part", "stage_input"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                root = Path(folder)
                artifact = root / "report.json"
                active, sketch_name = None, None
                spline_calls, restores = [], []
                loft_calls = 0
                spline = call("shape", "add_spline", input_data={"points": points})
                operations = [
                    call("new", "create_part"),
                    call("base", "create_sketch", input_data={"sketch_name": "Base"}), spline,
                    call("line", "add_line", x1=0, y1=0, x2=0, y2=20), call("base_exit", "exit_sketch"),
                    call("upper", "create_sketch", input_data={"sketch_name": "Upper"}),
                    call("circle", "add_circle"), call("upper_exit", "exit_sketch"),
                    call("loft", "create_loft", input_data={"profiles": [{"$result": "base_exit#/sketch/name"}, "Upper"]}),
                ]
                names = {op["tool"] for op in operations} | {"save_as"}
                schemas = {"add_spline": {"properties": {"input_data": {"properties": {"natural_ends": {"type": "boolean"}}}}}}
                catalog = [SimpleNamespace(name=name, description=name, input_params=schemas.get(name, {})) for name in names]
                client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))

                @asynccontextmanager
                async def service(_):
                    yield client

                async def tool(_, name, **params):
                    nonlocal active, sketch_name, loft_calls
                    if name == "list_open_documents":
                        return {"documents": [{"path": active, "is_active": True}]}
                    if name == "create_part":
                        active = "Part"
                    elif name == "save_as":
                        snapshot = Path(params["input_data"]["file_path"])
                        snapshot.write_bytes(b"original" if not restores else b"candidate")
                    elif name == "open_model":
                        active = params["input_data"]["file_path"]
                        restores.append(active)
                    elif name == "create_sketch":
                        sketch_name = params["input_data"]["sketch_name"]
                    elif name == "exit_sketch":
                        return {"sketch": {"name": sketch_name}}
                    elif name == "add_spline":
                        spline_calls.append(params["input_data"])
                    elif name == "create_loft":
                        loft_calls += 1
                        raise HTTPException(502, "Loft profile 'Base' failed the SolidWorks sketch check (1): the contour self-intersects.")
                    return {"status": "success"}

                plan = {"operations": operations, "outputFolder": folder, "outputNames": []}
                if mode == "stage_input":
                    previous = root / "previous.sldprt"
                    previous.write_bytes(b"previous stage")
                    operations.pop(0)
                    plan.update(inputCheckpoint={"path": str(previous), "digest": digest(previous)}, modelingStage={"index": 1})
                with self.assertRaisesRegex(HTTPException, "contour self-intersects"):
                    await execute_sequence(plan, artifact, service, tool, AsyncMock())
                self.assertEqual("upper_exit", resume_info(plan, artifact)["lastStep"])
                self.assertEqual([{"points": points}], spline_calls)
                self.assertEqual(1, loft_calls)
                self.assertEqual(1 if mode == "stage_input" else 0, len(restores))


    async def test_continuation_uses_copy_of_previous_checkpoint(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "previous.sldprt"
            source.write_bytes(b"original")
            opened = None
            opened_paths = []
            schema = {"type": "object", "required": ["input_data"], "properties": {"input_data": {"type": "object"}}}
            client = SimpleNamespace(list_tools=AsyncMock(return_value=[
                SimpleNamespace(name="open_model", description="", input_params=schema), card("save_file", "path")]))

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, operation, **arguments):
                nonlocal opened
                if operation == "open_model":
                    opened = Path(arguments["input_data"]["file_path"])
                    self.assertNotEqual(source.name, opened.name)
                    self.assertTrue(opened.name.isascii())
                    opened_paths.append(opened)
                    if len(opened_paths) == 1:
                        self.assertEqual(b"original", opened.read_bytes())
                        opened.write_bytes(b"updated")
                    else:
                        self.assertEqual(b"updated", opened.read_bytes())
                elif operation == "list_open_documents":
                    return {"documents": [{"path": str(opened), "is_active": True}]}
                elif operation == "save_file":
                    Path(arguments["path"]).write_bytes(opened.read_bytes())
                return {"status": "success"}

            plan = {"operations": [call("save", "save_file", path={"$output": "next.sldprt"})],
                    "outputNames": ["next.sldprt"], "outputFolder": folder, "checkpointFile": "next.sldprt",
                    "inputCheckpoint": {"path": str(source), "digest": digest(source)}}
            result = await execute_sequence(plan, root / "report.json", service, tool, AsyncMock())
            self.assertEqual(digest(root / "next.sldprt"), result["checkpoint"]["digest"])
            self.assertEqual(b"original", source.read_bytes())
            self.assertEqual(2, len(set(opened_paths)))
            self.assertEqual(1, result["stepCount"])

    def test_interface_checks_and_checkpoint_io_are_not_modeling_steps(self):
        operations = [call("read", "list_features"), call("dimensions", "list_model_dimensions"),
                      call("envelope", "create_bounding_box"), call("save", "save_file")]
        self.assertEqual([], review_operations(operations))
        self.assertEqual([], modeling_operations(operations))
        changed = call("cut", "create_cut_extrude")
        self.assertEqual([changed], review_operations([*operations, changed]))
        self.assertEqual(["envelope"], [op["id"] for op in modeling_operations(operations, include_bounding_box=True)])

    async def test_extrusion_corrects_sketch_in_place_and_verifies_final_save(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "report.json"
            output = root / "final.sldprt"
            active = None
            geometry = b""
            touched = []
            schema = {"type": "object", "required": ["input_data"], "properties": {"input_data": {"type": "object"}}}
            extrusion = card("create_extrusion", "depth")
            extrusion.input_params["properties"]["sketch_name"] = {"type": "string"}
            tools = [card("create_part"), extrusion, card("save_as"),
                     card("create_sketch"), card("exit_sketch"), card("save_file", "path"),
                     card("list_bodies"), card("list_features"),
                     SimpleNamespace(name="open_model", description="", input_params=schema)]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=tools))

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **args):
                nonlocal active, geometry
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]}
                if name == "create_part":
                    active = "Part"
                if name == "open_model":
                    active = args["input_data"]["file_path"]
                    geometry = Path(active).read_bytes()
                if name == "create_extrusion":
                    touched.append(args["depth"])
                    if args["depth"] == "spokes" and args.get("sketch_name") != "ExistingSpokes":
                        raise HTTPException(502, "Failed to select sketch.")
                    geometry += args["depth"].encode()
                if name == "exit_sketch":
                    return {"status": "success", "sketch": {"name": "ExistingSpokes"}}
                if name == "save_as":
                    self.assertTrue(args["input_data"]["as_copy"])
                    Path(args["input_data"]["file_path"]).write_bytes(geometry)
                if name == "save_file":
                    Path(args["path"]).write_bytes(geometry)
                    active = args["path"]
                if name in {"list_bodies", "list_features"}:
                    self.assertNotEqual(output, Path(active))
                    self.assertEqual(b"basespokes", Path(active).read_bytes())
                if name == "list_bodies":
                    return {"bodies": [{"name": "Wheel"}]}
                if name == "list_features":
                    return {"features": [{"name": "ExistingSpokes"}]}
                return {"status": "success"}

            operations = [call("part", "create_part"), call("base", "create_extrusion", depth="base"),
                          call("spoke_sketch", "create_sketch"), call("end_sketch", "exit_sketch"),
                          call("spokes", "create_extrusion", depth="spokes"),
                          call("save", "save_file", path={"$output": output.name})]
            plan = {"operations": operations, "outputFolder": folder, "outputNames": [output.name],
                    "checkpointFile": output.name, "modelingStage": {"index": 0}}
            suggest = AsyncMock(return_value={
                "edits": [{"node": "spokes", "operation": {"arguments": {
                    "depth": "spokes", "sketch_name": "ExistingSpokes",
                }}}],
                "reason": "引用已结束的辐条草图。",
            })
            result = await execute_sequence(plan, artifact, service, tool, AsyncMock(), suggest)
            self.assertEqual(["base", "spokes", "spokes"], touched)
            suggest.assert_awaited_once()
            self.assertEqual("live", suggest.await_args.args[0]["recoveryMode"])
            self.assertEqual(b"basespokes", output.read_bytes())
            self.assertEqual(6, result["stepCount"])
            cached = await inspect_checkpoint(result["checkpoint"], root, None, None,
                                              sections=["bodies", "features"], cache_only=True)
            self.assertEqual([{"name": "Wheel"}], cached["bodies"])
            self.assertEqual([{"name": "ExistingSpokes"}], cached["features"])

    def test_extrusion_diagnostic_identifies_crossing_but_not_tangency(self):
        ops = [call("sketch", "create_sketch"), call("circle", "add_circle", center_x=0, center_y=0, radius=10)]
        self.assertTrue(intersecting_sketch_contours([*ops, call("side", "add_line", x1=3, y1=0, x2=3, y2=40)]))
        self.assertFalse(intersecting_sketch_contours([*ops, call("side", "add_line", x1=10, y1=-20, x2=10, y2=20)]))

    def test_coincident_principal_plane_is_reused_for_a_sketch_only(self):
        plane = call("column_plane", "create_reference_plane", reference="Front", angle=25, axis="Axis9")
        sketch = call("column_sketch", "create_sketch", plane={"$result": "column_plane#/plane/name"})
        arguments = plane["arguments"]
        axis = {"column_axis": {"axis": {"name": "Axis9", "reference": "z"}}}
        self.assertEqual("Front", reuse_principal_plane(plane, arguments, [sketch], axis))
        self.assertIsNone(reuse_principal_plane(plane, arguments, [sketch], {}))
        self.assertIsNone(reuse_principal_plane(plane, {**arguments, "offset": 5}, [sketch], axis))
        self.assertIsNone(reuse_principal_plane(plane, arguments, [], axis))
        self.assertEqual("Front", reuse_principal_plane(plane, {"reference": "Front", "offset": 0}, [sketch], {}))

    def test_model_repair_can_correct_a_selection_without_changing_a_dimension(self):
        context = {"tool": "create_extrusion", "arguments": {"sketch_name": "Missing"}, "verifiedSketch": "Existing",
                   "definition": {"name": "create_extrusion", "schema": card("create_extrusion", "sketch_name").input_params}}
        reason = "引用特征树中原有的草图。"
        self.assertEqual({"sketch_name": "Existing"},
                         apply_repair_proposal(context, {"changes": {"sketch_name": "Existing"}, "reason": reason})["arguments"])
        self.assertIsNone(apply_repair_proposal(context, {"changes": {"depth": 1}, "reason": reason}))
        self.assertIsNone(apply_repair_proposal(context, {"changes": {"sketch_name": "Missing"}, "reason": reason}))
        self.assertIsNone(apply_repair_proposal(context, {"changes": {"sketch_name": "Different"}, "reason": reason}))

    async def test_rounding_unit_repair_runs_in_place(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "result.sldprt"
            artifact = root / "result.json"
            catalog = [SimpleNamespace(name=name, description=name, input_params={"type": "object"}) for name in (
                "create_part", "create_extrusion", "add_fillet", "list_ray_hits", "open_model", "close_model", "save_as",
            )]
            client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))
            active = None
            extrusion = 0
            picks = []

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **args):
                nonlocal active, extrusion
                inputs = args.get("input_data", {})
                if name == "create_part":
                    active = "NewPart"
                if name == "open_model":
                    active = inputs["file_path"]
                if name == "close_model":
                    active = None
                if name == "list_open_documents":
                    return {"documents": [{"is_active": True, "path": active}] if active else []}
                if name == "create_extrusion":
                    extrusion += 1
                if name == "list_ray_hits":
                    self.assertEqual({"origin": [0, 16, 0], "direction": [0, -1, 0]}, inputs)
                    return {"hits": [{"on": "face", "id": "F1", "point_mm": [0, 14, 0]}]}
                if name == "add_fillet":
                    self.assertEqual(12, inputs["radius"])
                    picks.extend(inputs["edge_names"])
                    if picks[-1] == "face:0,14,0":
                        raise HTTPException(502, "No face passes through (0, 14000, 0) mm; the nearest is 13986.000 mm away.")
                if name == "save_as":
                    destination = Path(inputs["file_path"])
                    destination.write_bytes(b"part")
                    if not inputs.get("as_copy"):
                        active = str(destination)
                return {"status": "success"}

            suggest = AsyncMock(return_value={"edits": [{"node": "bodyRound", "operation": {"arguments": {
                "input_data": {"radius": 12, "edge_names": ["face_mm:0,14,0"]},
            }}}], "reason": "使用显式毫米坐标选择原目标。"})
            operations = [
                call("newPart", "create_part"), call("bodyExtrude", "create_extrusion"),
                call("bodyRound", "add_fillet", input_data={"radius": 12, "edge_names": ["face:0,14,0"]}),
                call("save", "save_as", input_data={"file_path": {"$output": output.name}}),
            ]
            result = await execute_sequence({"operations": operations, "outputFolder": directory, "outputNames": [output.name]},
                                            artifact, service, tool, AsyncMock(), suggest)
            self.assertEqual(1, extrusion)
            self.assertEqual(["face:0,14,0", "face_mm:0,14,0"], picks)
            self.assertEqual("live", suggest.await_args.args[0]["recoveryMode"])
            self.assertEqual("bodyRound", result["repairs"][0]["step"])

    async def test_rounding_repair_requires_complete_sharp_topology_and_uses_mm_across_copies(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "loft.sldprt"
            source.write_bytes(b"part")
            checkpoint = {"path": str(source), "digest": digest(source)}
            active = None
            edges = [
                {"id": "E1", "faces": ["F1", "F2"], "point_mm": [0, 15, 40], "convexity": "convex"},
                {"id": "E2", "faces": ["F1", "F3"], "point_mm": [0, -15, 30], "convexity": "convex"},
                {"id": "E3", "faces": ["F1", "F1"], "point_mm": [5, 0, 0]},
            ]

            @asynccontextmanager
            async def service(_):
                yield object()

            async def tool(_, name, **params):
                nonlocal active
                if name == "open_model":
                    active = params["input_data"]["file_path"]
                if name == "list_open_documents":
                    return {"documents": [{"path": active, "is_active": True}]}
                if name == "list_bodies":
                    return {"bodies": [{"name": "Loft", "volume_mm3": 3,
                                       "bounding_box_mm": {"min": [-50, -15, -40], "max": [50, 15, 40]}}]}
                if name == "list_edges":
                    return {"edges": edges, "count": len(edges)}
                return {"status": "success"}

            self.assertEqual(["edge_mm:0,15,40", "edge_mm:0,-15,30"],
                             await inspect_sharp_edges(checkpoint, root, service, tool))
            edges[0].pop("convexity")
            self.assertEqual([], await inspect_sharp_edges(checkpoint, root, service, tool))

    async def test_loft_result_reference_repairs_mirror_from_live_results(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "result.sldprt"
            report = root / "result.json"
            operations = [
                call("newPart", "create_part"),
                call("loftBridgeHalf", "create_loft"),
                call("mirrorBridge", "mirror_feature", input_data={
                    "features": [{"$result": "loftBridgeHalf#/feature/name"}], "mirror_plane": "Right Plane",
                }),
                call("save", "save_as", input_data={"file_path": {"$output": output.name}}),
            ]
            names = ("create_part", "create_loft", "mirror_feature", "open_model", "close_model", "save_as")
            cards = [SimpleNamespace(name=name, description=name, input_params={"type": "object"}) for name in names]
            catalog = {row.name: {"name": row.name, "schema": row.input_params} for row in cards}
            with self.assertRaisesRegex(HTTPException, "loftBridgeHalf#/loft/name"):
                validate_sequence(operations, catalog)

            active = None
            lofts = 0
            mirrored = []
            client = SimpleNamespace(list_tools=AsyncMock(return_value=cards))

            @asynccontextmanager
            async def service(_):
                yield client

            async def tool(_, name, **params):
                nonlocal active, lofts
                inputs = params.get("input_data", {})
                if name == "create_part":
                    active = "NewPart"
                if name == "create_loft":
                    lofts += 1
                    return {"loft": {"name": "Loft1"}}
                if name == "open_model":
                    active = inputs["file_path"]
                if name == "list_open_documents":
                    return {"documents": [{"is_active": True, "path": active}]}
                if name == "mirror_feature":
                    mirrored.append(inputs)
                if name == "save_as":
                    Path(inputs["file_path"]).write_bytes(b"part")
                    if not inputs.get("as_copy"):
                        active = inputs["file_path"]
                return {"status": "success"}

            suggest = AsyncMock(return_value={"edits": [{"node": "mirrorBridge", "operation": {"arguments": {
                "input_data": {"mirror_plane": "Right Plane", "features": [{"$result": "loftBridgeHalf#/loft/name"}]},
            }}}], "reason": "使用放样工具实际返回的名称字段。"})
            result = await execute_sequence({"operations": operations, "outputFolder": directory, "outputNames": [output.name]},
                                            report, service, tool, AsyncMock(), suggest)
            self.assertEqual(1, lofts)
            self.assertEqual([{"features": ["Loft1"], "mirror_plane": "Right Plane"}], mirrored)
            self.assertEqual("Loft1", suggest.await_args.args[0]["verifiedResultReference"]["featureName"])
            self.assertEqual("mirrorBridge", result["repairs"][0]["step"])

    def test_simple_wheel_profiles_can_be_repaired_without_changing_dimensions(self):
        sketch = call("sketch", "create_sketch", input_data={"sketch_name": "Wheel", "plane": "Front"})
        close = call("exit", "exit_sketch")
        extrude = call("solid", "create_extrusion", input_data={"sketch_name": "Wheel", "depth": 30, "merge_result": False})
        circles = [call(step, "add_circle", input_data={"center_x": 700, "center_y": 850, "radius": radius})
                   for step, radius in (("outer", 175), ("inner", 145), ("hub", 40))]
        repair = concentric_profile_repair([sketch, *circles, close, extrude], 5, 0)
        self.assertEqual({"replacedBy": "solid"}, repair["hub"])
        self.assertEqual(40, repair["solid"]["island"]["input_data"]["radius"])
        refs = call("measure", "check", feature={"$result": "solid#/extrusion/name"})
        self.assertIsNone(concentric_profile_repair([sketch, *circles, close, extrude, refs], 5, 0))

        rectangles = [call(step, "add_rectangle", input_data=dict(zip(("x1", "y1", "x2", "y2"), coords)))
                      for step, coords in (("left", (555, 838, 700, 862)), ("right", (700, 838, 845, 862)),
                                           ("lower", (688, 705, 712, 850)))]
        ops = [sketch, *rectangles, close, extrude]
        repair = rectangle_profile_repair(ops, 5, 0)
        lines = [line["input_data"] for line in repair["left"]["lines"]]
        self.assertEqual(8, len(lines))
        area = sum(line["x1"] * line["y2"] - line["x2"] * line["y1"] for line in lines) / 2
        self.assertEqual(290 * 24 + 133 * 24, area)
        self.assertIsNone(rectangle_profile_repair(ops, 5, 3))

    def test_numbered_reference_is_allowed_for_an_existing_document(self):
        catalog = {name: {"name": name, "schema": card(name, field).input_params}
                   for name, field in (("open_model", "path"), ("create_sketch", "plane"))}
        self.assertEqual([], validate_sequence([
            call("open", "open_model", path="saved.sldprt"),
            call("sketch", "create_sketch", plane="基准面4"),
        ], catalog))


class OutputOrganizationTests(unittest.TestCase):
    def test_outputs_are_grouped_into_numbered_folders(self):
        plan = {"outputFolder": "W:/对话", "organizeOutputs": True, "outputNames": [
            "壳体.SLDPRT", "总装.SLDASM", "总装.SLDDRW", "总装.pdf",
            "总装.step", "预览.png", "说明.docx", "检查点_1.SLDPRT", "放样体_部分成果_前3步.sldprt",
        ]}
        paths = solidworks_output_paths(plan)
        self.assertEqual({
            "壳体.SLDPRT": "W:/对话/02_零件/壳体.SLDPRT",
            "总装.SLDASM": "W:/对话/03_装配/总装.SLDASM",
            "总装.SLDDRW": "W:/对话/04_工程图/总装.SLDDRW",
            "总装.pdf": "W:/对话/04_工程图/总装.pdf",
            "总装.step": "W:/对话/05_交换文件/总装.step",
            "预览.png": "W:/对话/90_中间文件/预览.png",
            "说明.docx": "W:/对话/01_设计依据/说明.docx",
            "检查点_1.SLDPRT": "W:/对话/90_中间文件/检查点_1.SLDPRT",
            "放样体_部分成果_前3步.sldprt": "W:/对话/90_中间文件/放样体_部分成果_前3步.sldprt",
        }, {name: str(path).replace("\\", "/") for name, path in paths.items()})

    def test_single_part_is_still_grouped_without_assembly(self):
        paths = solidworks_output_paths({"outputFolder": "W:/对话", "organizeOutputs": True,
                                         "outputNames": ["零件.SLDPRT"]})
        self.assertEqual("02_零件", paths["零件.SLDPRT"].parent.name)

    def test_unorganized_plan_keeps_flat_paths(self):
        paths = solidworks_output_paths({"outputFolder": "W:/对话", "outputNames": ["零件.SLDPRT"]})
        self.assertEqual(Path("W:/对话/零件.SLDPRT"), paths["零件.SLDPRT"])

    def test_intermediate_detection_covers_legacy_and_partial_outputs(self):
        self.assertTrue(is_intermediate_output(Path("W:/对话/过程文件/保存点.SLDPRT")))
        self.assertTrue(is_intermediate_output(Path("W:/对话/90_中间文件/母体.SLDPRT")))
        self.assertTrue(is_intermediate_output(Path("W:/对话/放样体_部分成果_前2步.sldprt")))
        self.assertFalse(is_intermediate_output(Path("W:/对话/02_零件/壳体.SLDPRT")))

    def test_primary_delivery_skips_partial_models(self):
        files = ["W:/对话/90_中间文件/放样体_部分成果_前2步.sldprt", "W:/对话/02_零件/放样体.SLDPRT"]
        self.assertEqual(Path("W:/对话/02_零件/放样体.SLDPRT"), primary_solidworks_file(files))
