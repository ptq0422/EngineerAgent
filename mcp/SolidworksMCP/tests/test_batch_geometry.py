import unittest
from unittest.mock import AsyncMock

from fastmcp import FastMCP

from solidworks_mcp.tools.batches import Batch, Entity, RoundedPolygon, prepare, register_batch_tools
from solidworks_mcp.tools.tool_boundary import ToolOperationError, ToolRegistrar


class BatchGeometryTests(unittest.IsolatedAsyncioTestCase):
    def test_rounded_polygon_is_closed_and_tangent_across_upper_shell_sections(self):
        vertices = [(-24, -24), (24, -24), (56, -2), (46, 20), (0, 22), (-46, 20), (-56, -2)]
        for radius in (11, 2.2, 0.22):
            rows = RoundedPolygon(vertices=vertices, radius=radius).entities()
            self.assertEqual(len(rows), 14)
            for i in range(0, len(rows), 2):
                line, arc = rows[i].params, rows[i + 1].params
                following = rows[(i + 2) % len(rows)].params
                self.assertEqual((line["x2"], line["y2"]), (arc["start_x"], arc["start_y"]))
                self.assertEqual((arc["end_x"], arc["end_y"]), (following["x1"], following["y1"]))
                self.assertAlmostEqual(
                    (line["x2"] - line["x1"]) * (arc["start_x"] - arc["center_x"])
                    + (line["y2"] - line["y1"]) * (arc["start_y"] - arc["center_y"]), 0.0, places=9,
                )
        with self.assertRaisesRegex(ValueError, "counterclockwise"):
            RoundedPolygon(vertices=list(reversed(vertices)), radius=11).entities()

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

    async def test_sections_reuse_named_zero_offset_plane_in_order(self):
        async def open_sketch(input_data):
            return {"status": "success", "sketch": {"name": input_data.sketch_name, "plane": input_data.plane}}

        mcp = ToolRegistrar(FastMCP("test-sections"))
        create_plane = AsyncMock(return_value={"status": "success", "plane": {"name": "Plane1"}})
        mcp.native_calls.update(create_reference_plane=create_plane, create_sketch=open_sketch,
                                add_line=AsyncMock(return_value={"status": "success"}),
                                exit_sketch=AsyncMock(return_value={"status": "success"}))
        register_batch_tools(mcp)
        entities = [{"tool": "add_line", "params": {"x1": 0, "y1": 0, "x2": 1, "y2": 1}}]
        result = await mcp.native_calls["create_section_profiles"](input_data={"sections": [
            {"plane": {"reference": "Front", "offset": 0}, "sketch_name": "IC_0", "entities": entities},
            {"plane": {"reference": "Front", "offset": 1}, "sketch_name": "IC_p1", "entities": entities},
        ]})
        create_plane.assert_awaited_once()
        self.assertEqual(1, create_plane.call_args.kwargs["input_data"].offset)
        self.assertEqual(["IC_0", "IC_p1"], result["sketch_names"])
        self.assertEqual("Front", result["sections"][0]["sketch"]["plane"])
        self.assertTrue(result["sections"][0]["plane"]["reused"])
