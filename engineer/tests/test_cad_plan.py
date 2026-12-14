import unittest

from pydantic import ValidationError

from cad_plan import CadPlanV2, compile_plan, legacy_to_plan, normalize_plan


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
            raw["operations"].append({"id": f"hatch_{index}", "kind": "hatch",
                                      "inputs": {"view": "cut", "boundary": boundary},
                                      "parameters": {"pattern": "ANSI31", "layer": "SECTION"}})

        plan, compiled = normalize_plan(None, raw)

        self.assertEqual(["hatch"] * 3, [op.kind for op in plan.operations])
        self.assertEqual(
            [([f"material_{i}"], [f"hatch_{i}"], "cut", "ANSI31", "SECTION") for i in range(1, 4)],
            [(op["boundary_refs"], op["outputs"], op["view"], op["pattern"], op["layer"])
             for op in compiled["runtime_operations"]],
        )
        self.assertEqual(3, compiled["requirements"][0]["expected"]["minimum"])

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
        self.assertEqual(["rotated_dimension", "view_label", "view_label", "title_block", "title_block",
                          "title_block", "technical_note"], [annotation.kind for annotation in plan.annotations])
        dims = [args for name, args in compiled["calls"] if name == "dimension_create"]
        self.assertEqual(2, len(dims))
        self.assertEqual([[0, 0], [0, 60]], dims[-1]["points"][:2])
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
