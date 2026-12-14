import unittest
from unittest.mock import AsyncMock

from solidworks_mcp.tools.batches import Batch, Entity, prepare
from solidworks_mcp.tools.tool_boundary import ToolOperationError


class BatchGeometryTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_failure_retains_substeps_and_does_not_replay(self):
        line = AsyncMock(side_effect=[{"status": "success", "line": {"id": "L1"}},
                                      {"status": "error", "message": "bad edge"}])
        batch = Batch({"add_line": line})
        entities = [Entity(tool="add_line", node=f"d{i}", params=dict(x1=i, y1=0, x2=i+1, y2=0))
                    for i in range(3)]
        with self.assertRaises(ToolOperationError) as error:
            await batch.draw(prepare(entities))
        self.assertEqual(2, line.await_count)
        self.assertEqual("d1", error.exception.data["node"])
        self.assertEqual("L1", error.exception.data["completed"][0]["result"]["line"]["id"])

    async def test_profile_uses_native_name_without_rename(self):
        batch = Batch({"create_sketch": AsyncMock(return_value={"status": "success", "sketch": {"name": "Sketch7"}}),
                       "exit_sketch": AsyncMock(return_value={"status": "success"})})
        self.assertEqual("Sketch7", (await batch.profile({"plane": "Front"}, []))["name"])
