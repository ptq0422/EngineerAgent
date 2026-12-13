from copy import deepcopy
from itertools import combinations
from unittest import TestCase

from cad_excel_revision import excel_revision_mode, plan_excel_revision
from cad_geometry_checks import compiled_geometry
from cad_interval import Interval, IntervalConflict, PositionQuestion, solve_interval
from cad_plan import normalize_plan
from cad_plan_revision import plan_opening_revision
from test_cad_excel_revision import attachment, fixture


class IntervalTests(TestCase):
    def test_every_independent_pair_and_redundant_inputs(self):
        values = dict(start=-3, end=9, center=3, length=12)
        for n in (2,3,4):
            for names in combinations(values,n):
                with self.subTest(names=names):
                    self.assertEqual(Interval(-3,9),solve_interval(**{k:values[k] for k in names}))
        for args in [dict(start=4), dict(start=2,end=1), dict(start=1,center=5,end=10),
                     dict(start=1,end=10,length=8), dict(start=0,length=float("inf"))]:
            with self.assertRaises(ValueError):
                solve_interval(**args)

    def test_conflict_basis(self):
        with self.assertRaises(IntervalConflict) as caught:
            solve_interval(start=-3, end=9, length=10)
        self.assertEqual({"起点": -3, "终点": 9}, caught.exception.basis)
        self.assertEqual((10, 12), (caught.exception.requested, caught.exception.derived))

    def test_window_margins_along_reversed_wall(self):
        raw = {"unit":"cm", "views":[{"id":"v","kind":"top"}], "features":[
            {"id":"wall","kind":"wall","view":"v","geometry":{"points":[[10,420],[10,20]],"thickness":20}},
            {"id":"win","kind":"window_opening","view":"v","geometry":{"wall":"wall","offset":50,"width":100,"dimension":True}}]}
        base = {"plan":{"planV2":normalize_plan(None,raw)[0].model_dump(mode="json"),"geometry":{}}}
        def change(width=None, preserve="default", start=None, end=None):
            return plan_opening_revision(base, {}, "win", width, preserve, start, end)
        result = change(start=900,end=1300)
        self.assertEqual([90,130],result["openingChanges"][0]["marginsAfter"])
        facts = compiled_geometry(result["calls"],result["callOutputs"])
        self.assertEqual(180, facts["win.width"]["measurement"])
        self.assertEqual(330, facts["win.glazing_a"]["start"][1])
        self.assertEqual(150, facts["win.glazing_a"]["end"][1])
        self.assertEqual([90,210],change(start=900)["openingChanges"][0]["marginsAfter"])
        self.assertEqual([150,150],change(preserve="wall_center")["openingChanges"][0]["marginsAfter"])
        with self.assertRaisesRegex(PositionQuestion, "指定新洞宽"):
            change()
        with self.assertRaisesRegex(PositionQuestion, "500 mm"):
            change(preserve="start", start=900)
        with self.assertRaisesRegex(PositionQuestion, "冲突.*1800 mm.*2000 mm"):
            change(2000,start=900,end=1300)
        with self.assertRaises(ValueError):
            change(start=3600)

    def test_extend_updates_dependencies_and_preserves_source(self):
        base = fixture()
        plan = base["plan"]
        plan.pop("drawingCriteria")
        plan.pop("coverage")
        plan["outputTitle"] = "六孔安装板"
        original = deepcopy(plan)
        mode = excel_revision_mode("按新版 Excel 更新当前图纸，增加一列，保持左右孔心边距")
        result = plan_excel_revision(base, {}, attachment("next",G4=330),mode)
        self.assertIn("八孔", result["outputTitle"])
        change = result["excelRevision"]["changes"][-1]
        self.assertEqual([30,120,210,300],change["columnsAfter"])
        self.assertEqual([30,30],change["marginsAfter"])
        self.assertEqual(8,len(result["parameterTargets"]["features.holes.geometry.diameter"]))
        self.assertEqual(8,result["planV2"]["hole_patterns"][0]["count"])
        self.assertEqual(original,plan)
        next_version = plan_excel_revision({"plan":result}, {}, attachment("later",G4=330,G3=1.6))
        self.assertEqual(8,len(next_version["excelRevision"]["changes"][0]["members"]))
        with self.assertRaisesRegex(ValueError,"需要孔距"):
            plan_excel_revision(base,{},attachment("wrong",G4=320),mode)

    def test_explicit_old_count_stays_locked(self):
        with self.assertRaisesRegex(ValueError,"原始验收"):
            plan_excel_revision(fixture(),{},attachment("next",G4=330),"extend")
