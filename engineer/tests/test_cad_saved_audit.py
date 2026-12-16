from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_plan import normalize_plan
from cad_plan_audit import planning_outcome, startup_attempts, verify_dwg
from cad_geometry_checks import compiled_geometry


class SavedAuditTests(unittest.IsolatedAsyncioTestCase):
    def test_startup_separates_retries_from_display_and_preserves_unknown_history(self):
        start = dict(kind="mcp", name="acad_start", status="done")
        add = dict(kind="mcp", name="drawing_new", status="done")
        runs = [
            dict(id="planning", events=[start]),
            dict(id="one", status="failed", events=[dict(start, cadStartup="launch", status="failed")]),
            dict(id="two", status="done", events=[dict(start, cadStartup="wait"), add,
                                                   dict(start, cadStartup="reuse")]),
            dict(id="legacy", status="done", events=[start, add]),
        ]
        for history in (runs, {r["id"]: r for r in runs}):
            attempts = startup_attempts({"activityRuns": history})
            self.assertEqual([("冷启动", 0, "failed"), ("等待已有进程", 1, "done"), ("未知", 1, "done")],
                             [(mode, count, state) for mode, _, count, state in attempts])

    def test_planning_outcomes_separate_revision_and_initial_attempts(self):
        events = [{"name": "create_drawing", "status": "rejected"},
                  {"name": "patch_drawing_draft", "status": "done"}]
        self.assertEqual("修正后通过", planning_outcome(events))
        self.assertEqual("无提交记录", planning_outcome(events, revision=True))
        events.append({"name": "resize_hosted_opening", "status": "done"})
        self.assertEqual("首次通过", planning_outcome(events, revision=True))
        self.assertEqual("待澄清", planning_outcome([{"name": "clarify_cad", "status": "done"}]))
        self.assertEqual("未通过", planning_outcome(events[:1]))

    async def test_unanchored_native_dimension_rejects_wrong_witnesses_axis_value_and_override(self):
        _, compiled = normalize_plan(None, {
            "features": [{"id": "outline", "kind": "line", "geometry": {"points": [[0, 0], [60, 0]]}}],
            "annotations": [{"id": "span", "kind": "rotated_dimension",
                             "parameters": {"points": [[0, 0], [60, 0], [30, -8]], "rotation": 0}}]})
        rules = compiled["requirements"]
        self.assertEqual(["native:span"], [r["id"] for r in rules if r["kind"] == "native_linear_dimension"])
        plan = {"requirements": rules, "calls": compiled["calls"], "callOutputs": compiled["call_outputs"]}
        facts = compiled_geometry(plan["calls"], plan["callOutputs"])
        with TemporaryDirectory() as root:
            path = Path(root) / "drawing.dwg"
            path.touch()
            result = {"verified": True, "savedPath": str(path), "geometryHandles": [["span", "F"], ["outline", "A"]]}
            task = {"plan": plan, "result": result}
            saved = {"A": facts["outline"], "F": facts["span"]}
            with patch("cad_plan_audit.read_saved_geometry", return_value=saved):
                self.assertEqual("passed", (await verify_dwg(task))[0])
                for patch_value in ({"witnesses": [[0, 1], [60, 1]]}, {"axis": "y"}, {"measurement": 55},
                                    {"text_override": "60"}, {"plane_z": None}):
                    with self.subTest(patch_value):
                        saved["F"] = {**facts["span"], **patch_value}
                        status, detail = await verify_dwg(task)
                        self.assertEqual("failed", status)
                        self.assertIn("native:span", detail)
                plan["requirements"] = [r for r in rules if r["id"] != "native:span"]
                self.assertEqual("failed", (await verify_dwg(task))[0])
                result["geometryHandles"] = [["outline", "A"]]
                self.assertEqual("unavailable", (await verify_dwg(task))[0])

    async def test_historical_double_door_requires_both_leaves_and_arcs(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "old.dwg"
            path.touch()
            plan = {"planV2": {"features": [{"id": "door", "kind": "door_opening",
                    "geometry": {}, "properties": {"leaf_count": 2}}]},
                    "requirements": [{"kind": "generated_geometry", "id": "hosted:door",
                        "expected": {"entities": [{"id": "door.leaf", "geometry": {
                            "start": [0, 0], "end": [0, 900]}}]}}]}
            result = {"savedPath": str(path), "verified": True, "geometryHandles": [["door.leaf", "F"]]}
            with patch("cad_plan_audit.read_saved_geometry", return_value={"F": {"start": [0, 0], "end": [0, 900]}}):
                status, reason = await verify_dwg({"plan": plan, "result": result})
                self.assertEqual("failed", status)
                self.assertIn("双开", reason)

    async def test_audit_uses_original_handles_and_current_file(self):
        _, plan = normalize_plan(None, {"features": [
            {"id": name, "kind": "circle", "geometry": {"radius": radius, "center": [0, 0]}}
            for name, radius in (("rim.outer", 10), ("rim.inner", 8))]})
        with TemporaryDirectory() as root:
            path = Path(root) / "part.dwg"
            result = {"savedPath": str(path), "verified": True}
            task = {"plan": plan, "result": result}
            self.assertEqual("unavailable", (await verify_dwg(task))[0])
            result["geometryHandles"] = [["rim.inner", "42"], ["rim.outer", "A1"]]
            self.assertEqual("unavailable", (await verify_dwg(task))[0])
            path.touch()
            saved = {"A1": {"center": [0, 0], "radius": 10}, "42": {"center": [0, 0], "radius": 8}}
            with patch("cad_plan_audit.read_saved_geometry", return_value=saved) as reader:
                self.assertEqual("passed", (await verify_dwg(task))[0])
                reader.assert_awaited_once_with(path, {"42", "A1"})
                saved["42"]["center"][0] = 0.25
                status, detail = await verify_dwg(task)
                self.assertEqual("failed", status)
                self.assertIn("concentric:rim.outer", detail)
                self.assertIn("design:rim.outer", detail)
                del saved["42"]
                self.assertEqual("failed", (await verify_dwg(task))[0])
                result["geometryHandles"].pop()
                self.assertEqual("failed", (await verify_dwg(task))[0])
                self.assertTrue(result["verified"])
