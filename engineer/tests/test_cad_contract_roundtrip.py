import unittest
from copy import deepcopy

from cad_geometry_checks import compiled_geometry
from cad_plan import normalize_plan
from cad_presentation import _arrange_dimensions
from cad_relations import evaluate_relation, relation_outputs


class PlanRoundtripTests(unittest.TestCase):
    def test_auto_reliefs_use_original_edges_independent_of_winding_or_start_vertex(self):
        from cad_geometry_checks import arc_candidates
        vertices = [[0, 0], [100, 0], [100, 50], [0, 50]]
        for loop in (vertices, vertices[::-1]):
            for i in range(4):
                with self.subTest(loop=loop, start=i):
                    shape = {"points": loop[i:] + loop[:i], "closed": True,
                             "circular_reliefs": [{"circle": "b"}, {"circle": "a", "clearance": 1}]}
                    plan = {"features": [
                        {"id": "body", "kind": "profile", "geometry": shape},
                        {"id": "a", "kind": "circle", "geometry": {"center": [20, 0], "radius": 4}},
                        {"id": "b", "kind": "circle", "geometry": {"center": [80, 0], "radius": 5}},
                    ]}
                    _, compiled = normalize_plan(None, plan)
                    facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
                    body = facts["body"]
                    points = body["vertices"]
                    self.assertEqual(8, len(points))
                    arcs = [j for j, value in enumerate(body["bulges"]) if value]
                    self.assertEqual(2, len(arcs))
                    for j in arcs:
                        apex, = arc_candidates(points[j], points[j + 1], body["bulges"][j], (1.5707963267948966,))
                        self.assertAlmostEqual(5, apex[1])
                    rule = next(rule for rule in compiled["requirements"] if rule["id"] == "relief:body")
                    self.assertEqual({"body", "a", "b"}, set(relation_outputs(rule)))
                    readback = deepcopy(facts)
                    readback["body"]["layer"] = "0"
                    self.assertTrue(evaluate_relation(rule, readback)[0])
                    readback["body"]["bulges"][arcs[0]] = 0
                    self.assertFalse(evaluate_relation(rule, readback)[0])

    def test_ambiguous_impossible_and_explicit_relief_choices(self):
        from cad_geometry_checks import cut_circular_reliefs
        def cut(index, radius):
            return cut_circular_reliefs([[0, 0], [100, 0], [100, 10], [0, 10]], True, [],
                                        [(index, [50, 5], radius, "inside")])
        with self.assertRaisesRegex(ValueError, r"候选为 \[0, 2\]"):
            cut(None, 6)
        with self.assertRaisesRegex(ValueError, "找不到"):
            cut(None, 5)
        with self.assertRaisesRegex(ValueError, "第 1 段不可用"):
            cut(1, 6)
        self.assertNotEqual(cut(0, 6), cut(2, 6))

    def test_malformed_draft_reports_all_broken_containers_together(self):
        with self.assertRaises(ValueError) as error:
            normalize_plan(None, {"features": [{"kind": "hole_pattern", "geometry": 3}],
                                  "annotations": [{"id": "a", "kind": "text", "inputs": ["wrong"]}]})
        for path in ("features.0.id", "features.0.geometry", "annotations.0.inputs"):
            self.assertIn(path, str(error.exception))

    def setUp(self):
        self.plan = {
            "plan_version": 2, "unit": "mm",
            "views": [{"id": "detail", "kind": "detail", "origin": [100, 200], "scale": 2}],
            "features": [{"id": "hole", "kind": "circle", "view": "detail",
                          "geometry": {"center": [30, 20], "radius": 5}}],
            "annotations": [{"id": "offset", "kind": "hole_location_dimension", "axis": "x",
                             "inputs": {"datum": [10, 0], "position": [20, -10]},
                             "parameters": {"feature_refs": ["hole"]}}],
            "requirements": [{"id": "check", "target": "hole", "kind": "circle",
                              "center": [3, 2], "diameter": 1, "unit": "cm"}],
        }

    def test_requirements_survive_serialization_and_detect_shifted_readback(self):
        original = deepcopy(self.plan)
        plan, compiled = normalize_plan(None, self.plan)
        self.assertEqual(original, self.plan)
        self.assertEqual(compiled["calls"], normalize_plan(None, plan.model_dump(mode="json"))[1]["calls"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        rules = {rule["kind"]: rule for rule in compiled["requirements"]}
        circle, location = rules["feature_geometry"], rules["hole_location_relation"]
        self.assertEqual(["hole"], relation_outputs(circle))
        self.assertEqual(["offset", "hole"], relation_outputs(location))
        self.assertEqual(20, facts["offset"]["measurement"])
        for rule in (circle, location):
            self.assertTrue(evaluate_relation(rule, facts)[0])
            self.assertFalse(evaluate_relation(rule, {})[0])
            self.assertFalse(evaluate_relation(rule, {**facts, "hole": {"center": [161, 240], "radius": 10}})[0])
        facts["offset"]["witnesses"][0] = [120, 201]
        self.assertFalse(evaluate_relation(location, facts)[0])
        facts["hole"]["radius"] = 9
        self.assertFalse(evaluate_relation(circle, facts)[0])

    def test_unique_view_and_direct_dimension_shorthand(self):
        del self.plan["features"][0]["view"]
        self.plan["annotations"] = [{"id": "span", "kind": "dimension", "inputs": {
            "points": [[0, 0], [30, 20]], "axis": "x", "position": [0, -10]}}]
        _, compiled = normalize_plan(None, self.plan)
        self.assertEqual(["detail", "detail"], compiled["call_views"])
        self.assertEqual(30, compiled_geometry(compiled["calls"], compiled["call_outputs"])["span"]["measurement"])

    def test_conflicts_and_wrong_diameter_fail_before_execution(self):
        self.plan["annotations"][0]["parameters"]["datum"] = [5, 0]
        with self.assertRaisesRegex(ValueError, "offset.*datum"):
            normalize_plan(None, self.plan)
        self.plan["annotations"].clear()
        self.plan["requirements"][0]["diameter"] = 2
        with self.assertRaisesRegex(ValueError, "check.*实测圆心"):
            normalize_plan(None, self.plan)

    def test_missing_measurements_cannot_turn_into_an_unrelated_feature_group(self):
        self.plan["annotations"] = [{"id": "dim", "kind": "dimension"}]
        with self.assertRaisesRegex(ValueError, "dim.*points"):
            normalize_plan(None, self.plan)

    def test_projection_explains_arc_overrun_without_relaxing_tolerance(self):
        rule = {"kind": "projected_offset_relation", "expected": {"tolerance": 0.1, "spans": [
            {"anchors": ["body:min_x", "line:end"], "axis": "x", "sign": 1, "scale": 2},
            {"anchors": ["line:start", "line:end"], "axis": "x", "sign": 1, "scale": 2}]}}
        facts = {"body": {"vertices": [[0, 0], [0, 20]], "closed": False, "bulges": [-1]},
                 "line": {"start": [0, 0], "end": [40, 0]}}
        passed, detail = evaluate_relation(rule, facts)
        self.assertFalse(passed)
        self.assertIn("body:min_x 的圆弧比顶点外廓多出 5", detail)

    def test_concentric_labels_leave_measurements_and_explicit_text_unchanged(self):
        calls = [("dimension_create", {"kind": "diametric", "points": [[-r, 0], [r, 0]]})
                 for r in (20, 21, 22)]
        calls[-1][1]["text_position"] = [70, 20]
        original = deepcopy(calls)
        _arrange_dimensions(calls, range(3), (-22, -22, 22, 22), 5, 10, move=True)
        self.assertEqual([args["points"] for _, args in original], [args["points"] for _, args in calls])
        self.assertGreater(calls[1][1]["text_position"][0], 21)
        self.assertEqual([70, 20], calls[2][1]["text_position"])
