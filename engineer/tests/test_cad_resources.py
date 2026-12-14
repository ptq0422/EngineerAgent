import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from starlette.exceptions import HTTPException

from cad_resources import draw_with_resources, scan_resources, select_resources, verify_resources


class CadResourceTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_pattern_on_closed_feature_needs_no_pat_file(self):
        from cad_plan import CadPlanV2, compile_plan, normalize_plan_payload

        plan = CadPlanV2.model_validate(normalize_plan_payload({"features": [{"id": "section", "kind": "rectangle", "geometry": {
            "origin": [0, 0], "width": 120, "height": 240, "hatch_pattern": "ansi31",
        }}]}))
        calls = compile_plan(plan)["calls"]
        select_resources(scan_resources({}), calls)
        verify_resources(calls)
        native = AsyncMock(side_effect=[{"handle": "A"}, {"entities": [{"handle": "B"}]}])
        self.assertEqual(["A", "B"], await draw_with_resources(None, native, "demo", *calls[0]))
        self.assertEqual("ANSI31", native.await_args_list[-1].kwargs["pattern"])
        self.assertNotIn("pattern_file", native.await_args_list[-1].kwargs)

    async def test_nested_resources_are_selected_and_used(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            nested = root / "group" / "detail"
            nested.mkdir(parents=True)
            (nested / "fastener.dwg").write_bytes(b"AC1032")
            pattern = nested / "SAMPLE.pat"
            pattern.write_text("*SAMPLE,Hatch\n45, 0,0, 0,2\n", encoding="ascii")
            (nested / "shared.lin").write_text("*DASHED_SAMPLE,Dashed\nA,3,-1\n", encoding="ascii")
            rows = scan_resources(dict.fromkeys(("components", "patterns", "styling"), str(root)))
            self.assertEqual("group/detail/fastener.dwg", rows["components"][0]["file"])
            args = {"center": [0, 0], "radius": 10, "_hatch": "SAMPLE", "_styling": "DASHED_SAMPLE"}
            calls = [("draw_circle", args)]
            select_resources(rows, calls)
            verify_resources(calls)
            native = AsyncMock(side_effect=[{"handle": "A"}, {}, {"entities": [{"handle": "B"}]}])
            self.assertEqual(["A", "B"], await draw_with_resources(None, native, "demo", *calls[0]))
            self.assertEqual(["draw_circle", "library_linetype_apply", "boundary_create"],
                             [event.args[1] for event in native.await_args_list])
            self.assertEqual(str(pattern), native.await_args_list[-1].kwargs["pattern_file"])
            pattern.write_text("*SAMPLE,Changed\n", encoding="ascii")
            with self.assertRaises(HTTPException) as changed:
                verify_resources(calls)
            self.assertEqual(409, changed.exception.status_code)

    def test_v2_keeps_builtin_hatches_and_pins_custom_runtime_patterns(self):
        from cad_plan import CadPlanV2, compile_plan

        with TemporaryDirectory() as folder:
            root = Path(folder)
            pattern = root / "CUSTOM.pat"
            pattern.write_text("*CUSTOM,Hatch\n45, 0,0, 0,2\n", encoding="ascii")
            plan = CadPlanV2.model_validate({
                "unit": "mm",
                "features": [{"id": "part", "kind": "circle", "geometry": {
                    "center": [0, 0], "radius": 10, "line_style": "LOCAL",
                }}],
            })
            calls = compile_plan(plan)["calls"]
            (root / "style.lin").write_text("*LOCAL,Line\nA,4,-1\n", encoding="ascii")
            rows = scan_resources({"patterns": folder, "styling": folder})
            operations = [{"kind": "hatch", "pattern": "ANSI31"}, {"kind": "hatch", "pattern": "CUSTOM"}]
            select_resources(rows, calls, operations)
            self.assertEqual("LOCAL", calls[0][1]["_styling"]["name"])
            self.assertNotIn("pattern_resource", operations[0])
            self.assertEqual(str(pattern), operations[1]["pattern_resource"]["path"])
            verify_resources(calls, operations)
            pattern.unlink()
            with self.assertRaises(HTTPException):
                verify_resources(calls, operations)
