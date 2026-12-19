import math
import unittest
from unittest.mock import AsyncMock, patch

from cad_create_workflow import repair_created_dimensions
from cad_dimension_layout import chain_cost, exchange_lanes

from cad_presentation import _arrange_dimensions, saved_lane_warnings
from cad_plan import normalize_plan


class DimensionLaneTests(unittest.TestCase):
    def test_oblique_extents_and_empty_corners(self):
        from cad_presentation import check_saved_annotations
        calls = [("dimension_create", {"kind": "aligned", "points": [[0,0], [10,10], [0,10]],
                                        "annotation_scale": 1})]
        levels = _arrange_dimensions(calls, [0], (0,0,10,10), 1, 3, move=True)
        self.assertLessEqual(levels["left"], -5)
        self.assertGreaterEqual(levels["top"], 15)
        calls.append(("text_create", {"layer": "VIEW_LABEL"}))
        shape = {"axis": "aligned", "annotation_lines": [[[-5,5],[5,15]]],
                 "label_boxes": [[-1,9,1,11]]}
        def clear(bounds):
            inspected = {"note": {"bounds": bounds}, "dim": {"bounds": [[-5,0],[10,15]],
                         "measurement": 14, "dimension_scale": 1}}
            return check_saved_annotations(calls, ["dim","note"], inspected, {"dim": shape})[0]
        self.assertTrue(clear([[6,1],[8,3]]))
        self.assertFalse(clear([[2,12],[4,14]]))
        self.assertFalse(clear([[0,9],[1,10]]))
        shape["annotation_lines"] = []
        self.assertFalse(clear([[6,1],[8,3]]))

    def test_sheet_notes_reserve_view_caption_space(self):
        from cad_presentation import arrange_annotations
        calls = [("draw_line", {"start": [0,0], "end": [100,50]}),
                 ("text_create", {"layer": "VIEW_LABEL", "content": "View"}),
                 ("text_create", {"layer": "TECHNICAL_NOTE", "content": "Note"})]
        plan = {"calls": calls, "call_views": ["v", "v", "sheet"], "requirements": [],
                "call_outputs": ["edge", "caption", "note"]}
        arrange_annotations(plan, multiple_views=True, text_size=2, allow_note_columns=False)
        self.assertLess(calls[2][1]["insertion_point"][1], calls[1][1]["insertion_point"][1]-2)

    def test_short_label_can_move_outside_only_as_fallback(self):
        from cad_dimension_layout import linear_slides
        dim = {"axis": "x", "plane_z": 0, "witnesses": [[0,0],[8,0]], "label_boxes": [[3,4,5,6]]}
        facts = {"d": dim, "geometry": {"annotation_lines": [[[4,0],[4,10]]]}}
        self.assertFalse(linear_slides(facts, {}, ["d"], []))
        self.assertEqual(linear_slides(facts, {}, ["d"], [], outside=True)["d"], [-8,0])
        self.assertFalse(linear_slides(facts, {"note": [[-20,3,20,7]]}, ["d"], [], outside=True))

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

    def test_staggered_witnesses_use_projected_span_for_lane_order(self):
        # The inner 30 mm span has the larger diagonal between its witnesses.
        calls = [("dimension_create", {"kind":"rotated", "rotation":0, "points":points})
                 for points in ([[0,0],[80,0],[40,-3]], [[10,0],[40,95],[25,-3]])]
        _arrange_dimensions(calls, range(2), (0,0,100,100), 1, 3, move=True,
                            placements={0:"bottom", 1:"bottom"})
        outer, inner = (a["points"] for _, a in calls)
        self.assertLess(outer[2][1], inner[2][1])
        self.assertEqual(inner[:2], [[10,0],[40,95]])

    def test_reserve_fixed_lane_before_placing_shorter_chain(self):
        calls = [("dimension_create", {"kind":"aligned", "points":points})
                 for points in ([[20,0],[40,0],[30,-3]], [[0,0],[80,0],[40,-3]])]
        _arrange_dimensions(calls, range(2), (0,0,100,100), 1, 3, move=True,
                            placements={0:"bottom", 1:"fixed"})
        self.assertEqual(calls[1][1]["points"][-1], [40,-3])
        self.assertLess(calls[0][1]["points"][-1][1], -3)

    def test_hole_chain_can_change_free_side_but_respects_explicit_side(self):
        for placements, expected in [({},103), ({0:"left"},-3)]:
            calls = [("dimension_create", {"kind":"rotated", "rotation":math.pi/2,
                                           "points":[[90,30],[90,60],[-5,45]]}),
                     ("draw_circle", {"center":[90,30], "radius":2}),
                     ("draw_circle", {"center":[90,60], "radius":2})]
            _arrange_dimensions(calls, range(3), (0,0,100,100), 1, 3, move=True, placements=placements)
            self.assertEqual(calls[0][1]["points"], [[90,30],[90,60],[expected,45]])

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

class SavedChainTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def dimension(lo, hi, y):
        mid = (hi + lo) / 2
        return dict(axis="x", plane_z=0, dimension_point=[hi, y], measurement=hi-lo,
                    witnesses=[[lo, 0], [hi, 0]], label_boxes=[[mid-1, y+1, mid+1, y+3]],
                    annotation_lines=[[[lo, 0], [lo, y]], [[hi, 0], [hi, y]], [[lo, y], [hi, y]]])

    def setUp(self):
        self.original = {"A": self.dimension(0, 100, 10), "B": self.dimension(20, 40, 20)}
        self.corrected = {"A": self.dimension(0, 100, 20), "B": self.dimension(20, 40, 10)}
        self.frame = (0, -50, 100, 0)
        self.groups = {k: ("front", self.frame) for k in self.original}

    def test_only_exchange_free_offsets_on_same_side_and_view(self):
        self.assertEqual((0, 2, 0), chain_cost(self.original, self.original))
        self.assertEqual((0, 0, 0), chain_cost(self.corrected, self.corrected))
        self.assertEqual({"A":[100,20], "B":[40,10]}, exchange_lanes(self.original, {}, self.groups))
        for groups in ({"A": self.groups["A"]}, {**self.groups, "B": ("rear", self.frame)}):
            self.assertFalse(exchange_lanes(self.original, {}, groups))
        self.assertFalse(exchange_lanes(self.original, {"note":[[49,21,51,23]]}, self.groups))
        obstacles = {**self.original, "geometry":{"annotation_lines":[[[70,18],[70,22]]]}}
        self.assertFalse(exchange_lanes(obstacles, {}, self.groups))
        self.assertFalse(exchange_lanes(self.original, {}, self.groups, [{"center":[49,22],"radius":1}]))
        opposite = {**self.original, "B": self.dimension(20,40,-60)}
        self.assertFalse(exchange_lanes(opposite, {}, self.groups))

    async def test_native_roundtrip_accepts_only_verified_improvement(self):
        for saved, expected in [(self.corrected, {"A","B"}), (self.original, set()),
                                ({**self.corrected, "B":{**self.corrected["B"], "measurement":19}}, set())]:
            tool = AsyncMock()
            with patch("cad_create_workflow.read_saved_geometry", side_effect=[self.original, saved, self.original]):
                repaired = await repair_created_dimensions(None, tool, "draft", None, self.original, {}, set(),
                                                           lambda x,y:x==y, lane_groups=self.groups)
            self.assertEqual(expected, repaired)
            writes = [call.kwargs for call in tool.await_args_list if call.args[1]=="dimension_set_witnesses"]
            self.assertEqual(2 if expected else 4, len(writes))
            for row in writes:
                self.assertEqual(self.original[row["handle"]]["witnesses"], [row["first"], row["second"]])
            if not expected:
                for row in writes[-2:]:
                    self.assertEqual(self.original[row["handle"]]["dimension_point"], row["dimension_point"])
