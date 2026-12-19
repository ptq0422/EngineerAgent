import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_workflow import RadialPart, build_radial_part
from solidworks_evidence import pin_acceptance


class SolidWorksTests(unittest.IsolatedAsyncioTestCase):
    def part(self, hole=12):
        return RadialPart(output_title="轮毂", outer_diameter=150, thickness=20, bore_diameter=60,
                          bolt_pattern={"count": 5, "pitch_diameter": 100, "hole_diameter": hole})

    def test_rejects_holes_crossing_part_profile(self):
        with self.assertRaises(ValidationError):
            self.part(hole=40)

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
        acceptance = pin_acceptance([{"rule": "spec:1", "measure": "bbox_x"}], {
            "spec:1": {"id": "spec:1", "expected": 15.01, "unit": "cm", "tolerance": 0.005,
                       "source": "外径 15.01 cm"},
        })
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "part.sldprt"
            result = await build_radial_part(service, tool, target, part, Path("test.prtdot"), phase,
                                             acceptance_rules=acceptance)
            self.assertEqual(target.read_bytes(), b"solidworks-test")
        self.assertEqual([name for name in calls if name != "get_model_info"], [
            "create_part", "create_sketch", "add_circles", "exit_sketch", "create_extrusion",
            "save_file", "close_model", "open_model", "verify_model", "list_faces", "close_model",
        ])
        self.assertEqual(len(calls), 18)
        self.assertEqual(result["bodies"], 1)
        self.assertEqual(len(result["measuredProfile"]), 7)
        acceptance, = result["modelChecks"]
        check, = [row for row in acceptance["result"]["checks"] if row.get("name") == "spec:1"]
        self.assertEqual((150.1, 150, 0.05), (check["expected"], check["actual"], check["tolerance"]))
        self.assertEqual("fail", acceptance["result"]["verdict"])
        phase.assert_awaited_once_with("verifying")
