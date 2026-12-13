from copy import deepcopy
from unittest import TestCase

from cad_array_spacing import solve_columns
from cad_excel_revision import excel_revision_mode, plan_excel_revision
from test_cad_excel_revision import attachment, fixture


class SpacingTests(TestCase):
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
