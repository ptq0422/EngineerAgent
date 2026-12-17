import unittest

from cad_presentation import _arrange_dimensions, saved_lane_warnings
from cad_plan import normalize_plan


class DimensionLaneTests(unittest.TestCase):
    def test_interior_spans_avoid_crossing_nearby_geometry_on_both_axes(self):
        for swap in (True, False):
            def xy(x, y):
                return [y, x] if swap else [x, y]
            points = [xy(40, 32), xy(60, 32), xy(50, 104)]
            calls = [("dimension_create", {"kind": "aligned", "points": points})]
            calls += [("draw_line", {"start": xy(10, y), "end": xy(90, y)}) for y in [33, 36, 39, 42]]
            _arrange_dimensions(calls, range(len(calls)), (0, 0, 100, 100), 1, 3, move=True)
            arranged = calls[0][1]["points"]
            self.assertEqual(points[:2], arranged[:2])
            self.assertTrue(23 < arranged[-1][0 if swap else 1] < 32)

    def test_saved_native_crossings_ignore_endpoints_and_report_missing_graphics(self):
        calls = [("dimension_create", {"kind": "aligned", "annotation_scale": 1})]
        calls += [("draw_line", {})] * 4
        ids = ["span", "a", "b", "c", "d"]
        facts = {key: {"start": [x, -1], "end": [x, 1]} for x, key in zip([0, 10, 20, 30], ids[1:])}
        self.assertIn("缺少", saved_lane_warnings(calls, ids, facts)[0]["message"])
        facts["span"] = {"annotation_lines": [[[0, 0], [30, 0]]]}
        self.assertEqual([], saved_lane_warnings(calls, ids, facts))
        facts["span"]["annotation_lines"][0][1][0] = 40
        warning, = saved_lane_warnings(calls, ids, facts)
        self.assertEqual("span", warning["output"])
        self.assertIn("3 段", warning["message"])

    def test_overlapping_native_shafts_are_not_shared_extension_lines(self):
        calls = [("dimension_create", {"kind":"rotated"})] * 2
        geometry = {key:{"axis":"x", "dimension_point":[0,10],
                         "annotation_lines":[[[0,0],[0,10]],[[start,10],[start+8,10]]]}
                    for key,start in (("first",0),("next",8))}
        self.assertEqual([], saved_lane_warnings(calls, list(geometry), geometry))
        geometry["next"]["annotation_lines"][1][0][0] = 6
        warning, = saved_lane_warnings(calls, list(geometry), geometry)
        self.assertTrue(warning["conflict"])
        self.assertEqual("next", warning["output"])

    def test_explicit_anchor_position_survives_automatic_layout_and_repair_selection(self):
        plan = {"features": [{"kind":"polyline", "id":"plate", "geometry":{
            "points":[[0,0],[100,0],[100,80],[0,80]],"closed":True}}],
            "operations":[{"id":"width","kind":"anchored_dimension",
                           "inputs":{"anchors":["plate:vertex.0","plate:vertex.1"]},
                           "parameters":{"position":[50,-25]}}]}
        _, compiled = normalize_plan(None, plan, layout_annotations=True)
        args = compiled["calls"][compiled["call_outputs"].index("width")][1]
        self.assertEqual([50,-25], args["points"][-1])
        rule = next(r for r in compiled["requirements"] if r["id"] == "__auto_layout")
        self.assertIn("width", rule["expected"]["fixed_dimensions"])
