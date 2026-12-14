"""Contract-to-call checks independent of any particular drawing."""
import math
import unittest

from cad_plan import normalize_plan
from cad_resources import scan_resources, select_resources, verify_resources
from engineering_parameters import bind_plan_parameters


class DraftFidelityTests(unittest.TestCase):
    def test_diameter_uses_local_anchor_direction_and_keeps_true_size(self):
        for offset in [(3, 4), (-4, 3), (-3, -4), (0, -5), (5, 0), (0, 0)]:
            with self.subTest(offset=offset):
                x, y = offset
                _, compiled = normalize_plan(None, {
                    "views": [dict(id="detail", kind="detail", origin=[50, 100], scale=2)],
                    "features": [dict(id="port", view="detail", kind="circle",
                                      geometry=dict(center=[5, -2], radius=2))],
                    "annotations": [dict(id="size", kind="hole_diameter_dimension",
                                         inputs=dict(feature_refs=["port"]),
                                         parameters=dict(text_position=[5+x, -2+y]))],
                })
                args = compiled["calls"][compiled["call_outputs"].index("size")][1]
                a, b = args["points"]
                self.assertEqual(args["text_position"], [60+2*x, 96+2*y])
                self.assertAlmostEqual(math.dist(a, b)*args["measurement_scale"], 4)
                self.assertAlmostEqual(a[0]+b[0], 120)
                self.assertAlmostEqual(a[1]+b[1], 192)
                self.assertAlmostEqual((a[0]-60)*y, (a[1]-96)*x)

    def test_linked_cut_has_one_owner_and_rejects_conflicts(self):
        section = dict(label="B", cutting_line=[[0, -5], [0, 5]], viewing_direction="right")
        op = dict(id="mark", kind="section_mark", inputs=dict(view="face", section_view="cut"))
        draft = dict(views=[dict(id="face", kind="front", origin=[20, 20]),
                            dict(id="cut", kind="section", origin=[50, 20], parent_view="face", section=section)],
                     features=[dict(id="hub", view="face", kind="circle", geometry=dict(center=[0, 0], radius=3))])
        _, baseline = normalize_plan(None, draft)
        for kind in ("section_mark", "cutting_line"):
            op.update(kind=kind, parameters=section)
            _, result = normalize_plan(None, dict(draft, operations=[op]))
            self.assertEqual(result["calls"], baseline["calls"])
            self.assertEqual(result["call_outputs"].count("cut.cut_line"), 1)
            for change in [dict(viewing_direction="left"), dict(label="C"), dict(cutting_line=[[0, -5], [0, 6]])]:
                with self.subTest(kind=kind, change=change), self.assertRaises(ValueError):
                    normalize_plan(None, dict(draft, operations=[dict(op, parameters={**section, **change})]))

    def test_pattern_keeps_style_and_rejects_conflicting_alias(self):
        geo = dict(centers=[[0, 0], [20, 0]], diameter=4, linetype=" center ", line_style="CENTER")
        draft = dict(features=[dict(id="ports", kind="hole_pattern", geometry=geo)])
        _, compiled = normalize_plan(None, draft)
        calls = [c for c in compiled["calls"] if c[0] == "draw_circle"]
        self.assertEqual([a["_styling"] for _, a in calls], ["CENTER", "CENTER"])
        select_resources(scan_resources({}), calls)
        verify_resources(calls)
        geo["linetype"] = "DASHED"
        with self.assertRaisesRegex(ValueError, "line_style"):
            normalize_plan(None, draft)

    def test_bound_count_remains_independent_of_actual_array(self):
        rule = dict(id="qty", kind="feature_count", target="ports", expected=dict(count=9))
        draft = dict(unit="mm", requirements=[rule], features=[
            dict(id="ports", kind="hole_pattern", geometry=dict(centers=[[0, 0], [10, 0]], diameter=3))])
        path = "requirements.qty.expected.count"

        def bind(value, unit="count"):
            fact = dict(value=value, unit=unit, bindings=[])
            result = bind_plan_parameters(draft, {path: "n"}, {"n": fact}, {"rows": []})
            self.assertEqual(fact["bindings"], [dict(path=path, value=value, unit="count")])
            return result

        _, compiled = normalize_plan(None, bind(2))
        expected = next(r["expected"] for r in compiled["requirements"] if r["id"] == "qty")
        self.assertEqual(expected["count"], 2)
        self.assertEqual(rule["expected"]["count"], 9)
        with self.assertRaises(ValueError):
            normalize_plan(None, bind(3))
        for value, unit in [(True, "count"), (0, "count"), (2.5, "count"), (2, "mm")]:
            with self.assertRaises(ValueError):
                bind(value, unit)
        rule["kind"] = "feature_geometry"
        with self.assertRaises(ValueError):
            bind(2)
