from copy import deepcopy
from unittest import TestCase

from cad_axis_layout import AxisLayout, solve_axis
from cad_geometry_checks import compiled_geometry
from cad_interval import PositionQuestion
from cad_plan import normalize_plan
from cad_relations import evaluate_relation, relation_outputs
from test_cad_complex_plate import plate


def grid():
    draft = plate()
    holes = draft["features"][1]["geometry"]
    del holes["grid"]["x"]
    holes["axis_layout"] = dict(columns=3, centered=True)
    return draft


def wall():
    return dict(unit="cm", views=[dict(id="v",kind="top",coordinate_space="view",scale=2)],
                features=[dict(id="w",kind="wall",view="v",
                               geometry=dict(points=[[10,420],[10,20]],thickness=20)),
                          dict(id="win",kind="window_opening",view="v",
                               geometry=dict(wall="w",axis_layout=dict(start_margin=90,end_margin=130)))])


class AxisTests(TestCase):
    def check(self, draft):
        before = deepcopy(draft)
        plan, compiled = normalize_plan(None,draft)
        self.assertEqual(before,draft)
        rule, = [r for r in compiled["requirements"] if r["kind"]=="axis_layout_relation"]
        facts = compiled_geometry(compiled["calls"],compiled["call_outputs"])
        self.assertTrue(evaluate_relation(rule,facts)[0])
        return plan, rule, facts

    def test_centering_only_when_requested(self):
        draft = grid()
        _, rule, facts = self.check(draft)
        self.assertEqual(7,len(relation_outputs(rule)))
        self.assertEqual(30,rule["expected"]["first"])
        facts["holes_5"]["center"][0] += 1
        self.assertFalse(evaluate_relation(rule,facts)[0])
        draft["features"][1]["geometry"]["axis_layout"].pop("centered")
        with self.assertRaisesRegex(PositionQuestion,"6 至 54"):
            normalize_plan(None,draft)

    def test_reversed_wall_scaled_and_tampered(self):
        plan, rule, facts = self.check(wall())
        self.assertEqual(2,rule["expected"]["scale"])
        self.assertEqual(180,plan.features[1].geometry["width"])
        for end in ("start","end"):
            facts["win.start_jamb"][end][0] += 0.2
        self.assertFalse(evaluate_relation(rule,facts)[0])
        del facts["win.start_jamb"]
        self.assertFalse(evaluate_relation(rule,facts)[0])

    def test_no_overwrite_or_ambiguous_host(self):
        for extra in (dict(offset=90),dict(width=200),dict(axis_layout={"centered":True})):
            draft = wall()
            draft["features"][1]["geometry"].update(extra)
            with self.assertRaises(ValueError):
                normalize_plan(None,draft)
        for change in ("duplicate","explicit","wrong_view"):
            draft = grid()
            if change=="duplicate":
                draft["hole_patterns"] *= 2
            elif change=="explicit":
                draft["features"][1]["geometry"]["grid"]["x"] = [30,120,210]
            else:
                draft["features"][0]["view"] = "top"
            with self.assertRaises(ValueError):
                normalize_plan(None,draft)

    def test_round_trip_repeating_pitch(self):
        layout = AxisLayout(columns=4,start_margin=10,end_margin=10)
        self.assertEqual(100/3,solve_axis(120,3,100/3,layout,5)["step"])
        with self.assertRaises(ValueError):
            solve_axis(120,3,33.33,layout,5)

    def test_interval_feasibility(self):
        for n in range(1,16):
            result = solve_axis(40+n*12,n,None,AxisLayout(start_margin=12,end_margin=28),2)
            self.assertEqual(dict(first=12,step=12,last=28),result)
        with self.assertRaisesRegex(ValueError, "相切"):
            solve_axis(100,3,10,AxisLayout(),5)
        with self.assertRaises(ValueError):
            solve_axis(100,3,30,AxisLayout(centered=True),5)
        with self.assertRaises(ValueError):
            solve_axis(100,3,10,AxisLayout(centered=True),5)
        with self.assertRaises(ValueError):
            solve_axis(100,3,20,AxisLayout(start_margin=15,centered=True))
