"""Regression tests for the workbench's read-only SolidWorks session."""
import asyncio
import json
import unittest
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.exceptions import HTTPException

from file_preview import render_preview
from solidworks_acceptance import SolidWorksAcceptanceRequest, run_operation
from sw_preview_session import PreviewSessions


def glb():
    scene = json.dumps({"scenes": [{}], "meshes": [{"primitives": [{}]}],
                        "accessors": [{"bufferView": 0}], "bufferViews": [{"byteLength": 4}]}).encode()
    scene += b" " * (-len(scene) % 4)
    return (b"glTF" + (2).to_bytes(4, "little") + (len(scene) + 32).to_bytes(4, "little")
            + len(scene).to_bytes(4, "little") + b"JSON" + scene + b"\x04\0\0\0BIN\0data")


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "example.sldasm"
        self.part = self.path.with_suffix(".sldprt")
        for path in (self.path, self.part):
            path.write_bytes(b"v1")
        self.calls = Counter()
        self.docs = []
        self.pool = PreviewSessions()
        for module in ("file_preview", "solidworks_acceptance"):
            self.enterContext(patch(module + ".PREVIEWS", self.pool))
        self.addAsyncCleanup(self.pool.shutdown)

    @asynccontextmanager
    async def service(self, name):
        self.calls["connect"] += 1
        try:
            yield object()
        finally:
            self.calls["disconnect"] += 1

    def doc(self, path):
        return dict(path=str(path), is_active=True, dirty=False, stamp=1, configuration="A")

    async def tool(self, client, name, input_data=None):
        self.calls[name] += 1
        if name == "list_open_documents":
            return {"documents": [dict(d) for d in self.docs]}
        if name == "open_model":
            self.docs = [self.doc(input_data["file_path"])]
        elif name == "close_model":
            self.docs.clear()
        elif name.startswith("export_"):
            Path(input_data["file_path"]).write_bytes(glb() if name == "export_glb" else bytes(90))
        elif name == "list_components":
            return {"instances": [{"name": "轴-1", "file_path": str(self.part), "configuration": "A"}]}
        elif name == "inspect_component":
            return {"data": {"name": input_data["component"], "file_path": str(self.part), "dimensions": []}}
        else:
            raise AssertionError(name)
        return {}

    async def preview(self):
        return await render_preview(self.path, self.service, self.tool)

    async def inspect(self, name="轴-1"):
        body = SolidWorksAcceptanceRequest(path=str(self.path), op="inspect", component=name)
        return await run_operation(body, self.service, self.tool)

    async def test_one_open_embedded_inventory_and_cached_selections(self):
        a, b = await asyncio.gather(self.preview(), self.preview())
        self.assertEqual(a.body, b.body)
        self.assertEqual(len(a.body), int.from_bytes(a.body[8:12], "little"))
        size = int.from_bytes(a.body[12:16], "little")
        meta = json.loads(a.body[20:20 + size])["scenes"][0]["extras"]["swInstances"]
        self.assertEqual(meta, [{"name": "轴-1", "configuration": "A"}])
        self.assertTrue(a.body.endswith(b"data"))
        for name in ("轴-1", "轴-2", "轴-1"):
            self.assertEqual(name, (await self.inspect(name))["name"])
        self.assertEqual(2, self.calls["inspect_component"])
        for key in ("connect", "open_model", "export_glb", "list_components"):
            self.assertEqual(1, self.calls[key])
        await self.pool.shutdown()
        self.assertEqual(1, self.calls["close_model"])
        await self.preview()
        await self.inspect()
        self.assertEqual(1, self.calls["open_model"])

    async def test_disk_versions_and_configuration(self):
        await self.preview()
        await self.inspect()
        self.part.write_bytes(b"changed")
        await self.inspect()
        self.path.write_bytes(b"changed")
        await self.preview()
        self.docs[0]["configuration"] = "B"
        await self.preview()
        self.assertEqual(3, self.calls["export_glb"])
        self.assertEqual(2, self.calls["inspect_component"])

    async def test_user_documents_and_unsaved_edits(self):
        self.docs = [self.doc(self.path)]
        await self.preview()
        self.docs[0]["dirty"] = True
        await self.preview()
        await self.pool.shutdown()
        self.assertEqual(2, self.calls["export_glb"])
        self.assertEqual(0, self.calls["close_model"])

    async def test_user_switched_document(self):
        await self.preview()
        self.docs = [self.doc(self.part)]
        with self.assertRaises(HTTPException):
            await self.inspect()
        self.assertEqual(0, self.calls["inspect_component"])
        self.assertEqual(0, self.calls["close_model"])

    async def test_idle_and_preemption(self):
        self.pool.idle = 0.02
        await self.preview()
        await asyncio.wait_for(asyncio.shield(self.pool.owner), 1)
        self.assertEqual(1, self.calls["disconnect"])
        self.pool.idle = 60
        await self.inspect()
        self.pool.release()
        await asyncio.wait_for(asyncio.shield(self.pool.owner), 1)
        self.assertEqual(2, self.calls["disconnect"])
