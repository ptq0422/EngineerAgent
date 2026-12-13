from copy import deepcopy
from unittest import TestCase

import cad_layout_concepts as concepts
import cad_layout_refinement as refinement
from cad_plan import normalize_plan
from cad_request_contract import capture_request
from cad_geometry_checks import compiled_geometry
from cad_relations import evaluate_relation, relation_outputs
from test_cad_layout_concepts import layouts, REQUEST


def settings():
    return dict(entry="玄关",transit=["走廊","客餐厅"],windows=["主卧","次卧","书房","客餐厅","厨房"],
                thickness=160,door_width=850,window_width=1500)


class RefinementTests(TestCase):
    def test_rank_and_readback(self):
        report = concepts.compare(layouts(),capture_request([REQUEST]),settings())
        self.assertTrue(report["ready"])
        self.assertEqual(report["recommended"],report["candidates"][1]["token"])
        for i,row in enumerate(report["candidates"]):
            detail = row["detail"]
            self.assertTrue(detail["before"]["through"])
            self.assertEqual([],detail["after"]["through"])
            self.assertEqual((12,11)[i],detail["after"]["total"])
            self.assertEqual(2,detail["after"]["worst"])
            self.assertEqual(8,len(detail["after"]["depth"]))
            layout,selection=concepts.select(report,dict(token=row["token"],reason="比较"))
            draft = refinement.drawing(layout,selection)
            _,c=normalize_plan(None,draft,layout_annotations=True)
            rule=refinement.rule(selection,c["view_frames"]["layout"])
            facts=compiled_geometry(c["calls"],c["call_outputs"])
            self.assertTrue(set(relation_outputs(rule))<=facts.keys())
            self.assertTrue(evaluate_relation(rule,facts)[0])
            for key in ("opening0.start_jamb","opening1.end_jamb","opening7.start_jamb"):
                altered=deepcopy(facts)
                altered[key]["start"][0]+=20
                self.assertFalse(evaluate_relation(rule,altered)[0])
            del facts["opening0.start_jamb"]
            self.assertFalse(evaluate_relation(rule,facts)[0])

    def test_no_private_shortcut_or_impossible_windows(self):
        for kwargs in [dict(transit=[]),dict(windows=["不存在"]),dict(window_width=15000),dict(door_width=3000)]:
            report=concepts.compare(layouts(),capture_request([REQUEST]),dict(settings(),**kwargs))
            self.assertFalse(report["ready"])
            self.assertTrue(all(c["errors"] for c in report["candidates"]))

    def test_order_and_scoped_choice(self):
        original=layouts()
        contract=capture_request([REQUEST])
        report=concepts.compare(original,contract,settings())
        reversed_report=concepts.compare(original[::-1],contract,settings())
        self.assertEqual(report["recommended"],reversed_report["recommended"])
        other=concepts.compare(original,contract,dict(settings(),thickness=150))
        with self.assertRaises(ValueError):
            concepts.select(other,dict(token=report["recommended"],reason="旧选择"))
        original[0]["zones"][0]["name"]="变更"
        with self.assertRaises(ValueError):
            concepts.compare(original,contract,settings())
