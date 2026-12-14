from copy import deepcopy
from unittest import TestCase

from cad_geometry_checks import compiled_geometry
from cad_plate_concepts import compare, select
from cad_plate_measurements import clearances
from cad_plan import normalize_plan
from cad_relations import evaluate_relation, relation_outputs
from cad_request_contract import attach_contract, capture_request
from cad_request_dimensions import bind_dimensions
from test_cad_plate_concepts import proposals


def plate(text):
    report = compare(*proposals())
    draft, _ = select(report, dict(token=report["candidates"][1]["token"], reason="双窗"))
    model, c = normalize_plan(None, draft, layout_annotations=True)
    plan = dict(planV2=model.model_dump(), calls=c["calls"], callOutputs=c["call_outputs"],
                viewFrames=c["view_frames"], requirements=c["requirements"])
    attach_contract(plan, capture_request([text]))
    return plan, compiled_geometry(plan["calls"],plan["callOutputs"])


class PatternTests(TestCase):
    def test_one_hole_off_grid_or_missing(self):
        plan, facts = plate("孔阵列2列两排，孔心距上下边各2.5厘米")
        rules = bind_dimensions(plan)
        self.assertEqual(2,len(rules))
        for rule in rules:
            self.assertTrue(evaluate_relation(rule,facts)[0])
            self.assertNotIn("bore",relation_outputs(rule))
            for dx in (1, -1):
                changed = deepcopy(facts)
                changed["mount_4"]["center"][0] += dx
                ok, reason = evaluate_relation(rule,changed)
                self.assertFalse(ok)
                self.assertIn("mount_4",reason)
            changed = deepcopy(facts)
            del changed["mount_2"]
            self.assertFalse(evaluate_relation(rule,changed)[0])
            changed["mount_2"] = facts["mount_1"]
            self.assertFalse(evaluate_relation(rule,changed)[0])

    def test_center_distance_and_edge_clearance_differ(self):
        plan, facts = plate("孔心到相邻两边均为25 mm，孔壁与板边净距至少18 mm")
        margin,gap = bind_dimensions(plan)
        facts["mount_3"]["radius"] += .5
        self.assertTrue(evaluate_relation(margin,facts)[0])
        ok, reason = evaluate_relation(gap,facts)
        self.assertFalse(ok)
        self.assertIn("17.5", reason)
        self.assertIn("mount_3",reason)

    def test_every_window_and_view_scale(self):
        plan,facts = plate("孔、窗、板边间净距至少 18，单位毫米")
        rule, = bind_dimensions(plan)
        self.assertTrue(evaluate_relation(rule,facts)[0])
        self.assertEqual(7,len(relation_outputs(rule)))
        rule["expected"]["scale"] = 2
        for key in relation_outputs(rule):
            e = facts[key]
            if "center" in e:
                e["center"] = [2*x+17 for x in e["center"]]
                e["radius"] *= 2
            else:
                e["vertices"] = [[2*x+17 for x in p] for p in e["vertices"]]
        self.assertTrue(evaluate_relation(rule,facts)[0])
        for p in facts["window1"]["vertices"]:
            p[0] -= 120
        ok, reason = evaluate_relation(rule,facts)
        self.assertFalse(ok)
        self.assertIn("window0 ↔ window1", reason)

    def test_actual_minimum_and_ambiguous_inputs(self):
        outline = (0,0,100,100)
        holes = {"h":(20,20,5),"k":(31,20,5)}
        self.assertEqual((1,"h","k"),min(clearances(outline,holes,{})))
        self.assertEqual((3,"w","h"),min(clearances(outline,{"h":(20,20,2)},{"w":(23,24,50,50)})))
        for text in ["孔壁与板边净距至少19mm","孔阵列4列2排","孔心距上下边各20mm"]:
            with self.assertRaisesRegex(ValueError,"编译图形不一致"):
                bind_dimensions(plate(text)[0])
        for text in ["孔心距上下边各25", "若孔心距上下边各25mm", "设备布置，两列两排"]:
            self.assertEqual([],bind_dimensions(plate(text)[0]))
        self.assertEqual(2, len(bind_dimensions(plate("两列两排，左右居中，孔心距上下边各25mm")[0])))
        self.assertEqual(1, len(bind_dimensions(plate("设备，两列两排。孔心距上下边各25mm")[0])))
        plan,_ = plate("孔阵列2列2排")
        plan["requirements"] *= 2
        self.assertEqual([],bind_dimensions(plan))
