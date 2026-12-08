
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from starlette.exceptions import HTTPException

from solidworks_tools import execute_sequence, validate_sequence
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
