import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad_geometry_checks import compiled_geometry
from cad_plan import normalize_plan
from cad_plan_revision import active_create_task, plan_opening_revision
from cad_relations import evaluate_relation


class HostedOpeningTests(unittest.TestCase):
    def test_file_list_open_uses_the_same_revision_plan_as_the_artifact_card(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "drawings" / "layout.dwg"
            output.parent.mkdir()
            output.touch()
            artifact = "205797a1-41ec-4924-80b1-f50eb6dac6cb"
            task = {"status": "completed", "kind": "create", "result": {"cadId": artifact, "savedPath": str(output)}}
            self.assertIs(active_create_task([task], artifact, workspace_path=folder), task)
            self.assertIs(active_create_task([task], "drawings/layout.dwg", workspace_path=folder), task)
            self.assertIsNone(active_create_task([task], "../drawings/layout.dwg", workspace_path=folder))

    def setUp(self):
        self.plan = {"views": [{"id": "plan", "kind": "top"}], "features": [
            {"id": "wall", "kind": "wall", "view": "plan",
             "geometry": {"points": [[0, 0], [5600, 0]], "thickness": 200}},
            {"id": "door", "kind": "door_opening", "view": "plan", "properties": {"name": "活动室门"},
             "geometry": {"wall": "wall", "offset": 1000, "width": 900, "hinge": "end", "swing": "left"}},
            {"id": "window", "kind": "window_opening", "view": "plan",
             "geometry": {"wall": "wall", "offset": 3000, "width": 850}},
        ], "operations": [{"id": "wall_length", "kind": "anchored_dimension", "inputs": {
            "anchors": ["wall.start_cap:start", "wall.end_cap:start"]}, "parameters": {"axis": "x"}}]}

    def test_cut_wall_swing_and_native_dimension_follow_one_opening_definition(self):
        plan, compiled = normalize_plan(None, self.plan)
        self.assertEqual([feature.kind for feature in plan.features], ["wall", "door_opening", "window_opening"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual(facts["wall.left_1"]["end"], [1000, 100])
        self.assertEqual(facts["wall.left_2"]["start"], [1900, 100])
        self.assertEqual(facts["door.leaf"]["end"], [1900, 1000])
        self.assertLess(facts["door.swing"]["bulges"][0], 0)
        self.assertEqual(facts["door.width"]["measurement"], 900)
        self.assertEqual(facts["wall_length"]["measurement"], 5600)
        self.assertEqual(facts["window.glazing_a"]["end"][0], 3850)
        rule = next(rule for rule in compiled["requirements"] if rule["id"] == "hosted:door")
        self.assertTrue(evaluate_relation(rule, facts)[0])
        facts.pop("door.swing")
        self.assertFalse(evaluate_relation(rule, facts)[0])

    def test_revision_holds_hinge_and_updates_wall_symbol_and_native_dimension(self):
        plan, _ = normalize_plan(None, self.plan)
        saved = {"planV2": plan.model_dump(), "geometry": {"sheet": None}, "outputTitle": "平面图"}
        payload = plan_opening_revision({"plan": saved}, {"taskId": "base"}, "door", 1000, "default")
        facts = compiled_geometry(payload["calls"], payload["callOutputs"])
        self.assertEqual(facts["door.leaf"]["start"], [1900, 100])
        self.assertEqual(facts["door.leaf"]["end"], [1900, 1100])
        self.assertEqual(facts["wall.left_1"]["end"], [900, 100])
        self.assertEqual(facts["wall.left_2"]["start"], [1900, 100])
        self.assertEqual(facts["door.width"]["measurement"], 1000)
        self.assertEqual(saved["planV2"]["features"][1]["geometry"]["width"], 900)

    def test_rejects_overlapping_openings_and_wall_blocking_the_cut(self):
        window = self.plan["features"][2]
        window["geometry"]["offset"] = 1800
        with self.assertRaisesRegex(ValueError, "重叠"):
            normalize_plan(None, self.plan)
        window["geometry"]["offset"] = 3000
        self.plan["features"].append({"id": "blocking", "kind": "wall", "view": "plan",
            "geometry": {"points": [[1400, -1000], [1400, 1000]], "thickness": 120}})
        with self.assertRaisesRegex(ValueError, "挡住"):
            normalize_plan(None, self.plan)
