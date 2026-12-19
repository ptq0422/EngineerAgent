import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_workflow import RadialPart, build_radial_part
import solidworks_acceptance_workflow as acceptance


class SolidWorksTests(unittest.IsolatedAsyncioTestCase):
    def part(self, hole=12):
        return RadialPart(output_title="轮毂", outer_diameter=150, thickness=20, bore_diameter=60,
                          bolt_pattern={"count": 5, "pitch_diameter": 100, "hole_diameter": hole})

    def test_rejects_holes_crossing_part_profile(self):
        with self.assertRaises(ValidationError):
            self.part(hole=40)

    async def test_independent_acceptance_can_compare_whole_model_extents(self):
        @asynccontextmanager
        async def document(path, _service, _tool):
            async def call(name):
                return {
                    "get_mass_properties": {"mass_properties": {}},
                    "get_custom_properties": {},
                    "list_model_dimensions": {},
                    "verify_model": {"measured": {"bounding_box_mm": {"size": [20, 30, 40]}}},
                }[name]
            yield call, path, path.parent

        async def expectations(_context, inventory):
            self.assertTrue({"bbox_x", "bbox_y", "bbox_z"} <= set(inventory[0]["parameters"]))
            return "test-model", [acceptance.Expectation(parameter="bbox_x", expected="2", unit="cm")]

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "part.sldprt"
            target.touch()
            body = acceptance.AcceptanceWorkflowRequest(user_id=uuid4(), path=str(target),
                messages=[{"role": "user", "content": "X 方向总长 2 cm"}])
            with (patch.object(acceptance, "solidworks_document", document),
                  patch.object(acceptance, "search_knowledge", AsyncMock(return_value={"hits": []})),
                  patch.object(acceptance, "_expectations", expectations)):
                result = await acceptance.run_acceptance(body, None, None)
        row, = result["rows"]
        self.assertEqual(("2", "cm", 20, "mm", "pass"),
                         (row["expected"], row["unit"], row["actual"], row["actual_unit"], row["verdict"]))

    async def test_saves_reopens_and_checks_single_solid(self):
        part = self.part()
        calls = []
        active = None

        @asynccontextmanager
        async def service(name):
            self.assertEqual("solidworks", name)
            yield object()

        async def tool(_, name, /, input_data=None):
            nonlocal active
            calls.append(name)
            if name == "create_part":
                self.assertTrue(input_data["name"].startswith("EngineerAgent-"))
                active = Path("Part1")
                return {"part": {"name": active.name}}
            if name == "get_model_info":
                return {"model_info": {"title": active.name, "path": str(active) if active.is_absolute() else ""}}
            if name == "save_file":
                active = Path(input_data["file_path"])
                active.write_bytes(b"solidworks-test")
            if name == "open_model":
                active = Path(input_data["file_path"])
            if name == "add_circles":
                self.assertEqual(input_data["document"], active.name)
                self.assertEqual(
                    [(c["center_x"], c["center_y"], c["radius"]) for c in input_data["circles"]],
                    list(part.circles()),
                )
            if name == "verify_model":
                self.assertEqual(input_data["bounding_box_mm"], [150, 150, 20])
                self.assertEqual(input_data["volume_mm3"], part.volume())
                return {"verdict": "pass", "measured": {"solid_body_count": 1,
                        "volume_mm3": part.volume(), "bounding_box_mm": {"size": [150, 150, 20]}}}
            if name == "list_faces":
                return {"faces": [
                    {"axis_point_mm": [x, y, 0], "radius_mm": radius, "axis": [0, 0, 1],
                     "role": "hole" if i else "boss", "box_mm": [0, 0, 0, 0, 0, 20]}
                    for i, (x, y, radius) in enumerate(part.circles())
                ]}
            return {"status": "success"}

        phase = AsyncMock()
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "part.sldprt"
            result = await build_radial_part(service, tool, target, part, Path("test.prtdot"), phase)
            self.assertEqual(target.read_bytes(), b"solidworks-test")
        self.assertEqual([name for name in calls if name != "get_model_info"], [
            "create_part", "create_sketch", "add_circles", "exit_sketch", "create_extrusion",
            "save_file", "close_model", "open_model", "verify_model", "list_faces", "close_model",
        ])
        self.assertEqual(len(calls), 18)
        self.assertEqual(result["bodies"], 1)
        self.assertEqual(len(result["measuredProfile"]), 7)
        phase.assert_awaited_once_with("verifying")
