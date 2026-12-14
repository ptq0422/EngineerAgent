import math
import unittest
from copy import deepcopy

from cad_plan import normalize_plan
from cad_presentation import _near_circle, _spread_diameters, check_saved_annotations


def rings(scale=1):
    return {
        "views": [dict(id="end", kind="front", scale=scale, origin=[35, 25])],
        "features": [dict(id=f"r{i}", kind="circle", view="end", geometry=dict(center=[18, 24], radius=r))
                     for i, r in enumerate([12, 19, 31])],
        "annotations": [dict(id=f"d{i}", kind="hole_diameter_dimension", inputs=dict(feature_refs=[f"r{i}"]),
                             parameters=dict(text_position=point))
                        for i, point in enumerate([[49, 24], [-24, 24], [69, 24]])],
    }


class DiameterClearanceTests(unittest.TestCase):
    def test_off_origin_rings_keep_true_diameters_and_separate_opposite_leaders(self):
        for scale in (0.25, 1, 1.5, 8):
            with self.subTest(scale=scale):
                draft = rings(scale)
                original = deepcopy(draft)
                _, result = normalize_plan(None, draft, layout_annotations=True)
                self.assertEqual(original, draft)
                self.assertEqual(result["calls"], normalize_plan(None, draft, layout_annotations=True)[1]["calls"])
                angles = []
                calls = dict(zip(result["call_outputs"], result["calls"]))
                for i, diameter in enumerate((24, 38, 62)):
                    circle = calls[f"r{i}"][1]
                    args = calls[f"d{i}"][1]
                    a, b = args["points"]
                    for point in (a, b):
                        self.assertAlmostEqual(math.dist(point, circle["center"]), circle["radius"])
                    self.assertAlmostEqual(math.dist(a, b)*args.get("measurement_scale", 1), diameter)
                    angle = math.atan2(a[1]-b[1], a[0]-b[0])
                    self.assertTrue(all(abs(math.sin(angle-other)) > 0.1 for other in angles))
                    angles.append(angle)

    def test_manual_layout_and_raw_dimensions_keep_their_endpoints(self):
        draft = rings()
        draft["presentation"] = {"layout": "manual"}
        _, manual = normalize_plan(None, draft, layout_annotations=True)
        self.assertEqual(manual["calls"][-3][1]["text_position"], [84, 49])
        self.assertTrue(all(a["points"][0][1] == a["points"][1][1] for _, a in manual["calls"][-3:]))
        draft.pop("presentation")
        draft["annotations"][0] = dict(id="explicit", kind="dimension", inputs=dict(view="end"),
                                       parameters=dict(kind="diametric", points=[[6, 24], [30, 24]],
                                                       text_position=[49, 24]))
        _, compiled = normalize_plan(None, draft, layout_annotations=True)
        args = compiled["calls"][compiled["call_outputs"].index("explicit")][1]
        self.assertEqual(args["points"], [[41, 49], [65, 49]])
        self.assertEqual(args["text_position"], [84, 49])

    def test_only_dense_groups_use_one_native_center_mark(self):
        draft = rings()
        _, result = normalize_plan(None, draft, layout_annotations=True)
        modes = [a.get("diameter_layout") for n, a in result["calls"] if n == "dimension_create"]
        self.assertEqual(modes, ["outside", "outside_shared_center", "outside_shared_center"])
        draft["annotations"].pop()
        _, pair = normalize_plan(None, draft, layout_annotations=True)
        self.assertFalse(any("diameter_layout" in a for _, a in pair["calls"]))
        draft = rings()
        draft["presentation"] = {"layout": "manual"}
        _, manual = normalize_plan(None, draft, layout_annotations=True)
        self.assertFalse(any("diameter_layout" in a for _, a in manual["calls"]))

    def test_saved_leader_cannot_pass_by_style_flag_alone(self):
        args = dict(kind="diametric", annotation_scale=0.4, diameter_layout="outside_shared_center")
        calls = [("dimension_create", args)]
        inspected = {"d": dict(measurement=20, dimension_scale=1)}
        fact = dict(witnesses=[[10, 0], [-10, 0]], label_boxes=[[15, 1, 18, 2]])
        leader = [[11, 0], [18, 0]]
        cross = [[[-1, 0], [1, 0]], [[0, -1], [0, 1]]]

        def check(lines):
            fact["annotation_lines"] = lines
            return check_saved_annotations(calls, ["d"], inspected, {"d": fact})

        self.assertTrue(check([leader])[0])
        for lines, reason in [([], "未找到"), ([leader, *cross], "重复"),
                              ([leader, fact["witnesses"]], "贯穿"), ([[[11, 5], [18, 5]]], "未找到")]:
            with self.subTest(reason=reason):
                passed, issues = check(lines)
                self.assertFalse(passed)
                self.assertIn(reason, issues[0])
        args["diameter_layout"] = "outside"
        self.assertFalse(check([leader])[0])
        self.assertTrue(check([leader, *cross])[0])

    def test_no_clear_candidate_does_not_force_move(self):
        calls = [("draw_circle", dict(center=[0, 0], radius=r)) for r in range(1, 60)]
        calls.append(("dimension_create", dict(kind="diametric", points=[[10, 0], [-10, 0]],
                                                text_position=[20, 0])))
        original = deepcopy(calls)
        _spread_diameters(dict(leader_outputs=["d"], calls=calls, call_views=["front"]*len(calls),
                               call_outputs=[str(i) for i in range(59)]+["d"]), 2)
        self.assertEqual(original, calls)

    def test_clearance_uses_circumference_not_disk(self):
        circle = dict(center=[-5, -2], radius=10)
        self.assertFalse(_near_circle([-6, -3, -4, -1], circle, 1))
        self.assertFalse(_near_circle([6, -2, 7, 0], circle, 0.5))
        self.assertTrue(_near_circle([5.25, -2, 7, 0], circle, 0.5))
        self.assertTrue(_near_circle([-20, -20, 20, 20], circle, 0))

    def test_readback_uses_saved_boxes_and_witnesses_even_when_plan_looks_clear(self):
        ids = ["rim", "small", "large"]
        calls = [("draw_circle", dict(center=[0, 0], radius=100))]
        calls += [("dimension_create", dict(kind="diametric", annotation_scale=1, text_position=[100, 70]))]*2
        inspected = {key: dict(measurement=40, dimension_scale=1) for key in ids[1:]}
        geometry = {"rim": dict(center=[0, 0], radius=50),
                    "small": dict(witnesses=[[20, 0], [-20, 0]], label_boxes=[[49, 0, 51, 2]]),
                    "large": dict(witnesses=[[-30, 0], [30, 0]], label_boxes=[[-45, 0, -39, 2]])}
        passed, notes = check_saved_annotations(calls, ids, inspected, geometry)
        self.assertFalse(passed)
        self.assertEqual(len(notes), 2)
        self.assertIn("同心直径", notes[0])
        self.assertIn("圆周", notes[1])
        geometry["small"].update(witnesses=[[0, -20], [0, 20]], label_boxes=[[0, 35, 2, 40]])
        self.assertTrue(check_saved_annotations(calls, ids, inspected, geometry)[0])
