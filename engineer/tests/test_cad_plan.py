import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from cad_plan import CadPlanV2, compile_plan, legacy_to_plan, normalize_plan
from cad_presentation import geometry_bounds
from cad_resources import scan_resources, select_resources, verify_resources


class CadPlanTests(unittest.TestCase):
    def test_multiview_plan_normalizes_centerline_ids_notes_and_measured_dimensions(self):
        plan, compiled = normalize_plan(None, {
            "views": [{"id": "front", "kind": "front", "origin": [0, 0]},
                      {"id": "side", "kind": "right", "direction": "right", "origin": [80, 0]}],
            "features": [
                {"id": "hole1", "kind": "hole", "view": "front", "geometry": {"center": [10, 20], "radius": 3}},
                {"id": "hole2", "kind": "hole", "view": "front", "geometry": {"center": [30, 20], "radius": 4}},
            ],
            "operations": [
                {"id": "axes", "kind": "centerline", "inputs": {"view": "front", "feature_refs": ["hole1", "hole2"]},
                 "outputs": ["one_group_label"]},
                {"id": "dia", "kind": "dimension", "inputs": {"view": "front", "points": [[30, 20]]},
                 "parameters": {"type": "diametric", "label": "diameter based on the model"}},
                {"id": "width", "kind": "linear_dimension", "inputs": {"view": "front"},
                 "parameters": {"points": [[0, 0], [40, 0], [20, -5]], "text": "40"}},
                {"id": "hidden", "kind": "hidden_line", "inputs": {"view": "side"},
                 "parameters": {"segments": [[[0, 20], [10, 20]]], "description": "Projected bore"}},
                {"id": "note", "kind": "text", "parameters": {"role": "note", "content": "Check",
                                                             "insertion_point": [40, -10], "height": 3}},
            ],
        })
        outputs = dict(zip(compiled["call_outputs"], compiled["calls"], strict=True))
        self.assertEqual(["axes.hole1.x", "axes.hole1.y", "axes.hole2.x", "axes.hole2.y"],
                         [name for name in outputs if name.startswith("axes.")])
        self.assertEqual([[26, 20], [34, 20]], outputs["dia"][1]["points"])
        self.assertEqual("diametric", outputs["dia"][1]["kind"])
        self.assertEqual("aligned", outputs["width"][1]["kind"])
        self.assertEqual([80, 20], outputs["hidden.line_1"][1]["start"])
        self.assertEqual("Projected bore", plan.presentation["operation_descriptions"]["hidden"])
        self.assertEqual([40, -10], outputs["note"][1]["insertion_point"])
        self.assertEqual("sheet_space", next(op for op in plan.operations if op.id == "note").inputs["view"])
    def test_shape_bounds_center_is_available_for_lines_and_circles(self):
        from cad_geometry_checks import anchor_point

        facts = {"line": {"start": [4, -10], "end": [4, 30]}, "circle": {"center": [9, 7], "radius": 5}}
        self.assertEqual([4, 10], anchor_point("line:bounds_center", facts))
        self.assertEqual([9, 7], anchor_point("circle:bounds_center", facts))

    def test_closed_curve_with_omitted_closing_bulge_uses_a_straight_closing_edge(self):
        _, compiled = normalize_plan(None, {"features": [
            {"id": "body", "kind": "polyline", "geometry": {
                "points": [[0, 0], [50, 0], [40, 35], [0, 20]], "closed": True, "bulges": [0, 0.2, 0],
            }},
        ]})
        self.assertEqual([0, 0.2, 0, 0], compiled["calls"][0][1]["bulges"])

    def test_scaled_detail_can_reference_the_actual_diameter_of_a_circle(self):
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation

        _, compiled = normalize_plan(None, {
            "views": [{"id": "detail", "kind": "detail", "scale": 2}],
            "features": [
                {"id": "rotor", "kind": "circle", "view": "detail", "geometry": {"center": [0, 0], "radius": 180}},
                {"id": "pitch", "kind": "circle", "view": "detail", "geometry": {"center": [0, 0], "radius": 56}},
            ],
            "annotations": [
                {"id": "rotor_dia", "kind": "hole_diameter_dimension", "inputs": {"feature_refs": ["rotor"]}},
                {"id": "pitch_dia", "kind": "dimension", "inputs": {"view": "detail"},
                 "parameters": {"kind": "diametric", "points": [[-56, 0], [56, 0]]}},
            ],
        })
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual(360, facts["rotor_dia"]["measurement"])
        self.assertEqual(112, facts["pitch_dia"]["measurement"])
        for rule in compiled["requirements"]:
            if rule["kind"] == "diameter_relation":
                self.assertTrue(evaluate_relation(rule, facts)[0])
        self.assertEqual({"rotor", "pitch"}, {rule["expected"]["circle"] for rule in compiled["requirements"]
                                              if rule["kind"] == "diameter_relation"})

    def test_scaled_detail_preserves_design_measurement_for_native_linear_dimension(self):
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation

        draft = {"views": [{"id": "detail", "kind": "detail", "scale": 4}],
                 "features": [{"id": "wall", "kind": "line", "view": "detail",
                               "geometry": {"points": [[0, 0], [240, 0]]}}],
                 "annotations": [{"id": "width", "kind": "anchored_dimension",
                                  "inputs": {"anchors": ["wall:start", "wall:end"]}}]}
        _, compiled = normalize_plan(None, draft)
        calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual(0.25, calls["width"][1]["measurement_scale"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual(960, facts["width"]["witnesses"][1][0] - facts["width"]["witnesses"][0][0])
        rule = next(item for item in compiled["requirements"] if item["id"] == "anchors:width")
        self.assertEqual((True, "要求 240，实测 240 mm"), evaluate_relation(rule, facts))
        self.assertFalse(evaluate_relation(rule, {**facts, "width": {**facts["width"], "measurement": 960}})[0])

    def test_side_projection_and_direct_feature_checks_share_geometric_evidence(self):
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation

        draft = {"views": [{"id": "front", "kind": "front", "name": "板面"},
                            {"id": "side", "kind": "orthographic", "direction": "right", "name": "右视"}],
                 "features": [
                     {"id": "cover", "kind": "rectangle", "view": "front", "geometry": {"width": 100, "height": 60}},
                     {"id": "holes", "kind": "hole_pattern", "view": "front", "geometry": {
                         "diameter": 8, "centers": [[12, 10], [88, 10], [12, 50], [88, 50]]}},
                     {"id": "opening", "kind": "hole", "view": "front", "geometry": {"center": [44, 35], "radius": 9}},
                 ],
                 "operations": [{"id": "edge", "kind": "plate_edge_view", "inputs": {
                     "view": "side", "outline": "cover", "feature_refs": ["holes", "opening"]}, "parameters": {"thickness": 3}}],
                 "requirements": [{"id": "four", "kind": "feature_count", "target": "holes", "count": 4},
                     {"id": "diameter", "kind": "feature_diameter", "target": "opening", "value": 1.8, "unit": "cm"},
                     {"id": "width", "kind": "feature_dimension", "target": "cover", "axis": "x", "value": 100},
                     {"id": "height", "kind": "feature_dimension", "target": "cover", "axis": "y", "value": 60}]}
        plan, compiled = normalize_plan(None, draft)
        side_origin = plan.views[1].origin_point
        self.assertEqual(plan.views[0].origin_point[1], side_origin[1])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual([[side_origin[0], 0], [side_origin[0], 60], [side_origin[0]+3, 60], [side_origin[0]+3, 0]],
                         facts["edge.outline"]["vertices"])
        hidden = [f for id, f in facts.items() if id.startswith("edge.hidden")]
        self.assertEqual([6, 14, 26, 44, 46, 54], [f["start"][1] for f in hidden])
        self.assertTrue(all(f["start"][1] == f["end"][1] and f["end"][0] - f["start"][0] == 3 for f in hidden))
        rules = {rule["id"]: rule for rule in compiled["requirements"]}
        for name in ("four", "diameter", "width", "height"):
            self.assertTrue(evaluate_relation(rules[name], facts)[0])
        self.assertEqual(3, facts["default_thickness"]["measurement"])
        self.assertEqual("x", facts["default_thickness"]["axis"])
        facts.pop("holes_4")
        facts["opening"]["radius"] = 8
        self.assertFalse(evaluate_relation(rules["four"], facts)[0])
        self.assertFalse(evaluate_relation(rules["diameter"], facts)[0])
        facts["cover"]["vertices"] = [[0, 0], [99, 0], [99, 60], [0, 60]]
        self.assertFalse(evaluate_relation(rules["width"], facts)[0])

    def test_omitted_dimension_layout_and_projection_parent_are_resolved_from_geometry(self):
        operation = {"id": "span", "kind": "anchored_dimension",
                     "inputs": {"anchors": ["plate:vertex.0", "plate:vertex.1"]}}
        draft = {
            "views": [{"id": "face", "kind": "front", "origin": [10, 5]},
                      {"id": "thin", "kind": "top", "origin": [10, 80]}],
            "features": [{"id": "plate", "kind": "polyline", "view": "face", "geometry": {
                "points": [[0, 0], [100, 0], [100, 40], [0, 40]], "closed": True}},
                {"id": "bore", "kind": "hole", "view": "face", "geometry": {"center": [20, 20], "radius": 4}}],
            "operations": [operation,
                {"id": "thickness", "kind": "anchored_dimension", "inputs": {
                    "anchors": ["projection.outline:vertex.0", "projection.outline:vertex.3"]}},
                {"id": "axes", "kind": "centerline", "inputs": {"feature_refs": ["bore"]}},
                {"id": "projection", "kind": "plate_edge_view", "inputs": {
                    "outline": "plate", "view": "thin", "feature_refs": ["bore"]}, "parameters": {"thickness": 6}}],
        }
        plan, compiled = normalize_plan(None, draft)
        self.assertEqual("face", plan.views[1].parent_view_id)
        self.assertIsNone(plan.views[1].model_dump()["parent_view"])
        operations = {item.id: item for item in plan.operations}
        self.assertEqual("face", operations["axes"].view_id)
        self.assertNotIn("view", operations["axes"].model_dump()["inputs"])
        self.assertEqual("thin", operations["thickness"].view_id)
        self.assertEqual([], operations["thickness"].depends_on)
        self.assertEqual(compiled, normalize_plan(None, CadPlanV2.model_validate(plan.model_dump()))[1])
        calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual([[10, 5], [110, 5], [60, 0]], calls["span"][1]["points"])
        self.assertEqual([[10, 80], [10, 86]], calls["thickness"][1]["points"][:2])
        rule = next(rule for rule in compiled["requirements"] if rule["id"] == "anchors:span")
        self.assertEqual("x", rule["expected"]["axis"])
        operation["inputs"]["anchors"][1] = "plate:vertex.2"
        with self.assertRaisesRegex(ValueError, "不能唯一确定方向"):
            normalize_plan(None, draft)
        operation["parameters"] = {"axis": "aligned"}
        normalize_plan(None, draft)
        operation["inputs"]["view"] = "thin"
        with self.assertRaisesRegex(ValidationError, "引用必须属于同一视图"):
            normalize_plan(None, draft)
        del operation["inputs"]["view"]
        operation["inputs"]["anchors"][1] = "projection.outline:vertex.2"
        with self.assertRaisesRegex(ValidationError, "引用必须属于同一视图"):
            normalize_plan(None, draft)
        operation["inputs"]["anchors"][1] = "plate:vertex.2"
        draft["views"].append({"id": "other", "kind": "front", "origin": [140, 5]})
        draft["views"][1]["parent_view"] = "other"
        with self.assertRaisesRegex(ValidationError, "outline 必须属于目标视图的父视图"):
            normalize_plan(None, draft)

    def test_cycle_through_output_references_is_rejected_without_explicit_dependencies(self):
        draft = {"operations": [
            {"id": "one", "kind": "hatch", "inputs": {"boundaries": ["second"]}, "outputs": ["first"]},
            {"id": "two", "kind": "hatch", "inputs": {"boundaries": ["first"]}, "outputs": ["second"]},
        ]}
        with self.assertRaisesRegex(ValidationError, "操作依赖中存在循环"):
            normalize_plan(None, draft)

    def test_component_placement_uses_existing_anchors_in_the_views_coordinate_system(self):
        operation = {"id": "hardware", "kind": "component_insert", "inputs": {
            "anchors": ["holes_1:center", "holes_2:center"]}, "parameters": {"component_id": "a" * 24}}
        draft = {"views": [{"id": "front", "kind": "front", "origin": [20, 30]}], "features": [
            {"id": "holes", "kind": "hole_pattern", "view": "front", "geometry": {
                "diameter": 11, "centers": [[10, 20], [40, 20]]}}], "operations": [operation]}
        _, compiled = normalize_plan(None, draft)
        by_id = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual("component_insert", by_id["hardware.1"][0])
        self.assertEqual([[30, 50], [60, 50]], [by_id[f"hardware.{i}"][1]["position"] for i in (1, 2)])
        self.assertEqual(2, sum(name == "draw_circle" for name, _ in compiled["calls"]))
        self.assertEqual(["front", "front"], compiled["call_views"][-2:])

    def test_component_can_use_free_position_alongside_associative_dimensions(self):
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation

        insert = {"id": "fitting", "kind": "component_insert", "inputs": {"view": "plan"},
                  "parameters": {"component_id": "a" * 24, "position": [25, 20], "angle": 1.25}}
        size = {"id": "span", "kind": "anchored_dimension",
                "inputs": {"anchors": ["footprint:vertex.0", "footprint:vertex.1"], "axis": "x"}}
        draft = {"views": [{"id": "plan", "kind": "top", "origin": [100, 200]}],
                 "features": [{"id": "footprint", "kind": "polyline", "view": "plan", "layer": "OUTLINE", "geometry": {
                     "points": [[0, 0], [80, 0], [80, 50], [0, 50]], "closed": True}}],
                 "operations": [insert, size],
                 "requirements": [{"id": "containment", "kind": "anchor_containment_relation",
                                   "expected": {"anchor": "fitting:insertion_point", "boundary": "footprint"}}]}
        plan, compiled = normalize_plan(None, draft)
        calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual(("component_insert", {"component_id": "a" * 24, "position": [125, 220],
                         "angle": 1.25, "scale": 1, "layer": "COMPONENTS"}), calls["fitting"])
        self.assertEqual("OUTLINE", calls["footprint"][1]["layer"])
        self.assertEqual([[100, 200], [180, 200]], calls["span"][1]["points"][:2])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        rule = next(item for item in compiled["requirements"] if item["id"] == "containment")
        self.assertTrue(evaluate_relation(rule, facts)[0])
        facts["fitting"]["insertion_point"] = [0, 0]
        self.assertFalse(evaluate_relation(rule, facts)[0])
        self.assertEqual(compiled, normalize_plan(None, CadPlanV2.model_validate(plan.model_dump()))[1])
        insert["inputs"]["anchors"] = ["footprint:vertex.0"]
        with self.assertRaisesRegex(ValidationError, "二选一"):
            normalize_plan(None, draft)

    def test_explicit_reference_rules_use_profile_extrema_and_actual_native_shapes(self):
        shape = {"id": "outline", "kind": "polyline",
                 "geometry": {"points": [[0, 10], [10, 10], [10, 20], [0, 20]], "closed": True}}
        datum = {"id": "datum", "kind": "line", "geometry": {"points": [[0, 0], [13, 0]]}}
        operation = {"id": "height", "kind": "anchored_dimension",
                     "inputs": {"anchors": ["datum:end", "outline:max_y"]},
                     "parameters": {"axis": "y", "position": [15, 10]}}
        requirements = [
            {"id": "height_value", "kind": "linear_dimension_relation", "target": "height",
             "expected": {"anchors": ["datum:end", "outline:max_y"], "axis": "y", "value": 2, "unit": "cm"}},
            {"id": "outline_presence", "kind": "feature_presence_relation", "target": "outline",
             "expected": {"entity_type": "polyline"}},
        ]
        draft = {"features": [shape, datum], "operations": [operation], "requirements": requirements}
        _, compiled = normalize_plan(None, draft)
        self.assertEqual([[13, 0], [10, 20]], compiled["calls"][-1][1]["points"][:2])
        self.assertEqual(20, compiled["requirements"][0]["expected"]["value"])
        requirements[1]["expected"]["entity_type"] = "circle"
        with self.assertRaisesRegex(ValueError, "缺少 outline 的 circle 几何"):
            normalize_plan(None, draft)

    def test_two_source_coordinates_bind_a_point_and_single_lengths_stay_scalar(self):
        from engineering_parameters import bind_plan_parameters

        draft = {"unit": "mm", "features": [{"id": "bore", "geometry": {"center": [0, 0]}}]}
        resolved = {key: {"value": value, "unit": "mm", "bindings": []} for key, value in (("x", 12), ("y", 35))}
        path = "features.bore.geometry.center"
        self.assertEqual([12, 35], bind_plan_parameters(draft, {path: ["x", "y"]}, resolved,
            {"rows": []})["features"][0]["geometry"]["center"])
        with self.assertRaisesRegex(ValueError, "是二维点"):
            bind_plan_parameters(draft, {path: "x"}, resolved, {"rows": []})

    def test_required_manual_check_cannot_enter_a_confirmable_plan(self):
        for kind in ("deferred", "projection_alignment", "unavailable_check"):
            with self.subTest(kind=kind):
                rule = {"id": "verify_configuration", "kind": kind, "severity": "error",
                        "expected": {"note": "复核选型依据"}}
                with self.assertRaisesRegex(ValueError, "必验规则尚无自动检查.*verify_configuration"):
                    normalize_plan(None, {"requirements": [rule]})
                rule["severity"] = "warning"
                _, compiled = normalize_plan(None, {"requirements": [rule]})
                self.assertEqual("deferred", compiled["requirements"][0]["kind"])
                self.assertEqual("warning", compiled["requirements"][0]["severity"])

    def test_circle_relationship_rejects_a_nearly_diametric_annotation(self):
        plan = {"features": [{"id": "bore", "kind": "circle", "geometry": {"center": [0, 0], "radius": 5}}],
                "operations": [{"id": "D", "kind": "diametric_dimension", "parameters": {"points": [[-4.9, 0], [4.9, 0]]}}]}
        with self.assertRaisesRegex(ValueError, "圆直径 10，标注实测 9.8"):
            normalize_plan(None, plan)
        plan["operations"] = [{"id": "D", "kind": "hole_diameter_dimension", "inputs": {"feature_refs": ["bore"]}}]
        _, compiled = normalize_plan(None, plan)
        rule, design = compiled["requirements"]
        self.assertEqual("design:bore", design["id"])
        self.assertEqual("diameter_relation", rule["kind"])
        from cad_relations import evaluate_relation
        self.assertFalse(evaluate_relation(rule, {"bore": {"center": [0, 0], "radius": 5},
                                                  "D": {"measurement": 10, "witnesses": [[5, 0], [15, 0]]}})[0])

    def test_hole_pattern_checks_full_disk_pitches_and_dwg_facts(self):
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation
        plan = {"features": [
            {"id": "base", "kind": "rounded_rectangle", "geometry": {"origin": [0, 0], "width": 100, "height": 60, "radius": 12}},
            {"id": "mount", "kind": "hole_pattern", "geometry": {"diameter": 10, "grid": {"x": [2, 85], "y": [10, 50]}}},
        ], "hole_patterns": [{"id": "mounting", "outline": "base", "holes": ["mount"], "pitch_x": 70, "pitch_y": 40}]}
        with self.assertRaisesRegex(ValueError, "完整孔边"):
            normalize_plan(None, plan)
        plan["features"][1]["geometry"]["grid"]["x"] = [15, 84]
        with self.assertRaisesRegex(ValueError, "X 向孔距要求 70，实际 69"):
            normalize_plan(None, plan)
        plan["features"][1]["geometry"]["grid"]["x"] = [15, 85]
        _, compiled = normalize_plan(None, plan)
        rule, = [row for row in compiled["requirements"] if row["kind"] == "hole_pattern_relation"]
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertTrue(evaluate_relation(rule, facts)[0])
        facts["mount_1"]["center"] = [4, 6]
        self.assertFalse(evaluate_relation(rule, facts)[0])
        flange = {"kind": "hole_pattern_relation", "expected": {"outline": "flange", "holes": ["hole"]}}
        annulus = {"flange": {"center": [0, 0], "radius": 20}, "hole": {"center": [13, 0], "radius": 5}}
        self.assertTrue(evaluate_relation(flange, annulus)[0])
        annulus["hole"]["center"] = [17, 0]
        self.assertFalse(evaluate_relation(flange, annulus)[0])

    def test_model_dimension_and_centerline_aliases_preserve_geometry(self):
        raw = {
            "views": [{"id": "front", "kind": "front", "origin": [200, 100]}],
            "features": [
                {"id": "hole", "kind": "hole", "view": "front", "geometry": {"center": [30, 25], "diameter": 18}},
                {"id": "pin_mark", "kind": "centerline", "view": "front",
                 "geometry": {"segments": [[[4, 6], [10, 6]], [[7, 3], [7, 9]]]}},
            ],
            "annotations": [
                {"id": "span", "kind": "dimension", "inputs": {"view": "front"},
                 "parameters": {"type": "rotated", "rotation": 0, "points": [[0, 0], [380, 0], [10, -20]]}},
                {"id": "diameter", "kind": "dimension", "inputs": {"view": "front"},
                 "parameters": {"type": "diametric", "points": [[21, 25], [39, 25], [50, 60]]}},
                {"id": "hole_size", "kind": "hole_diameter_dimension",
                 "inputs": {"view": "front", "feature_refs": ["hole"]}, "parameters": {"position": [60, 70]}},
            ],
        }
        _, compiled = normalize_plan(None, raw)
        calls = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual("rotated", calls["span"][1]["kind"])
        self.assertEqual([[200, 100], [580, 100], [210, 80]], calls["span"][1]["points"])
        self.assertEqual([[221, 125], [239, 125]], calls["diameter"][1]["points"])
        self.assertEqual([250, 160], calls["diameter"][1]["text_position"])
        # A referenced circle supplies the diameter, the text anchor supplies its direction.
        def check_diameter(args):
            center = [230, 125]
            anchor = args["text_position"]
            for point, sign in zip(args["points"], (1, -1), strict=True):
                for actual, c, a in zip(point, center, anchor, strict=True):
                    self.assertAlmostEqual(actual, c + sign * 9 * (a - c) / math.dist(center, anchor))

        check_diameter(calls["hole_size"][1])
        self.assertEqual([260, 170], calls["hole_size"][1]["text_position"])
        self.assertEqual(("draw_line", {"start": [204, 106], "end": [210, 106], "layer": "CENTER"}),
                         calls["pin_mark.segment_1"])
        raw["annotations"][0]["parameters"]["kind"] = "aligned"
        with self.assertRaisesRegex(ValueError, "type 与 kind 不一致"):
            normalize_plan(None, raw)
        raw["annotations"][0]["parameters"].pop("kind")
        raw["annotations"][1]["parameters"]["position"] = [99, 99]
        with self.assertRaisesRegex(ValueError, "文字位置不一致"):
            normalize_plan(None, raw)
        parameters = raw["annotations"][1]["parameters"]
        parameters.pop("position")
        parameters["points"] = [[23.64, 18.64], [36.36, 31.36], [50, 60]]
        raw["annotations"][1]["inputs"]["feature_refs"] = ["hole"]
        _, compiled = normalize_plan(None, raw)
        dimension = dict(zip(compiled["call_outputs"], compiled["calls"]))["diameter"][1]
        check_diameter(dimension)
        self.assertEqual([250, 160], dimension["text_position"])

    def test_original_obround_slot_pattern_keeps_slot_centers(self):
        _, compiled = normalize_plan(None, {"features": [{
            "id": "slots", "kind": "slot_pattern",
            "geometry": {"width": 32, "height": 26, "grid": {"x": [-176, 144], "y": [-13]}},
            "properties": {"role": "original_slot", "note": "原图长圆槽，中心距 320"},
        }]})
        self.assertEqual(["slots_1", "slots_2"], compiled["call_outputs"])
        self.assertEqual([(-176, -13, -144, 13), (144, -13, 176, 13)],
                         [geometry_bounds([call]) for call in compiled["calls"]])
        self.assertTrue(all(args["bulges"] == [0, 1, 0, 1] for _, args in compiled["calls"]))

    def test_round_slot_projection_axis_and_spacing_follow_the_same_geometry(self):
        draft = {
            "views": [{"id": "front", "kind": "front", "origin": [0, 0]},
                      {"id": "top", "kind": "top", "parent_view": "front", "origin": [0, 120]}],
            "features": [
                {"id": "plate", "kind": "polyline", "view": "front", "geometry": {
                    "points": [[0, 0], [100, 0], [100, 80], [0, 80]], "closed": True}},
                {"id": "slots", "kind": "obround_slot_pattern", "view": "front", "geometry": {
                    "width": 32, "height": 10, "origins": [[25, 15], [25, 50]]}},
            ],
            "operations": [
                {"id": "edge", "kind": "plate_edge_view", "inputs": {
                    "view": "top", "outline": "plate", "feature_refs": ["slots"]}, "parameters": {"thickness": 6}},
                {"id": "axes", "kind": "centerline", "inputs": {"view": "front", "feature_refs": ["slots_2"]}},
                {"id": "slot_spacing", "kind": "anchored_dimension", "inputs": {
                    "view": "front", "anchors": ["slots_1:bounds_center", "slots_2:bounds_center"]},
                 "parameters": {"axis": "y", "position": [68, 30]}},
                {"id": "thickness", "kind": "anchored_dimension", "depends_on": ["edge"], "inputs": {
                    "view": "top", "anchors": ["edge.outline:vertex.1", "edge.outline:vertex.2"]},
                 "parameters": {"axis": "y", "position": [110, 3]}},
            ],
        }
        for second_y in (50, 55):
            draft["features"][1]["geometry"]["origins"][1][1] = second_y
            _, compiled = normalize_plan(None, draft)
            calls = {key: args for key, (_, args) in zip(compiled["call_outputs"], compiled["calls"])}
            self.assertEqual([25, 120], calls["edge.hidden_1"]["start"])
            self.assertEqual([57, 126], calls["edge.hidden_2"]["end"])
            self.assertEqual(second_y + 5, calls["axes.slots_2.x"]["start"][1])
            self.assertEqual([[41, 20], [41, second_y + 5]], calls["slot_spacing"]["points"][:2])
            self.assertEqual([[100, 120], [100, 126]], calls["thickness"]["points"][:2])
            self.assertIn("anchors:slot_spacing", [rule["id"] for rule in compiled["requirements"]])
        draft["requirements"] = [{"id": "spacing", "kind": "linear_dimension_relation", "target": "slots_1",
                                  "view": "front", "severity": "warning",
                                  "expected": {"anchors": ["slots_1:bounds_center", "slots_2:bounds_center"], "axis": "y"}}]
        with self.assertRaisesRegex(ValueError, "target slots_1.*可用尺寸：slot_spacing"):
            normalize_plan(None, draft)
        draft["requirements"] = [
            {"id": "slot_count", "kind": "feature_presence_relation", "target": "slots", "expected": {"count": 2}},
            {"id": "spacing_value", "kind": "linear_dimension_relation", "target": "slot_spacing", "expected": {"value": 40}},
        ]
        _, compiled = normalize_plan(None, draft)
        from cad_geometry_checks import compiled_geometry
        from cad_relations import evaluate_relation
        count, spacing = compiled["requirements"][:2]
        self.assertEqual(["slots_1", "slots_2"], count["expected"]["members"])
        self.assertEqual(["slots_1:bounds_center", "slots_2:bounds_center"], spacing["expected"]["anchors"])
        measured = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        measured.pop("slots_2")
        self.assertFalse(evaluate_relation(count, measured)[0])

    def test_revision_recompiles_slots_from_saved_plan_and_retains_sources(self):
        from cad_plan_revision import plan_slot_revision, verify_revision_base
        from engineering_tasks import digest
        from starlette.exceptions import HTTPException

        draft = {
            "views": [{"id": "front", "kind": "front", "origin": [0, 0]},
                      {"id": "top", "kind": "top", "origin": [0, 95], "parent_view": "front"}],
            "features": [
                {"id": "plate", "kind": "polyline", "view": "front", "geometry": {
                    "points": [[0, 0], [100, 0], [100, 80], [0, 80]], "closed": True}},
                {"id": "slots", "kind": "obround_slot_pattern", "view": "front", "geometry": {
                    "width": 30, "height": 10, "origins": [[25, 15], [25, 50]]}},
            ],
            "operations": [
                {"id": "caption", "kind": "view_label", "inputs": {"view": "front"}, "parameters": {"content": "正视"}},
                {"id": "edge", "kind": "plate_edge_view", "inputs": {
                    "view": "top", "outline": "plate", "feature_refs": ["slots"]}, "parameters": {"thickness": 6}},
                {"id": "d", "kind": "anchored_dimension", "inputs": {
                    "view": "front", "anchors": ["slots_1:min_x", "slots_1:max_x"]}, "parameters": {"axis": "x", "position": [40, 10]}},
                {"id": "notes", "kind": "technical_note", "parameters": {"content": "2×30×10 圆头槽，槽端圆心距 20 mm。",
                    "height": 3.5, "insertion_point": [0, -30]}},
            ],
        }
        draft["requirements"] = [
            {"id": "length", "kind": "feature_dimension", "target": "slots", "axis": "x", "value": 3, "unit": "cm"},
            {"id": "width", "kind": "feature_dimension", "target": "slots", "axis": "y", "value": 10},
        ]
        plan, compiled = normalize_plan(None, draft)
        original_calls = dict(zip(compiled["call_outputs"], (args for _, args in compiled["calls"])))
        self.assertEqual(3.5, original_calls["caption"]["height"])
        with TemporaryDirectory() as folder:
            archive, published = (Path(folder) / name for name in ("archive.dwg", "published.dwg"))
            archive.write_bytes(b"original")
            published.write_bytes(b"original")
            base = {"archive": str(archive), "published": str(published), "sha256": digest(archive)}
            task = {"plan": {"planV2": plan.model_dump(mode="json"), "geometry": {}, "outputTitle": "张紧板（新建方案待确认）"}}
            binding = {"path": "features.slots.geometry.width", "value": 30, "unit": "mm"}
            task["plan"]["drawingParameters"] = [{"id": "slot_size", "bindings": [binding]}]
            with self.assertRaisesRegex(ValueError, "slot_size"):
                plan_slot_revision(task, base, ["slots"], 5)
            binding.update(path="features.slots.geometry.height", value=10)
            revised = plan_slot_revision(task, base, ["slots"], 5)
            self.assertEqual([3.5, 10], [rule["expected"]["value"] for rule in revised["planV2"]["requirements"]])
            revised_rules = {rule["id"]: rule["expected"] for rule in revised["requirements"]}
            self.assertEqual(35, revised_rules["length"]["value"])
            self.assertEqual(["slots_1", "slots_2"], revised_rules["length"]["members"])
            calls = {output: args for output, (_, args) in zip(revised["callOutputs"], revised["calls"])}
            self.assertEqual([[22.5, 20], [57.5, 20]], [list(point) for point in calls["d"]["points"][:2]])
            self.assertEqual([22.5, 95], calls["edge.hidden_1"]["start"])
            self.assertEqual([57.5, 95], calls["edge.hidden_2"]["start"])
            self.assertEqual("2×35×10 圆头槽，槽端圆心距 25 mm。", calls["notes"]["content"])
            self.assertGreater(calls["caption"]["height"], 0)
            self.assertEqual(["revised:slots_1", "revised:slots_2"], [rule["id"] for rule in revised["requirements"] if rule["kind"] == "obround_revision"])
            self.assertEqual(b"original", archive.read_bytes())
            with self.assertRaisesRegex(ValueError, "超出板件"):
                plan_slot_revision(task, base, ["slots"], 60)
            published.write_bytes(b"edited")
            with self.assertRaisesRegex(HTTPException, "来源 DWG 已移动或修改"):
                verify_revision_base(base)

    def test_dashed_resource_is_available_without_a_user_lin_library(self):
        calls = [("draw_line", {"_styling": "DASHED"})]
        select_resources(scan_resources({}), calls)
        verify_resources(calls)
        self.assertEqual("cad-linetypes.lin", calls[0][1]["_styling"]["file"])
        with TemporaryDirectory() as folder:
            custom = Path(folder, "custom.lin")
            custom.write_text("*DASHED,Custom\nA,5,-2\n", encoding="ascii")
            calls = [("draw_line", {"_styling": "DASHED"})]
            select_resources(scan_resources({"styling": folder}), calls)
            self.assertEqual("custom.lin", calls[0][1]["_styling"]["file"])

    def test_rounded_rectangle_with_half_short_edge_radius_compiles_obround(self):
        for width, height, expected in (
            (32, 26, [[13, 0], [19, 0], [19, 26], [13, 26]]),
            (26, 32, [[26, 13], [26, 19], [0, 19], [0, 13]]),
        ):
            with self.subTest(width=width, height=height):
                _, compiled = normalize_plan(None, {"features": [
                    {"id": "slot", "kind": "rounded_rectangle",
                     "geometry": {"origin": [0, 0], "width": width, "height": height, "radius": 13}}
                ]})
                name, args = compiled["calls"][0]
                self.assertEqual("draw_polyline", name)
                self.assertTrue(args["closed"])
                self.assertEqual(expected, args["vertices"])
                self.assertEqual([0, 1, 0, 1], args["bulges"])
                self.assertEqual((0, 0, width, height), geometry_bounds(compiled["calls"]))

    def test_multi_view_sheet_text_stays_in_sheet_coordinates(self):
        source = {
            "views": [
                {"id": "front", "kind": "front", "origin": [100, 80], "scale": 2},
                {"id": "top", "kind": "top", "coordinate_space": "sheet", "origin": [0, 0], "scale": 1},
            ],
            "features": [
                {"id": "bore", "kind": "circle", "view": "front",
                 "geometry": {"center": [30, 25], "radius": 10}},
            ],
            "annotations": [
                {"id": "sheet_title", "kind": "text", "content": "NSK SNN 520-617",
                 "insertion_point": [50, 300], "height": 6, "layer": "TITLE_BLOCK"},
                {"id": "sheet_note", "kind": "technical_note", "parameters": {
                    "content": "N3 为上限", "insertion_point": [50, 280], "height": 4,
                }},
                {"id": "front_label", "kind": "view_label", "inputs": {"view": "front"}, "parameters": {
                    "content": "正视图", "insertion_point": [0, 30], "height": 3,
                }},
            ],
        }
        _, compiled = normalize_plan(None, source)
        calls = dict(zip(compiled["call_outputs"], (args for _, args in compiled["calls"])))
        self.assertEqual([50, 300], calls["sheet_title"]["insertion_point"])
        self.assertEqual([50, 280], calls["sheet_note"]["insertion_point"])
        self.assertEqual("TECHNICAL_NOTE", calls["sheet_note"]["layer"])
        self.assertEqual([100, 140], calls["front_label"]["insertion_point"])
        self.assertEqual(6, calls["front_label"]["height"])
        self.assertEqual(["bore", "front_label"], compiled["view_outputs"]["front"])
        source["annotations"][-1].pop("inputs")
        with self.assertRaisesRegex(ValidationError, "front_label.*必须指定 inputs.view"):
            normalize_plan(None, source)

    def test_v2_compiles_feature_outputs_and_runtime_hatch(self):
        plan = CadPlanV2.model_validate({
            "plan_version": 2,
            "unit": "mm",
            "features": [
                {"id": "profile", "kind": "polyline", "geometry": {
                    "points": [[0, 0], [100, 0], [100, 50], [0, 50]], "closed": True,
                }},
                {"id": "bore", "kind": "cylindrical_bore", "geometry": {
                    "center": [50, 25], "radius": 15,
                }},
            ],
            "operations": [
                {"id": "axis", "kind": "centerline", "inputs": {"feature_refs": ["bore"]},
                 "parameters": {"layer": "CENTER"}},
                {"id": "fill", "kind": "hatch", "inputs": {"boundaries": ["profile"]},
                 "parameters": {"pattern": "ANSI31", "layer": "SECTION"}, "outputs": ["section_fill"]},
            ],
            "requirements": [{"id": "has_hatch", "kind": "entity_exists",
                              "expected": {"entity_type": "HATCH", "layer": "SECTION", "minimum": 1}}],
        })

        compiled = compile_plan(plan)

        self.assertEqual(["profile", "bore", "axis.bore.x", "axis.bore.y"], compiled["call_outputs"])
        self.assertEqual("hatch", compiled["runtime_operations"][0]["kind"])
        self.assertEqual(["profile"], compiled["runtime_operations"][0]["boundary_refs"])
        self.assertEqual("has_hatch", compiled["requirements"][0]["id"])

    def test_raw_section_plan_keeps_each_material_hatch(self):
        raw = {
            "views": [
                {"id": "front", "kind": "front", "origin": [0, 0]},
                {"id": "cut", "kind": "section", "parent_view": "front", "origin": [360, 120],
                 "section": {"label": "A-A", "cutting_line": [[20, 30], [110, 30]], "viewing_direction": "up"}},
            ],
            "features": [],
            "operations": [],
            "requirements": [
                {"id": "hatch_count", "kind": "entity_exists", "view": "cut",
                 "expected": {"entity_type": "HATCH", "layer": "SECTION", "minimum": 3}},
            ],
        }
        for index, (left, right) in enumerate(((20, 34), (46, 82), (94, 110)), 1):
            boundary = f"material_{index}"
            raw["features"].append({"id": boundary, "kind": "polyline", "view": "cut", "geometry": {
                "points": [[left, 0], [right, 0], [right, 10], [left, 10]], "closed": True,
            }})
        raw["operations"].append({"id": "fill", "kind": "hatch",
                                  "inputs": {"view": "cut", "boundaries": ["material_1", "material_2", "material_3"]},
                                  "parameters": {"pattern": "ANSI31", "layer": "SECTION"}})

        plan, compiled = normalize_plan(None, raw)

        self.assertEqual(["hatch"], [op.kind for op in plan.operations])
        outputs = ["fill", "fill.loop_2", "fill.loop_3"]
        self.assertEqual(
            [([f"material_{i}"], [output], "cut", "ANSI31", "SECTION") for i, output in enumerate(outputs, 1)],
            [(op["boundary_refs"], op["outputs"], op["view"], op["pattern"], op["layer"])
             for op in compiled["runtime_operations"]],
        )
        self.assertEqual(3, compiled["requirements"][0]["expected"]["minimum"])
        relation = next(rule for rule in compiled["requirements"] if rule["kind"] == "section_hatch_relation")
        self.assertEqual(outputs, [hatch["target"] for hatch in relation["expected"]["hatches"]])

    def test_plate_edge_view_and_dimensions_follow_the_same_hole_pattern(self):
        def compile_with_first_column(x):
            return normalize_plan(None, {
                "views": [
                    {"id": "front", "kind": "front", "origin": [0, 0]},
                    {"id": "top", "kind": "top", "parent_view": "front", "origin": [0, 245]},
                    {"id": "cut", "kind": "partial_section", "parent_view": "front", "origin": [360, 120],
                     "section": {"label": "A-A", "cutting_line": [[20, 30], [160, 30]], "viewing_direction": "up"}},
                ],
                "features": [
                    {"id": "body", "kind": "notched_plate", "view": "front", "geometry": {
                        "width": 320, "height": 200,
                        "notches": [{"edge": "top", "start": 160, "width": 28, "depth": 16}],
                    }},
                    {"id": "mounting", "kind": "hole_pattern", "view": "front",
                     "geometry": {"diameter": 12, "grid": {"x": [x, 88], "y": [30, 170]}}},
                    {"id": "slots", "kind": "slot_pattern", "view": "front",
                     "geometry": {"width": 28, "height": 10, "grid": {"x": [116], "y": [25, 133]}}},
                ],
                "operations": [
                    {"id": "top_edges", "kind": "plate_edge_view",
                     "inputs": {"view": "top", "outline": "body", "feature_refs": ["mounting", "slots"]},
                     "parameters": {"thickness": 10}},
                    {"id": "section_aa", "kind": "plate_section_view",
                     "inputs": {"view": "cut", "source": "top_edges"}},
                ],
                "annotations": [
                    {"id": "hole_x", "kind": "hole_location_dimension",
                     "inputs": {"view": "front", "feature_refs": ["mounting_1"]},
                     "parameters": {"axis": "x", "datum": [0, 0], "position": [20, -15]}},
                    {"id": "hole_y", "kind": "hole_location_dimension",
                     "inputs": {"view": "front", "feature_refs": ["mounting_1"]},
                     "parameters": {"axis": "y", "datum": [0, 0], "position": [-15, 15]}},
                    {"id": "hole_diameter", "kind": "hole_diameter_dimension",
                     "inputs": {"view": "front", "feature_refs": ["mounting_1"]}},
                ],
            })[1]

        for x, first_edges in ((40, [34, 46]), (42, [36, 48])):
            with self.subTest(x=x):
                result = compile_with_first_column(x)
                by_id = dict(zip(result["call_outputs"], result["calls"]))
                self.assertEqual([x, 30], by_id["mounting_1"][1]["center"])
                self.assertEqual([x, 170], by_id["mounting_3"][1]["center"])
                self.assertEqual([[0, 245], [320, 245], [320, 255], [0, 255]], by_id["top_edges.outline"][1]["vertices"])
                top_lines = [by_id[output][1] for output in result["view_outputs"]["top"] if by_id[output][0] == "draw_line"]
                self.assertEqual([160, 188], [line["start"][0] for line in top_lines if line["layer"] == "0"])
                self.assertEqual(first_edges + [82, 94, 116, 144],
                                 [line["start"][0] for line in top_lines if line["layer"] == "HIDDEN"])
                self.assertTrue(all(line["start"][1] == 245 and line["end"][1] == 255 for line in top_lines))
                self.assertEqual(("dimension_create", {"kind": "rotated", "rotation": 0, "layer": "DIM",
                                                        "points": [[0, 0], [x, 30], [20, -15]]}), by_id["hole_x"])
                self.assertEqual([x, 30], by_id["hole_y"][1]["points"][1])
                self.assertAlmostEqual(1.5707963267948966, by_id["hole_y"][1]["rotation"])
                self.assertEqual([[x - 6, 30], [x + 6, 30]], by_id["hole_diameter"][1]["points"])
                spans = [(20, first_edges[0]), (first_edges[1], 82), (94, 116), (144, 160)]
                for index, (left, right) in enumerate(spans, 1):
                    boundary = f"section_aa.material_{index}"
                    hatch = f"section_aa.hatch_{index}"
                    self.assertEqual(("draw_polyline", {"layer": "SECTION", "closed": True, "vertices": [
                        [360 + left, 120], [360 + right, 120], [360 + right, 130], [360 + left, 130],
                    ]}), by_id[boundary])
                    self.assertEqual("cut", result["call_views"][result["call_outputs"].index(boundary)])
                    self.assertEqual({"id": hatch, "kind": "hatch", "boundary_refs": [boundary], "view": "cut",
                                      "pattern": "ANSI31", "layer": "SECTION", "outputs": [hatch]},
                                     result["runtime_operations"][index - 1])
                    self.assertIn(hatch, result["view_outputs"]["cut"])
                self.assertIn("cut.cut_line", result["view_outputs"]["front"])
                self.assertEqual("VIEW_LABEL", by_id["section_aa.caption"][1]["layer"])
                self.assertEqual({"entity_type": "HATCH", "layer": "SECTION", "minimum": 4},
                                 result["requirements"][0]["expected"])

    def test_plate_section_clips_outline_and_uses_the_chord_for_off_center_holes(self):
        raw = {
            "views": [
                {"id": "front", "kind": "front", "origin": [0, 0]},
                {"id": "top", "kind": "top", "parent_view": "front", "origin": [0, 100]},
                {"id": "cut", "kind": "section", "parent_view": "front", "origin": [200, 100],
                 "section": {"label": "A-A", "cutting_line": [[25, 65], [25, 10]], "viewing_direction": "right"}},
            ],
            "features": [
                {"id": "body", "kind": "notched_plate", "view": "front", "geometry": {
                    "width": 100, "height": 60, "notches": [{"edge": "left", "start": 30, "width": 10, "depth": 30}],
                }},
                {"id": "off_center", "kind": "hole", "view": "front", "geometry": {"center": [28, 20], "radius": 5}},
                {"id": "tangent", "kind": "hole", "view": "front", "geometry": {"center": [30, 50], "radius": 5}},
            ],
            "operations": [
                {"id": "edge", "kind": "plate_edge_view",
                 "inputs": {"view": "top", "outline": "body", "feature_refs": ["off_center", "tangent"]},
                 "parameters": {"thickness": 8}},
                {"id": "derived", "kind": "plate_section_view", "inputs": {"view": "cut", "source": "edge"}},
            ],
        }
        plan, compiled = normalize_plan(None, raw)
        by_id = dict(zip(compiled["call_outputs"], compiled["calls"]))
        self.assertEqual([
            [[140, 100], [160, 100], [160, 108], [140, 108]],
            [[170, 100], [176, 100], [176, 108], [170, 108]],
            [[184, 100], [190, 100], [190, 108], [184, 108]],
        ], [by_id[f"derived.material_{i}"][1]["vertices"] for i in range(1, 4)])
        self.assertEqual(compiled, normalize_plan(None, plan.model_dump(mode="json"))[1])
        authored_label = {"id": "cut_label", "kind": "text", "inputs": {"view": "cut"},
                          "parameters": {"content": "A-A 剖视 1:1", "insertion_point": [0, -16],
                                         "height": 4, "layer": "VIEW_LABEL"}}
        _, labeled = normalize_plan(None, {**raw, "operations": [*raw["operations"], authored_label]})
        self.assertIn("cut_label", labeled["view_outputs"]["cut"])
        self.assertNotIn("derived.caption", labeled["call_outputs"])

        section = raw["views"][2]["section"]
        section["cutting_line"] = [[110, 10], [110, 60]]
        with self.assertRaisesRegex(ValueError, "没有可绘制的板件材料"):
            normalize_plan(None, raw)
        section["cutting_line"] = [[25, 10], [26, 60]]
        with self.assertRaisesRegex(ValueError, "观察方向必须垂直"):
            normalize_plan(None, raw)
        raw["operations"][1]["inputs"]["source"] = "missing"
        with self.assertRaisesRegex(ValidationError, "source 必须引用 plate_edge_view"):
            normalize_plan(None, raw)

    def test_plate_drawing_materializes_metadata_and_missing_overall_dimensions(self):
        raw = {
            "views": [
                {"id": "front", "kind": "front", "name": "正视图", "origin": [0, 0]},
                {"id": "top", "kind": "top", "name": "俯视图", "origin": [0, 80], "parent_view": "front"},
            ],
            "features": [{"id": "plate", "kind": "rectangular_plate", "view": "front",
                          "geometry": {"width": 100, "height": 60}}],
            "operations": [
                {"id": "projection", "kind": "plate_edge_view", "inputs": {"view": "top", "outline": "plate"},
                 "parameters": {"thickness": 10}},
                {"id": "width_from_model", "kind": "aligned_dimension", "inputs": {"view": "front"},
                 "parameters": {"points": [[0, 0], [100, 0], [50, -15]]}},
            ],
            "presentation": {"title": "阶梯安装板", "drawing_number": "EA-LINK-42",
                             "technical_notes": ["板厚 10 mm。"]},
        }
        plan, compiled = normalize_plan(None, raw)
        self.assertEqual(["rotated_dimension", "anchored_dimension", "view_label", "view_label", "title_block", "title_block",
                          "title_block", "technical_note"], [annotation.kind for annotation in plan.annotations])
        dims = [args for name, args in compiled["calls"] if name == "dimension_create"]
        self.assertEqual(3, len(dims))
        self.assertEqual([[0, 0], [0, 60]], dims[1]["points"][:2])
        self.assertEqual([[100, 80], [100, 90]], dims[-1]["points"][:2])
        texts = {args["content"]: args["layer"] for name, args in compiled["calls"] if name == "text_create"}
        self.assertEqual({"正视图": "VIEW_LABEL", "俯视图": "VIEW_LABEL",
                          "阶梯安装板": "TITLE_BLOCK", "图号：EA-LINK-42": "TITLE_BLOCK",
                          "单位：mm": "TITLE_BLOCK", "板厚 10 mm。": "TECHNICAL_NOTE"}, texts)
        _, normalized_again = normalize_plan(None, plan.model_dump(mode="json"))
        self.assertEqual(compiled["calls"], normalized_again["calls"])
        authored_labels = [
            {"id": f"label_{view}", "kind": "text", "inputs": {"view": view},
             "parameters": {"content": f"{name} 1:1", "insertion_point": [28, -16], "height": 4, "layer": "VIEW_LABEL"}}
            for view, name in (("front", "正视图"), ("top", "俯视图"))
        ]
        _, labeled = normalize_plan(None, {**raw, "operations": [*raw["operations"], *authored_labels]})
        self.assertEqual(["正视图 1:1", "俯视图 1:1"], [args["content"] for name, args in labeled["calls"]
                                                          if name == "text_create" and args["layer"] == "VIEW_LABEL"])

        raw["presentation"]["omit_annotations"] = ["view_labels", "dimensions"]
        _, filtered = normalize_plan(None, raw, include_title_block=False)
        self.assertEqual([{"content": "板厚 10 mm。", "layer": "TECHNICAL_NOTE", "height": 3.5,
                           "insertion_point": [120, 55], "style": "ENGINEER_CN"}],
                         [args for name, args in filtered["calls"] if name == "text_create"])
        self.assertEqual(1, sum(name == "dimension_create" for name, _ in filtered["calls"]))

    def test_legacy_geometry_converts_to_v2_operations(self):
        class Legacy:
            def model_dump(self, mode="python"):
                return {
                    "unit": "mm",
                    "entities": [{"kind": "circle", "points": [[10, 20]], "radius": 5,
                                  "closed": False, "component_id": None}],
                    "dimensions": [{"kind": "diametric", "points": [[5, 20], [15, 20]],
                                    "leader_length": 4, "layer": "DIM"}],
                    "texts": [{"role": "note", "content": "测试", "insertion_point": [0, 0],
                               "height": 3, "layer": "NOTE", "style": "ENGINEER_CN"}],
                    "stages": [], "assumptions": [], "output_title": None,
                }

        plan = legacy_to_plan(Legacy())
        compiled = compile_plan(plan)

        self.assertEqual(1, len(plan.features))
        self.assertEqual(["feature_1", "dimension_1", "text_1"], compiled["call_outputs"])
        self.assertEqual("draw_circle", compiled["calls"][0][0])
        self.assertEqual("dimension_create", compiled["calls"][1][0])
        self.assertEqual("technical_note", plan.operations[1].kind)
        self.assertEqual("NOTE", compiled["calls"][2][1]["layer"])

    def test_annotation_roles_default_to_distinct_preview_layers(self):
        _, compiled = normalize_plan(None, {
            "plan_version": 2,
            "annotations": [
                {"id": "view_caption", "kind": "text", "parameters": {
                    "role": "view", "content": "正面", "insertion_point": [0, 0], "height": 3}},
                {"id": "title", "kind": "title_block", "parameters": {
                    "content": "底板", "insertion_point": [0, 10], "height": 3, "layer": None}},
                {"id": "note", "kind": "technical_note", "parameters": {
                    "content": "单位为毫米", "insertion_point": [0, 20], "height": 3}},
            ],
        })

        self.assertEqual(
            [("text_create", "VIEW_LABEL"), ("text_create", "TITLE_BLOCK"),
             ("text_create", "TECHNICAL_NOTE")],
            [(name, arguments["layer"]) for name, arguments in compiled["calls"]],
        )

    def test_legacy_geometry_preserves_closed_polyline(self):
        class Legacy:
            def model_dump(self, mode="python"):
                return {
                    "unit": "mm",
                    "entities": [{"kind": "polyline", "points": [[0, 0], [100, 0], [100, 60], [0, 60]],
                                  "closed": True, "component_id": None}],
                    "dimensions": [], "texts": [], "stages": [], "assumptions": [], "output_title": None,
                }

        plan = legacy_to_plan(Legacy())
        compiled = compile_plan(plan)

        self.assertTrue(plan.features[0].geometry["closed"])
        self.assertTrue(compiled["calls"][0][1]["closed"])

    def test_unknown_reference_is_rejected(self):
        with self.assertRaises(ValueError):
            CadPlanV2.model_validate({
                "plan_version": 2,
                "operations": [{"id": "bad", "kind": "hatch",
                                 "inputs": {"boundaries": ["missing"]}}],
            })

    def test_v2_keeps_coordinate_system_and_accepts_flat_requirement_fields(self):
        plan = CadPlanV2.model_validate({
            "plan_version": 2,
            "coordinate_system": {"model": "world", "sheet": "paper"},
            "features": [{"id": "bore", "kind": "circle", "geometry": {
                "center": [10, 20], "radius": 16,
            }}],
            "requirements": [{"id": "bore_diameter", "kind": "dimension", "target": "bore",
                              "expected": {"diameter": 32, "tolerance": 0.001}}],
        })

        self.assertEqual("world", plan.coordinate_system.model)
        self.assertEqual(32, compile_plan(plan)["requirements"][0]["expected"]["value"])

    def test_output_ids_are_unique_across_the_plan(self):
        with self.assertRaises(ValueError):
            CadPlanV2.model_validate({
                "operations": [
                    {"id": "first", "kind": "text", "outputs": ["result"]},
                    {"id": "second", "kind": "text", "outputs": ["result"]},
                ],
            })

    def test_operation_dependency_cycles_are_rejected(self):
        with self.assertRaises(ValueError):
            CadPlanV2.model_validate({
                "operations": [
                    {"id": "first", "kind": "hatch", "depends_on": ["second"]},
                    {"id": "second", "kind": "hatch", "depends_on": ["first"]},
                ],
            })

    def test_operations_follow_declared_dependencies(self):
        plan = CadPlanV2.model_validate({
            "operations": [
                {"id": "second", "kind": "text", "depends_on": ["first"],
                 "parameters": {"content": "second", "insertion_point": [0, 0], "height": 2}},
                {"id": "first", "kind": "text",
                 "parameters": {"content": "first", "insertion_point": [0, 0], "height": 2}},
            ],
        })

        self.assertEqual("first", compile_plan(plan)["calls"][0][1]["content"])

    def test_invalid_geometry_and_requirement_target_fail_during_compilation(self):
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "features": [{"id": "bore", "kind": "circle", "geometry": {"center": [1, 2]}}],
                "operations": [{"id": "axis", "kind": "centerline", "inputs": {"feature_refs": "bore"}}],
            })

        bad_target = {
            "requirements": [{"id": "missing", "kind": "entity_exists", "target": "ghost"}],
        }
        with self.assertRaises(ValueError):
            CadPlanV2.model_validate(bad_target)

    def test_invalid_line_geometry_is_rejected(self):
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "operations": [{"id": "hidden", "kind": "hidden_line",
                                "parameters": {"lines": [{"start": [0, 0], "end": [float("inf"), 1]}]}}],
            })

    def test_centerline_points_compile_one_segment_per_operation(self):
        operations = []
        expected = []
        outputs = []
        for x in range(40, 281, 48):
            for y in (30, 170):
                for start, end in (([x - 9, y], [x + 9, y]), ([x, y - 9], [x, y + 9])):
                    operation_id = f"axis_{len(operations) + 1}"
                    output_id = f"line_{len(operations) + 1}"
                    operations.append({
                        "id": operation_id, "kind": "centerline", "inputs": {"view": "front"},
                        "parameters": {"points": [start, end], "layer": "CENTER"},
                        "outputs": [output_id],
                    })
                    expected.append(("draw_line", {"start": start, "end": end, "layer": "CENTER"}))
                    outputs.append(output_id)

        plan, compiled = normalize_plan(None, {
            "views": [{"id": "front", "kind": "front"}],
            "operations": operations,
        })

        self.assertEqual(24, len(plan.operations))
        self.assertTrue(all("segments" in operation.parameters for operation in plan.operations))
        self.assertEqual(expected, compiled["calls"])
        self.assertEqual(outputs, compiled["view_outputs"]["front"])

    def test_centerline_rejects_invalid_or_conflicting_points(self):
        invalid_parameters = (
            {"points": [[0, 0]]},
            {"points": [[0, 0], [0, 0]]},
            {"points": [[0, 0], [0, float("inf")]]},
            {"points": [[0, 0], [0, 1]], "segments": [[[0, 0], [5, 0]]]},
        )
        for parameters in invalid_parameters:
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                normalize_plan(None, {
                    "operations": [{"id": "axis", "kind": "centerline", "parameters": parameters}],
                })

    def test_large_compiled_plan_replaces_oversized_stage(self):
        plan, compiled = normalize_plan(None, {
            "features": [{"id": f"line_{i}", "kind": "line",
                          "geometry": {"points": [[i, 0], [i, 1]]}} for i in range(77)],
            "stages": [{"title": "全部", "entity_count": 77}],
        })

        self.assertEqual(1, len(plan.stages))
        self.assertEqual(77, len(compiled["calls"]))
        self.assertEqual([60, 17], [stage["entity_count"] for stage in compiled["stages"]])

    def test_coordinate_frame_and_section_plane_are_typed_and_validated(self):
        plan = CadPlanV2.model_validate({
            "coordinate_system": {
                "model_axes": [[1, 0], [0, 1]],
            },
            "views": [{"id": "top", "kind": "top", "origin": [0, 0]},
                       {"id": "section_a", "kind": "section", "parent_view": "top", "origin": [200, 0], "direction": "section",
                       "section": {"label": "A-A", "cutting_line": [[100, 40], [100, 80]],
                                    "viewing_direction": "right"}}],
        })
        self.assertEqual("A-A", plan.views[1].section.label)
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "views": [{"id": "section_a", "kind": "section"}],
            })
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "coordinate_system": {"model_axes": [[2, 0], [0, 1]]},
            })

    def test_multi_view_and_non_default_coordinates_are_not_silently_compiled(self):
        with self.assertRaisesRegex(ValueError, "非默认 coordinate_system"):
            compile_plan(CadPlanV2.model_validate({
                "coordinate_system": {"sheet_origin": [10, 0]},
            }))

    def test_views_transform_features_annotations_and_compile_section_marks(self):
        plan = CadPlanV2.model_validate({
            "views": [
                {"id": "front", "kind": "front", "origin": [100, 100], "scale": 2},
                {"id": "section_a", "kind": "section", "parent_view": "front",
                 "origin": [300, 100], "scale": 1,
                 "section": {"label": "A-A", "cutting_line": [[20, 0], [20, 40]],
                              "viewing_direction": "right"}},
            ],
            "features": [
                {"id": "bore", "kind": "circle", "view": "front", "geometry": {
                    "center": [10, 5], "radius": 4,
                }},
                {"id": "section_profile", "kind": "polyline", "view": "section_a", "geometry": {
                    "points": [[0, 0], [20, 0], [20, 10]], "closed": True,
                }},
            ],
            "operations": [{"id": "axis", "kind": "centerline", "inputs": {
                "view": "front", "feature_refs": ["bore"],
            }}],
            "requirements": [{"id": "front_circle", "kind": "entity_exists", "view": "front",
                              "target": "bore", "entity_type": "CIRCLE", "minimum": 1}],
        })

        compiled = compile_plan(plan)

        self.assertEqual([120, 110], compiled["calls"][0][1]["center"])
        self.assertEqual(8, compiled["calls"][0][1]["radius"])
        self.assertEqual([300, 100], compiled["calls"][1][1]["vertices"][0])
        self.assertEqual("front", compiled["call_views"][2])
        self.assertIn("section_a.cut_line", compiled["view_outputs"]["front"])
        self.assertIn("section_profile", compiled["view_outputs"]["section_a"])
        self.assertEqual("front", compiled["requirements"][0]["view"])

    def test_operation_parameters_are_registered_and_type_references_are_checked(self):
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "operations": [{"id": "fill", "kind": "hatch", "inputs": {"boundaries": ["missing"]},
                                "parameters": {"pattern": "ANSI31", "unexpected": True}}],
            })

    def test_hidden_line_feature_references_are_validated_before_compiler_support(self):
        plan = CadPlanV2.model_validate({
            "features": [
                {"id": "edge", "kind": "line", "geometry": {
                    "points": [[0, 0], [20, 0]],
                }},
                {"id": "hole", "kind": "circle", "geometry": {
                    "center": [10, 10], "radius": 3,
                }},
            ],
            "operations": [{"id": "hidden", "kind": "hidden_line",
                            "inputs": {"feature_refs": ["edge", "hole"]},
                            "parameters": {"layer": "HIDDEN"}}],
        })
        with self.assertRaisesRegex(ValueError, "feature_refs 投影尚未实现"):
            compile_plan(plan)
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "features": [{"id": "bore", "kind": "circle", "geometry": {
                    "center": [0, 0], "radius": 5,
                }}],
                "operations": [{"id": "axis", "kind": "centerline",
                                "inputs": {"feature_refs": ["section_view"]}}],
                "views": [{"id": "top", "kind": "top", "origin": [0, 0]},
                           {"id": "section_view", "kind": "section", "parent_view": "top", "origin": [100, 0], "section": {
                    "label": "A-A", "cutting_line": [[0, 0], [0, 20]], "viewing_direction": "right",
                }}],
            })

    def test_views_reject_parent_cycles_and_3d_features_are_rejected(self):
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "views": [
                    {"id": "first", "kind": "front", "parent_view": "second"},
                    {"id": "second", "kind": "right", "parent_view": "first"},
                ],
            })
        with self.assertRaises(ValidationError):
            CadPlanV2.model_validate({
                "features": [{"id": "bore", "kind": "cylindrical_bore", "geometry": {
                    "center": [0, 0, 10], "radius": 5,
                }}],
            })

    def test_model_plan_aliases_normalize_into_confirmation_plan(self):
        raw = {
            "plan_version": 2,
            "unit": "mm",
            "coordinate_system": {"model": "plate_face_xy", "model_origin": [0, 0],
                                  "model_axes": [[1, 0], [0, 1]]},
            "features": [
                {"id": "plate", "kind": "rectangular_plate",
                 "geometry": {"face_vertices": [[0, 0], [160, 0], [160, 100], [0, 100]]}},
                {"id": "holes", "kind": "hole_pattern",
                 "geometry": {"diameter": 14, "centers": [[20, 20], [140, 20], [20, 80], [140, 80]]}},
                {"id": "cut", "kind": "section_path", "view": "front",
                 "geometry": {"line": [[-8, 20], [168, 20]]}},
            ],
            "views": [
                {"id": "front", "kind": "orthographic", "direction": "front", "origin": [25, 120]},
                {"id": "top", "kind": "orthographic", "direction": "top", "parent_view": "front", "origin": [25, 60]},
                {"id": "section_AA", "kind": "section", "direction": "section", "parent_view": "front", "origin": [220, 120],
                 "section": {"cutting_line": [[-8, 20], [168, 20]], "label": "A", "viewing_direction": "up"}},
            ],
            "operations": [
                {"id": "draw_front", "kind": "project_visible", "inputs": {"features": ["plate", "holes"], "view": "front"}},
                {"id": "draw_centerlines", "kind": "centerline", "inputs": {"feature": "holes", "targets": ["front_hole_circles"]},
                 "parameters": {"layer": "CENTER"}},
                {"id": "draw_hidden", "kind": "hidden_line", "inputs": {"feature": "holes", "view": "top", "target": "top_outline"},
                 "parameters": {"x_coordinates": [13, 27, 133, 147], "layer": "HIDDEN"}},
                {"id": "drawing_texts", "kind": "texts", "inputs": {"views": ["front", "top"]},
                 "parameters": {"coordinate_space": "sheet", "texts": [
                     {"role": "view", "content": "主视图", "insertion_point": [95, 99], "height": 3.5}
                 ]}},
            ],
            "requirements": [
                {"id": "req_size", "kind": "geometry_check", "target": "plate",
                 "expected": {"length_mm": 160, "width_mm": 100}},
                {"id": "req_holes", "kind": "geometry_check", "target": "holes",
                 "expected": {"quantity": 4, "diameter_mm": 14}},
            ],
        }

        plan, compiled = normalize_plan(None, raw)

        self.assertEqual("plate", plan.features[0].kind)
        self.assertEqual(4, len([feature for feature in plan.features if feature.properties.get("pattern") == "holes"]))
        self.assertTrue(any(item.kind == "deferred" and item.id == "req_size" for item in plan.requirements))
        self.assertGreaterEqual(len(compiled["calls"]), 5)
        self.assertIn("normalization_warnings", plan.presentation)


if __name__ == "__main__":
    unittest.main()
