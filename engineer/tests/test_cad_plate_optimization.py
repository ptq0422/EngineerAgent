from copy import deepcopy
from unittest import TestCase

from cad_candidate_ranking import rank
from cad_geometry_checks import compiled_geometry
from cad_plan import normalize_plan
from cad_plate_concepts import compare, select, metrics_rule, verify_metrics
from test_cad_plate_concepts import proposals


LIGHT = dict(priorities=["volume", "windowPerimeter", "gap"], step_mm=5, steps=2)
SHORT = dict(LIGHT, priorities=["windowPerimeter", "volume", "gap"])


class PlateOptimizationTests(TestCase):
    def test_priority_changes_winner_and_keeps_passages(self):
        base, options = proposals()
        for policy, index, delta in [(LIGHT, 0, 10), (SHORT, 1, -5)]:
            report = compare(base, options, policy)
            row = report["candidates"][index]
            self.assertEqual(row["token"], report["recommended"])
            self.assertEqual(row["token"], compare(base, options[::-1], policy)["recommended"])
            self.assertEqual(row["before"]["windows"], options[index]["windows"])
            self.assertEqual([delta, delta], row["delta"])
            self.assertEqual(25, row["tried"])
            self.assertGreaterEqual(row["gap"], base["min_gap"])
            if index:
                self.assertEqual(base["passages"], row["windows"])
                self.assertEqual(520, row["windowPerimeter"])
            else:
                self.assertAlmostEqual(76.8, row["before"]["volume"] - row["volume"])

    def test_selection_bound_to_policy(self):
        with self.assertRaises(ValueError):
            compare(*proposals(), dict(LIGHT, priorities=["volume", "volume", "gap"]))
        report = compare(*proposals(), SHORT)
        with self.assertRaises(ValueError):
            select(report, dict(token=compare(*proposals(), LIGHT)["recommended"], reason="旧方案"))
        alternative = report["candidates"][0]["token"]
        _, chosen = select(report, dict(token=alternative, reason="保留单窗"))
        self.assertEqual(alternative, chosen["selected"])

    def test_frontier_excludes_invalid_and_dominated(self):
        rows = [dict(token=t, cost=c, space=s, errors=e)
                for t,c,s,e in [("a",1,2,[]),("b",2,4,[]),("c",2,2,[]),("d",0,5,["invalid"])]]
        self.assertEqual(("b", {"a","b"}), rank(rows, ["space","cost"], {"space":-1,"cost":1}))

    def test_dwg_measurements(self):
        report = compare(*proposals(), SHORT)
        draft, chosen = select(report, dict(token=report["recommended"], reason="缩短周长"))
        _, compiled = normalize_plan(None, draft, layout_annotations=True)
        expected = metrics_rule(chosen, compiled["view_frames"])["expected"]
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertTrue(verify_metrics(expected, facts)[0])
        for key in ["mount_1", "window0", "edge.outline", "plate", "window1"]:
            changed = deepcopy(facts)
            if key == "mount_1":
                changed[key]["center"][0] += 1
            elif key == "plate":
                pts = changed[key]["vertices"]
                pts[1], pts[2] = pts[2], pts[1]
            elif key == "window1":
                del changed[key]
            else:
                pts = changed[key]["vertices"]
                top = max(y for x,y in pts)
                for pt in pts:
                    if pt[1] == top:
                        pt[1] += 1
            passed, detail = verify_metrics(expected, changed)
            self.assertFalse(passed)
            self.assertIn(key, detail)
