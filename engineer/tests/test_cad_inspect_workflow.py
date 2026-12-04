import asyncio
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class ReadOnlyCadWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_workflow_is_read_only_and_returns_source_snapshot(self):
        from cad_inspect_workflow import inspect_cad_workflow

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.dwg"
            source.write_bytes(b"AC1032read-only-fixture")
            operations = []

            @asynccontextmanager
            async def service(_):
                yield object()

            async def tool(_, name, /, **arguments):
                operations.append((name, arguments))
                if name == "acad_start":
                    return {"status": "ready"}
                if name == "drawing_open":
                    return {"path": arguments["path"]}
                if name == "system_variable":
                    return {"value": 4}
                if name == "layer_list":
                    return {"active": "0", "layers": [{"name": "0", "visible": True}]}
                if name == "drawing_entity_catalog":
                    return {
                        "entities": [{"handle": "A1", "type": "AcDbCircle", "radius": 10}],
                        "matched_count": 1,
                        "truncated": False,
                    }
                if name == "drawing_close":
                    return {"closed": "source"}
                raise AssertionError(f"unexpected tool: {name}")

            result = await inspect_cad_workflow(service, tool, root, source, max_entities=10)

            self.assertTrue(result["readOnly"])
            self.assertEqual("ACDbCircle".lower(), result["entities"][0]["type"].lower())
            self.assertEqual(1, result["entityCount"])
            self.assertEqual(4, result["unitCode"])
            self.assertIn("drawing_entity_catalog", [name for name, _ in operations])
            self.assertNotIn("drawing_save", [name for name, _ in operations])
            self.assertNotIn("draw_circle", [name for name, _ in operations])


if __name__ == "__main__":
    asyncio.run(unittest.main())
