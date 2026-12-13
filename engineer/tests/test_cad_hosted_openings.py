import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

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

    def test_double_door_properties_become_geometry_and_survive_resize(self):
        self.plan["features"][1]["properties"]["leaf_count"] = 2
        self.plan["features"][2]["geometry"]["sill_height"] = 900
        plan, compiled = normalize_plan(None, self.plan)
        self.assertEqual(2, plan.features[1].geometry["leaf_count"])
        self.assertEqual(900, plan.features[2].properties["sill_height"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual(facts["door.swing"]["vertices"][0], facts["door.swing_2"]["vertices"][0])
        self.assertEqual(facts["door.swing"]["bulges"][0], -facts["door.swing_2"]["bulges"][0])
        saved = {"planV2": plan.model_dump(), "geometry": {}, "outputTitle": "平面图"}
        revised = plan_opening_revision({"plan": saved}, {}, "door", 1200, "default")
        facts = compiled_geometry(revised["calls"], revised["callOutputs"])
        self.assertEqual([1900, 700], facts["door.leaf"]["end"])
        self.assertEqual([700, 700], facts["door.leaf_2"]["end"])
        self.assertEqual(1200, facts["door.width"]["measurement"])
        check = next(rule for rule in revised["requirements"] if rule["id"] == "hosted:door")
        self.assertTrue(evaluate_relation(check, facts)[0])
        del facts["door.swing_2"]
        self.assertFalse(evaluate_relation(check, facts)[0])

    def test_invalid_or_conflicting_door_fields_explain_the_problem(self):
        door = self.plan["features"][1]
        door["geometry"]["leaf_count"] = 3
        with self.assertRaisesRegex(ValueError, "leaf_count"):
            normalize_plan(None, self.plan)
        door["properties"]["leaf_count"] = 2
        with self.assertRaisesRegex(ValueError, "不一致"):
            normalize_plan(None, self.plan)
        del door["properties"]["leaf_count"]
        del door["geometry"]["leaf_count"]
        self.plan["features"][2]["geometry"]["unknown"] = 9
        with self.assertRaisesRegex(ValueError, "window.*unknown"):
            normalize_plan(None, self.plan)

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
        saved["drawingParameters"] = [{"id": "window_width", "bindings": [
            {"path": "features.window.geometry.width", "value": 850, "unit": "mm"}]}]
        with self.assertRaisesRegex(ValueError, "window_width"):
            plan_opening_revision({"plan": saved}, {}, "window", 900, "default")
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

    def test_large_hosted_expansion_does_not_consume_the_design_feature_budget(self):
        plan = {"features": [
            {"id": f"wall_{index}", "kind": "wall",
             "geometry": {"points": [[0, index * 300], [1000, index * 300]], "thickness": 100}}
            for index in range(55)
        ]}
        authored, compiled = normalize_plan(None, plan)
        self.assertEqual(55, len(authored.features))
        self.assertEqual(220, len(compiled["calls"]))
        self.assertEqual([60, 60, 60, 40], [stage["entity_count"] for stage in compiled["stages"]])
        authored_features = [{"id": f"line_{index}", "kind": "line",
                              "geometry": {"points": [[0, 0], [100, 0]]}} for index in range(201)]
        with self.assertRaisesRegex(ValidationError, "at most 200"):
            normalize_plan(None, {"features": authored_features})

    def test_one_region_drives_door_swing_and_component_placement_checks(self):
        self.plan["features"].append({"id": "room", "kind": "region", "view": "plan",
            "geometry": {"points": [[0, 100], [5600, 100], [5600, 2000], [0, 2000]]}})
        door = self.plan["features"][1]["geometry"]
        door.pop("swing")
        door["opens_into"] = "room"
        insert = {"id": "equipment", "kind": "component_insert", "inputs": {"region": "room"},
                  "parameters": {"component_id": "a" * 24, "position": [3800, 1500]}}
        self.plan["operations"].append(insert)

        plan, compiled = normalize_plan(None, self.plan)
        self.assertEqual(compiled, normalize_plan(None, plan)[1])
        self.assertNotIn("room", compiled["call_outputs"])
        self.assertNotIn("room", compiled["view_outputs"]["plan"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual([1900, 1000], facts["door.leaf"]["end"])
        rules = {rule["id"]: rule for rule in compiled["requirements"]}
        for check, output, point in (("inside:door.leaf", "door.leaf", "end"),
                                     ("inside:equipment", "equipment", "insertion_point")):
            self.assertTrue(evaluate_relation(rules[check], facts)[0])
            changed = {**facts, output: {**facts[output], point: [3800, -500]}}
            self.assertFalse(evaluate_relation(rules[check], changed)[0])
        self.assertEqual("room", next(feature.geometry["opens_into"] for feature in plan.features if feature.id == "door"))

        insert["parameters"]["position"] = [3800, -500]
        with self.assertRaisesRegex(ValueError, "未落入 room"):
            normalize_plan(None, self.plan)
        insert["parameters"]["position"] = [3800, 1500]
        door["swing"] = "right"
        with self.assertRaisesRegex(ValueError, "swing 与 opens_into"):
            normalize_plan(None, self.plan)

        door.pop("swing")
        self.plan["requirements"] = [
            {"id": "door_present", "kind": "feature_presence_relation", "target": "door",
             "expected": {"entity_type": "door_opening"}},
            {"id": "component_count", "kind": "feature_count", "target": "equipment", "expected": {"count": 1}},
            {"id": "component_inside", "kind": "anchor_containment_relation",
             "expected": {"anchor": "equipment:insertion_point", "boundary": "room"}},
        ]
        _, compiled = normalize_plan(None, self.plan)
        rules = {rule["id"]: rule for rule in compiled["requirements"]}
        self.assertEqual("generated_geometry", rules["door_present"]["kind"])
        self.assertEqual(["equipment"], rules["component_count"]["expected"]["members"])
        self.assertNotIn("inside:equipment", rules)
        self.assertIn("component_inside", rules)
