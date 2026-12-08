
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from starlette.exceptions import HTTPException

from engineering_tasks import digest
from solidworks_tools import execute_sequence, fetch_catalog, planning_tool_names, search_catalog, validate_sequence
from workflow_intent import workflow_intent


def card(name, argument=None):
    return SimpleNamespace(name=name, description=name, input_params={
        "type": "object", "properties": {argument: {"type": "string"}} if argument else {},
        "required": [argument] if argument else [], "additionalProperties": False,
    })


def call(step, tool, **arguments):
    return {"id": step, "tool": tool, "arguments": arguments}


class SolidWorksToolTests(unittest.IsolatedAsyncioTestCase):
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

    def test_solidworks_engineering_drawing_stays_in_native_workflow(self):
        self.assertEqual(((), False), workflow_intent("请用 SolidWorks 建模并生成工程图", False))
        self.assertEqual((("solidworks", "cad"), True), workflow_intent("先生成 SLDASM，再生成 AutoCAD 二维图纸", False))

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
                        raise ConnectionResetError("Connection reset")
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

    async def test_continuation_uses_copy_of_previous_checkpoint(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "previous.sldprt"
            source.write_bytes(b"original")
            opened = None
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
                    self.assertNotEqual(source, opened)
                    self.assertEqual(b"original", opened.read_bytes())
                    opened.write_bytes(b"updated")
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

    def test_numbered_reference_is_allowed_for_an_existing_document(self):
        catalog = {name: {"name": name, "schema": card(name, field).input_params}
                   for name, field in (("open_model", "path"), ("create_sketch", "plane"))}
        self.assertEqual([], validate_sequence([
            call("open", "open_model", path="saved.sldprt"),
            call("sketch", "create_sketch", plane="基准面4"),
        ], catalog))
