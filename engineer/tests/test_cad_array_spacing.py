from copy import deepcopy
from unittest import TestCase

from cad_array_spacing import solve_columns
from cad_excel_revision import excel_revision_mode, plan_excel_revision
from test_cad_excel_revision import attachment, fixture


class SpacingTests(TestCase):
    def test_bound_corner_radius_uses_normalized_arcs(self):
        from cad_geometry_checks import rounded_rectangle_geometry
        from cad_parameter_guard import check_parameter_revision
        plan = fixture()["plan"]
        model = plan["planV2"]
        plate = model["features"][0]["geometry"]
        points, bulges = rounded_rectangle_geometry([0, 0], 240, 140, 10)
        plate.update(points=points, bulges=bulges)
        path = "features.plate.geometry.radius"
        plan["drawingParameters"].append(dict(id="fillet", bindings=[dict(path=path, value=10, unit="mm")]))
        self.assertEqual(["plate"], check_parameter_revision(plan, model)[path])
        changed = deepcopy(model)
        points, bulges = rounded_rectangle_geometry([0, 0], 240, 140, 14)
        changed["features"][0]["geometry"].update(points=points, bulges=bulges, radius=10)
        with self.assertRaisesRegex(ValueError, "实际 14"):
            check_parameter_revision(plan, changed)

    def test_rounded_plate_checks_real_edge_clearance(self):
        from cad_array_spacing import apply_pitch
        from cad_geometry_checks import rounded_rectangle_geometry
        plan = fixture()["plan"]
        model = plan["planV2"]
        rule = next(row for row in plan["requirements"] if row["id"] == "source_acceptance:1")
        plate = model["features"][0]["geometry"]
        points, bulges = rounded_rectangle_geometry([0, 0], 240, 140, 60)
        plate.update(points=points, bulges=bulges)
        change = apply_pitch(deepcopy(model), rule, (90, 95, "mm"), "center")
        self.assertEqual([25, 120, 215], change["columnsAfter"])
        with self.assertRaisesRegex(ValueError, "孔边"):
            apply_pitch(deepcopy(model), rule, (90, 110, "mm"), "center")
        plate["bulges"][1] *= 0.5
        with self.assertRaisesRegex(ValueError, "矩形底板"):
            apply_pitch(model, rule, (90, 95, "mm"), "center")

    def test_pattern_pitch_binding_survives_repeated_updates(self):
        base = fixture()
        plan = base["plan"]
        path = "hole_patterns.grid.pitch_x"
        fact = deepcopy(plan["drawingParameters"][0])
        fact.update(id="spacing", value=90, unit="mm", bindings=[dict(path=path, value=90, unit="mm")])
        fact["evidence"][0].update(cell="G2", value=90, unit="mm")
        plan["drawingParameters"].append(fact)
        plan["geometry"]["parameter_bindings"][path] = "spacing"
        frozen = deepcopy(base)
        with self.assertRaisesRegex(ValueError, "请选择定位基准"):
            plan_excel_revision(base, {}, attachment("new", G2=95))
        revised = plan_excel_revision(base, {}, attachment("new", G2=95), "center")
        self.assertEqual(frozen, base)
        self.assertEqual(95, revised["drawingParameters"][-1]["bindings"][0]["value"])
        self.assertEqual([25, 120, 215], revised["excelRevision"]["changes"][-1]["columnsAfter"])
        restored = plan_excel_revision({"plan": revised}, {}, attachment("again", G2=90), "center")
        self.assertEqual([30, 120, 210], restored["excelRevision"]["changes"][-1]["columnsAfter"])

    def test_only_identical_pitch_aliases_are_merged(self):
        from cad_axis_layout import normalize_pitch_bindings
        path = "hole_patterns.grid.pitch_x"
        for prefix in ("", "axis_layout."):
            alias = "features.group.geometry." + prefix + "pitch_x"
            g = {"pitch_x": 90}
            draft = dict(features=[dict(id="group", kind="hole_pattern", geometry={"axis_layout": g} if prefix else g)],
                         hole_patterns=[dict(id="grid", holes=["group"], pitch_x=90)])
            bindings = {path: "pitch", alias: "pitch"}
            cleaned, result = normalize_pitch_bindings(draft, bindings)
            self.assertEqual({path: "pitch"}, result)
            self.assertNotIn("pitch_x", str(cleaned["features"]))
            self.assertEqual(90, g["pitch_x"])
            with self.assertRaisesRegex(ValueError, "来源冲突"):
                normalize_pitch_bindings(draft, {path: "pitch", alias: "other"})
            g["pitch_x"] = 95
            with self.assertRaisesRegex(ValueError, "数值冲突"):
                normalize_pitch_bindings(draft, bindings)

    def test_pitch_check_tracks_movement(self):
        base = fixture()
        plan = base["plan"]
        path = "requirements.spacing.expected.value"
        plan["planV2"]["requirements"].append(dict(id="spacing", kind="linear_dimension_relation",
            view="front", target="pitch", expected=dict(value=90, unit="mm", axis="x",
            anchors=["holes_1:center", "holes_2:center"])))
        fact = deepcopy(plan["drawingParameters"][0])
        fact.update(id="spacing", value=90, unit="mm", bindings=[dict(path=path, value=90, unit="mm")])
        fact["evidence"][0].update(cell="G2", value=90, unit="mm")
        plan["drawingParameters"].append(fact)
        plan["geometry"]["parameter_bindings"][path] = "spacing"
        revised = plan_excel_revision(base, {}, attachment("new", G2=95), "center")
        self.assertEqual([25, 120, 215], revised["excelRevision"]["changes"][-1]["columnsAfter"])
        self.assertEqual(95, revised["planV2"]["requirements"][-1]["expected"]["value"])
        self.assertEqual(90, plan["planV2"]["requirements"][-1]["expected"]["value"])

    def test_variable_count_and_nonzero_origin(self):
        for n in range(2, 15):
            xs = [13 + i * 6 for i in range(n)]
            for datum in ("left", "right", "center"):
                cols = solve_columns(xs, 5.5, datum, (10, 110))
                self.assertEqual([5.5] * (n - 1), [b-a for a, b in zip(cols, cols[1:])])
                if datum == "center":
                    self.assertEqual(cols[0]-10, 110-cols[-1])
                else:
                    i = 0 if datum == "left" else -1
                    self.assertEqual(xs[i], cols[i])
        with self.assertRaisesRegex(ValueError, "固定两端"):
            solve_columns([0, 20], 21, "both", (-10,30))

    def test_multiple_revisions_and_explicit_modes(self):
        base = fixture()
        saved = deepcopy(base)
        for label, expected in [("固定左列",[30,125,220]),("固定右列",[20,115,210]),("孔阵列居中",[25,120,215])]:
            mode = excel_revision_mode("按新版 Excel 更新当前图纸，" + label)
            revision = plan_excel_revision(base, {}, attachment("next", G2=95, G3=1.6), mode)
            change = revision["excelRevision"]["changes"][-1]
            self.assertEqual(expected, change["columnsAfter"])
            self.assertEqual(95, revision["planV2"]["hole_patterns"][0]["pitch_x"])
            self.assertEqual(saved, base)
            again = plan_excel_revision({"plan": revision}, {}, attachment("final", G2=92, G3=1.6), "center")
            second = again["excelRevision"]["changes"][-1]
            self.assertEqual(expected, second["columnsBefore"])
            self.assertEqual([28,120,212], second["columnsAfter"])

    def test_preview_filters_candidates_without_committing_even_a_unique_solution(self):
        base = fixture()
        def preview(pitch):
            frozen = deepcopy(base)
            with self.assertRaisesRegex(ValueError, "G2") as error:
                plan_excel_revision(base, {}, attachment("new", G2=pitch))
            self.assertEqual(frozen, base)
            return str(error.exception)
        message = preview(95)
        self.assertIn("固定左列”（30 / 20 mm）", message)
        self.assertIn("固定右列”（20 / 30 mm）", message)
        self.assertIn("孔阵列居中”（25 / 25 mm）", message)
        self.assertNotIn("固定左列", preview(150))
        base["plan"]["geometry"]["parameter_bindings"]["features.holes_1.geometry.center.0"] = "pinned"
        message = preview(95)
        self.assertIn("固定左列", message)
        self.assertNotIn("固定右列", message)
        self.assertNotIn("孔阵列居中", message)

    def test_reject_conflicts_atomically(self):
        base = fixture()
        saved = deepcopy(base)
        for pitch, mode, error in [(95, "direct", "G2"), (95, "both", "固定两端"),
                                   (105, "left", "超出"), (14, "center", "相交")]:
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, error):
                plan_excel_revision(base, {}, attachment("next", G2=pitch, G3=1.6), mode)
            self.assertEqual(saved, base)
        with self.assertRaisesRegex(ValueError, "恰有一项"):
            plan_excel_revision(base, {}, attachment("next", G3=1.6), "center")
        with self.assertRaises(ValueError):
            excel_revision_mode("按新版 Excel 更新当前图纸，固定左列，固定右列")

    def test_respect_shared_coordinates_and_irregular_grids(self):
        base = fixture()
        bindings = base["plan"]["geometry"]["parameter_bindings"]
        bindings["features.holes_1.geometry.center.0"] = "pinned"
        with self.assertRaisesRegex(ValueError, "共享参数"):
            plan_excel_revision(base, {}, attachment("next", G2=95), "right")
        plan_excel_revision(base, {}, attachment("next", G2=95), "left")
        holes = base["plan"]["planV2"]["features"]
        next(item for item in holes if item["id"] == "holes_6")["geometry"]["center"][0] -= 1
        with self.assertRaisesRegex(ValueError, "等距阵列"):
            plan_excel_revision(base, {}, attachment("next", G2=95), "left")
