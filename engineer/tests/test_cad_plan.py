import unittest

from pydantic import ValidationError

from cad_plan import CadPlanV2, compile_plan, legacy_to_plan, normalize_plan


class CadPlanTests(unittest.TestCase):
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
