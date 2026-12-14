from copy import deepcopy
from unittest import TestCase

import cad_equipment_concepts as equipment
import cad_layout_concepts as layouts
import cad_layout_refinement as rooms
from cad_geometry_checks import compiled_geometry
from cad_plan import normalize_plan
from cad_request_contract import attach_contract, capture_request
from cad_request_decisions import bind_decisions, room_check
from cad_request_evidence import assess_request
from cad_request_trace import attach_trace
from cad_relations import evaluate_relation
from test_cad_equipment_concepts import proposals
from test_cad_refinement import layouts as partitions, settings, REQUEST


def workshop(text, index=1):
    batch = equipment.compare(*proposals())
    choice = dict(token=batch["candidates"][index]["token"],reason="测试")
    draft,selected = equipment.select(batch,choice)
    _,compiled = normalize_plan(None,draft)
    base = equipment.access_rule(selected,draft,compiled["view_frames"]["site"])
    plan = dict(equipmentComparison=selected,requirements=[base],calls=compiled["calls"],
                callOutputs=compiled["call_outputs"])
    attach_contract(plan,capture_request([text]))
    return plan


class DecisionTests(TestCase):
    def test_replay_ignores_scores_and_recommendation(self):
        message = "比较两种不同布置，优先缩短入口到检测台检修区中心的路线。"
        plan = workshop(message)
        batch = plan["equipmentComparison"]
        batch["recommended"] = batch["candidates"][0]["token"]
        batch["candidates"][0]["devices"][1]["distance"] = 1
        rules = bind_decisions(plan)
        self.assertEqual(2,len(rules))
        facts = compiled_geometry(plan["calls"],plan["callOutputs"])
        passed,detail = evaluate_relation(rules[1],facts)
        self.assertTrue(passed)
        self.assertIn("10.5 m",detail)
        self.assertIn("6.6 m",detail)
        del facts["path0"]
        self.assertFalse(evaluate_relation(rules[1],facts)[0])
        with self.assertRaisesRegex(ValueError,"选案不满足"):
            bind_decisions(workshop(message,0))

    def test_ambiguous_or_duplicate_does_not_prove_comparison(self):
        for text in ["自行设计", "不要优先缩短到检测台的距离", "优先缩短到未知设备的距离"]:
            self.assertEqual([],bind_decisions(workshop(text)))
        plan = workshop("比较两种不同布置")
        rows = plan["equipmentComparison"]["candidates"]
        rows[0]["devices"] = deepcopy(rows[1]["devices"])
        self.assertEqual([],bind_decisions(plan))
        plan = workshop("比较两种不同布置")
        plan["revisionBase"] = {"id":"previous"}
        self.assertEqual([],bind_decisions(plan))

    def test_private_room_as_only_route(self):
        detail = dict(walls=[dict(rooms=names) for names in
                      [["玄关"],["玄关","主卧"],["主卧","书房"]]],
                      openings=[dict(kind="door",wall=i) for i in range(3)])
        row = dict(detail=detail)
        self.assertFalse(room_check("卧室不能作为其他房间的必经通道",[row],row)[0])
        detail["walls"][2]["rooms"] = ["玄关","书房"]
        self.assertTrue(room_check("卧室不能作为其他房间的必经通道",[row],row)[0])

    def test_room_proof_requires_actual_jambs(self):
        text = REQUEST+"。入户先到玄关，卧室不得作为必经通道，两个卧室和书房都要有外窗。"
        contract = capture_request([text])
        batch = layouts.compare(partitions(),contract,settings())
        layout,selected = layouts.select(batch,dict(token=batch["recommended"],reason="测试"))
        _,c = normalize_plan(None,rooms.drawing(layout,selected))
        base = rooms.rule(selected,c["view_frames"]["layout"])
        plan = dict(layoutComparison=selected,requirements=[base],calls=c["calls"],callOutputs=c["call_outputs"])
        attach_contract(plan,contract)
        rules = bind_decisions(plan)
        self.assertEqual(3,len(rules))
        plan["requirements"].extend(rules)
        attach_trace(plan,text)
        self.assertEqual(3,assess_request(plan)["counts"]["待实测"])
        facts = compiled_geometry(plan["calls"],plan["callOutputs"])
        del facts["opening0.start_jamb"]
        self.assertFalse(evaluate_relation(rules[0],facts)[0])
