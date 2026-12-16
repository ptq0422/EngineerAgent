import copy
import math
import unittest

from cad_geometry_checks import compiled_geometry
from cad_plan import normalize_plan
from cad_relations import evaluate_relation, relation_outputs
from engineering_parameters import DrawingParameter, bind_plan_parameters, resolve_source_parameters


class SpatialRelationTests(unittest.TestCase):
    def test_contact_with_circle_tracks_live_radius_in_view_units(self):
        plan = self.rings()
        plan["features"].append(dict(id="lug", kind="circle", view="face",
                                     geometry=dict(center=[3, 0], radius=0.25)))
        plan["requirements"] = [dict(id="pitch", kind="anchor_contact_relation",
                                     expected=dict(anchor="lug:center", circle="c", tolerance=0.1))]
        _, compiled = normalize_plan(None, plan)
        rule = next(r for r in compiled["requirements"] if r["id"] == "pitch")
        self.assertEqual({"lug", "c"}, set(relation_outputs(rule)))
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        for delta, passes in [(0.15, True), (0.3, False), (-0.3, False)]:
            shifted = copy.deepcopy(facts)
            shifted["c"]["radius"] += delta
            self.assertEqual(passes, evaluate_relation(rule, shifted)[0])
        del facts["c"]
        self.assertFalse(evaluate_relation(rule, facts)[0])
        plan["requirements"][0]["expected"]["segment"] = ["a:center", "b:center"]
        with self.assertRaisesRegex(ValueError, "segment"):
            normalize_plan(None, plan)

    def test_slot_center_on_pitch_circle_survives_plan_roundtrip(self):
        from cad_plan import CadPlanV2
        plan = self.rings()
        plan["features"].append(dict(id="slot", kind="profile", view="face",
            geometry=dict(points=[[2.5, -1], [3.5, -1], [3.5, 1], [2.5, 1]],
                          closed=True, bulges=[1, 0, 1, 0])))
        plan["requirements"] = [dict(id="pitch", kind="anchor_contact_relation",
                                     expected=dict(anchor="slot:bounds_center", circle="c"))]
        saved = normalize_plan(None, plan)[0].model_dump(mode="json")
        features = {f["id"]: f["geometry"] for f in saved["features"]}
        features["c"]["radius"] = 4
        with self.assertRaisesRegex(ValueError, "slot:bounds_center"):
            normalize_plan(None, CadPlanV2.model_validate(saved))
        for point in features["slot"]["points"]:
            point[0] += 1
        normalize_plan(None, CadPlanV2.model_validate(saved))
        saved["requirements"][0]["expected"]["circle"] = "slot"
        with self.assertRaisesRegex(ValueError, "必须是圆"):
            normalize_plan(None, CadPlanV2.model_validate(saved))

    def rings(self):
        return {"views": [{"id": "face", "kind": "front", "origin": [100, 20], "scale": 2}],
                "features": [{"id": name, "kind": "circle", "view": "face",
                              "geometry": {"center": [0, 0], "radius": radius}}
                             for radius, name in enumerate(("a", "b", "c"), 1)]}

    def test_auto_concentric_and_geometry_checks_detect_different_faults(self):
        _, compiled = normalize_plan(None, self.rings())
        rules = {r["id"]: r for r in compiled["requirements"]}
        relation, design = rules["concentric:a"], rules["design:a"]
        self.assertEqual(["a", "b", "c"], relation_outputs(relation))
        geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        for item in geometry.values():
            item["center"][0] += 4
        self.assertTrue(evaluate_relation(relation, geometry)[0])
        self.assertFalse(evaluate_relation(design, geometry)[0])
        geometry["c"]["center"][1] += 0.5
        self.assertFalse(evaluate_relation(relation, geometry)[0])
        del geometry["b"]
        self.assertFalse(evaluate_relation(relation, geometry)[0])
        self.assertFalse(evaluate_relation(design, geometry)[0])

    def test_declared_concentric_checks_all_pairs_in_model_units(self):
        plan = self.rings()
        plan["requirements"] = [{"kind": "concentric_relation", "id": "axis",
                                 "expected": {"circles": ["c", "a", "b"], "tolerance": 0.1}}]
        _, compiled = normalize_plan(None, plan)
        rule, = [r for r in compiled["requirements"] if r["kind"] == "concentric_relation"]
        self.assertEqual("axis", rule["id"])
        flat = copy.deepcopy(plan)
        item = flat["requirements"][0]
        item.update(item.pop("expected"))
        self.assertEqual(compiled["requirements"], normalize_plan(None, flat)[1]["requirements"])
        geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        geometry["a"]["center"][0] -= 0.15
        self.assertTrue(evaluate_relation(rule, geometry)[0])
        geometry["b"]["center"][0] += 0.15
        self.assertFalse(evaluate_relation(rule, geometry)[0])
        plan["features"][1]["geometry"]["center"][0] = 0.2
        with self.assertRaisesRegex(ValueError, "最大圆心距"):
            normalize_plan(None, plan)

    def test_concentric_does_not_cross_views_or_accept_duplicate_ids(self):
        plan = self.rings()
        plan["views"].append({"id": "detail", "kind": "detail", "origin": [100, 20]})
        plan["features"][2]["view"] = "detail"
        _, compiled = normalize_plan(None, plan)
        rule, = [r for r in compiled["requirements"] if r["kind"] == "concentric_relation"]
        self.assertEqual(["a", "b"], relation_outputs(rule))
        for ids in (["a", "a"], ["a", "c"], ["a", "missing"]):
            plan["requirements"] = [{"kind": "concentric_relation", "id": "axis", "expected": {"circles": ids}}]
            with self.assertRaisesRegex(ValueError, "axis"):
                normalize_plan(None, plan)

    def test_path_against_bulged_edge_checks_the_arc_and_clearance(self):
        rule = {"kind": "path_clearance_relation", "expected": {
            "points": [[-2, -0.7], [2, -0.7]], "obstacles": ["rounded"], "clearance": 0}}
        facts = {"rounded": {"vertices": [[-1, 0], [1, 0]], "bulges": [1], "closed": False}}
        self.assertFalse(evaluate_relation(rule, facts)[0])
        rule["expected"]["points"] = [[-2, 0.7], [2, 0.7]]
        self.assertTrue(evaluate_relation(rule, facts)[0])
        rule["expected"]["points"] = [[-2, -1.01], [2, -1.01]]
        self.assertTrue(evaluate_relation(rule, facts)[0])
        rule["expected"]["clearance"] = 0.011
        self.assertFalse(evaluate_relation(rule, facts)[0])

    def test_derived_angle_tracks_geometry_and_checks_other_view(self):
        def edge(name, view, y):
            return {"id": name, "kind": "line", "view": view, "geometry": {"points": [[0, 0], [100, y]]}}

        plan = {
            "views": [{"id": "section", "kind": "front"}, {"id": "detail", "kind": "right"}],
            "features": [edge("master", "section", 10), edge("inset", "detail", 10), edge("fixed", "section", 100)],
            "requirements": [
                {"id": "master_angle", "kind": "segment_angle_relation", "view": "section",
                 "expected": {"anchors": ["master:start", "master:end"], "derive": True}},
                {"id": "detail_angle", "kind": "segment_angle_relation", "view": "detail",
                 "expected": {"anchors": ["inset:start", "inset:end"],
                              "reference_anchors": ["master:start", "master:end"]}},
                {"id": "fixed_angle", "kind": "segment_angle_relation", "view": "section",
                 "expected": {"anchors": ["fixed:start", "fixed:end"], "degrees": 45}},
            ],
            "annotations": [{"id": "inset_note", "kind": "text",
                             "inputs": {"view": "detail", "angle_anchors": ["master:start", "master:end"]},
                             "parameters": {"content": "坡度 {angle}", "height": 3, "insertion_point": [0, 40]}}],
        }
        for rise in (10, 20):
            for feature in plan["features"][:2]:
                feature["geometry"]["points"][1][1] = rise
            _, compiled = normalize_plan(None, plan, include_title_block=False)
            rules = {rule["id"]: rule for rule in compiled["requirements"]}
            expected = math.degrees(math.atan(rise / 100))
            self.assertAlmostEqual(expected, rules["master_angle"]["expected"]["degrees"])
            self.assertEqual(45, rules["fixed_angle"]["expected"]["degrees"])
            calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
            self.assertEqual(f"坡度 {expected:.2f}°", calls["inset_note"][1]["content"])
            geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
            self.assertTrue(evaluate_relation(rules["detail_angle"], geometry)[0])
            geometry["inset"]["end"][1] += 10
            self.assertFalse(evaluate_relation(rules["detail_angle"], geometry)[0])

    def test_excel_angle_is_bound_as_degrees(self):
        parameter = DrawingParameter(id="pitch", label="坡角", unit="deg",
                                     evidence=[{"source_id": 1, "cell": "D12"}])
        facts = resolve_source_parameters([parameter], [{"id": 1, "path": "规格.xlsx", "location": "数据"}],
                                         {"规格.xlsx": {"v1": {"numeric_cells": {"数据": {"D12": 25}},
                                                                 "cell_units": {"数据": {"D12": "deg"}}}}})
        data = {"unit": "mm", "requirements": [{"id": "roof", "kind": "segment_angle_relation",
                                                "expected": {"degrees": 0}}]}
        bound = bind_plan_parameters(data, {"requirements.roof.expected.degrees": "pitch"}, facts, {"rows": []})
        self.assertEqual(25, bound["requirements"][0]["expected"]["degrees"])
        self.assertEqual("deg", facts["pitch"]["bindings"][0]["unit"])

    def test_linked_vertex_and_native_dimension_follow_the_source_edge(self):
        plan = {
            "features": [
                {"id": "face", "kind": "line", "geometry": {"points": [[0, 20], [100, 60]]}},
                {"id": "supported", "kind": "polyline",
                 "geometry": {"points": [[50, 0], [80, 10]], "closed": False}},
            ],
            "point_links": [{"id": "join", "target": "supported", "vertex": 0,
                             "source": "face", "segment": 0, "axis": "x"}],
            "annotations": [{"id": "z", "kind": "anchored_dimension",
                             "inputs": {"anchors": ["supported:vertex.0", "face:start"]},
                             "parameters": {"axis": "y"}}],
        }
        for height, expected in [(60, 40), (80, 50)]:
            plan["features"][0]["geometry"]["points"][1][1] = height
            _, compiled = normalize_plan(None, plan, include_title_block=False)
            geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
            self.assertEqual([50, expected], geometry["supported"]["vertices"][0])
            self.assertAlmostEqual(expected - 20, geometry["z"]["measurement"])
            rule = next(r for r in compiled["requirements"] if r["id"] == "contact:join")
            self.assertTrue(evaluate_relation(rule, geometry)[0])
            geometry["supported"]["vertices"][0][1] -= 1
            self.assertFalse(evaluate_relation(rule, geometry)[0])

    def test_link_resolves_on_the_arc_and_checks_the_actual_curved_edge(self):
        plan = {
            "features": [
                {"id": "shell", "kind": "polyline", "geometry": {
                    "points": [[-10, 0], [10, 0]], "closed": False, "bulges": [-1],
                }},
                {"id": "arm", "kind": "line", "geometry": {"points": [[6, 6], [6, 20]]}},
            ],
            "point_links": [{"id": "attachment", "target": "arm", "vertex": 0,
                             "source": "shell", "segment": 0, "axis": "x"}],
        }
        _, compiled = normalize_plan(None, plan, include_title_block=False)
        geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual([6, 8], geometry["arm"]["start"])
        rule = next(r for r in compiled["requirements"] if r["id"] == "contact:attachment")
        self.assertTrue(evaluate_relation(rule, geometry)[0])
        geometry["arm"]["start"] = [6, 0]
        self.assertFalse(evaluate_relation(rule, geometry)[0])
        geometry["arm"]["start"] = [6, -8]
        self.assertFalse(evaluate_relation(rule, geometry)[0])
        plan["point_links"][0].pop("axis")
        _, compiled = normalize_plan(None, plan, include_title_block=False)
        geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        for coordinate in geometry["arm"]["start"]:
            self.assertAlmostEqual(10 / math.sqrt(2), coordinate)

    def test_projection_extent_is_explicit_and_survives_roundtrip(self):
        # A circular end view and a side outline share a projected diameter.
        expected = {"spans": [
            {"axis": "x", "anchors": ["zero:start", "end:center"]},
            {"axis": "y", "sign": -1, "anchors": ["ref:start", "body:bounds_center"]},
        ]}
        plan = {
            "views": [{"id": "face", "kind": "front", "origin": [200, 100]},
                      {"id": "side", "kind": "right", "origin": [500, 100], "scale": 2}],
            "features": [
                {"id": "zero", "view": "face", "kind": "line", "geometry": {"points": [[0, 0], [0, 20]]}},
                {"id": "end", "view": "face", "kind": "circle", "geometry": {"center": [40, 10], "radius": 6}},
                {"id": "ref", "view": "side", "kind": "line", "geometry": {"points": [[0, 0], [20, 0]]}},
                {"id": "body", "view": "side", "kind": "rectangle",
                 "geometry": {"origin": [0, -45], "width": 60, "height": 10}},
            ],
            "requirements": [{"kind": "projected_offset_relation", "id": "diam", "expected": expected}],
        }
        normalize_plan(None, copy.deepcopy(plan))
        expected["compare_extent"] = True
        with self.assertRaisesRegex(ValueError, "diam.*跨度 12 与 10"):
            normalize_plan(None, copy.deepcopy(plan))
        plan["features"][1]["geometry"]["radius"] = 5
        model, _ = normalize_plan(None, plan)
        _, compiled = normalize_plan(None, model.model_dump(mode="json"))
        rule = next(r for r in compiled["requirements"] if r["id"] == "diam")
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        passed, detail = evaluate_relation(rule, facts)
        self.assertTrue(passed, detail)
        self.assertIn("[35, 45] 与 [35, 45]", detail)
        facts["end"]["radius"] += 0.08  # each edge passes 0.1, diameter fails
        self.assertFalse(evaluate_relation(rule, facts)[0])
        facts["end"]["radius"] = 5
        facts["end"]["center"][0] += 1
        self.assertFalse(evaluate_relation(rule, facts)[0])
        del facts["body"]
        self.assertFalse(evaluate_relation(rule, facts)[0])

    def test_compiled_and_saved_geometry_checks_share_spatial_references(self):
        def line(name, view, a, b):
            return {"id": name, "view": view, "kind": "line", "geometry": {"points": [a, b]}}

        plan = {
            "views": [
                {"id": "face", "kind": "front", "origin": [200, 100]},
                {"id": "side", "kind": "right", "origin": [500, 10], "scale": 2},
            ],
            "features": [
                {"id": "base", "view": "face", "kind": "rectangle",
                 "geometry": {"origin": [0, 0], "width": 110, "height": 80}},
                line("axis", "face", [40, 40], [60, 40]),
                line("slope", "face", [0, 0], [80, 80 * math.tan(math.radians(25))]),
                line("stop", "face", [0, 20], [39, 20]),
                line("datum", "side", [0, 0], [0, 100]),
                line("seat", "side", [40, 0], [40, 25]),
            ],
            "requirements": [
                {"id": "in_base", "kind": "anchor_containment_relation",
                 "expected": {"anchor": "axis:start", "boundary": "base"}},
                {"id": "slope", "kind": "segment_angle_relation",
                 "expected": {"anchors": ["slope:start", "slope:end"], "degrees": 25}},
                {"id": "offset", "kind": "projected_offset_relation",
                 "expected": {"spans": [{"axis": "x", "anchors": ["base:vertex.0", "axis:start"]},
                                        {"axis": "x", "anchors": ["datum:start", "seat:start"]}]}},
                {"id": "clear", "kind": "path_clearance_relation", "view": "face",
                 "expected": {"points": [[60, 10], [60, 35]], "obstacles": ["stop"], "clearance": 2}},
            ],
        }
        _, compiled = normalize_plan(None, plan, include_title_block=False)
        rules = {r["id"]: r for r in compiled["requirements"]}
        geometry = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual({"in_base", "slope", "offset", "clear", "design:base", "design:datum"}, rules.keys())
        for rule in rules.values():
            self.assertTrue(evaluate_relation(rule, geometry)[0])
            self.assertTrue(set(relation_outputs(rule)) <= geometry.keys())

        altered = copy.deepcopy(geometry)
        altered["axis"]["start"][1] += 100
        altered["slope"]["end"][1] -= 5
        altered["seat"]["start"][0] += 5
        altered["stop"]["end"][0] += 22
        for name, rule in rules.items():
            with self.subTest(rule=name):
                self.assertFalse(evaluate_relation(rule, altered)[0])

        plan["features"][3]["geometry"]["points"][1][0] = 62
        with self.assertRaisesRegex(ValueError, "clear.*stop"):
            normalize_plan(None, plan, include_title_block=False)


if __name__ == "__main__":
    unittest.main()

