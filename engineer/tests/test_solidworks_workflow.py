import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_workflow import RadialPart, build_radial_part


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
            if name == "list_bodies":
                return {"count": 1}
            if name == "get_mass_properties":
                return {"mass_properties": {"volume": {"value": part.volume()}}}
            return {"status": "success"}

        phase = AsyncMock()
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "part.sldprt"
            result = await build_radial_part(service, tool, target, part, Path("test.prtdot"), phase)
            self.assertEqual(target.read_bytes(), b"solidworks-test")
        self.assertEqual([name for name in calls if name != "get_model_info"], [
            "create_part", "create_sketch", *(["add_circle"] * 7), "exit_sketch", "create_extrusion",
            "save_file", "close_model", "open_model", "list_bodies", "get_mass_properties", "close_model",
        ])
        self.assertEqual(result["bodies"], 1)
        phase.assert_awaited_once_with("verifying")
