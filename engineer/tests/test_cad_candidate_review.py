from unittest import TestCase

import cad_equipment_concepts as equipment
from cad_candidate_review import review, search_swaps
from cad_request_contract import capture_request
from cad_request_semantics import bind_proposals
from run_cad_p63 import workshop, GOAL, CASES
from test_cad_request_dimensions import sample


def batch():
    site,options,pref = workshop()
    return equipment.compare(site,options,pref,request_turns=[GOAL])


class ReviewTests(TestCase):
    def test_swaps_keep_originals_and_check_real_routes(self):
        request = capture_request([CASES["C"]["prompt"]])
        initial = batch()
        searched = search_swaps(initial, request)
        result = review(searched, "equipmentComparison",request)
        self.assertEqual([r["token"] for r in initial["candidates"]],
                         [r["token"] for r in result["candidates"][:2]])
        self.assertEqual(result["recommended"],result["swapSearch"]["generated"])
        self.assertEqual([result["recommended"]],result["requestReview"]["eligible"])
        self.assertEqual((13500,3000),tuple(result["swapSearch"][k] for k in ("before","after")))

    def test_no_implicit_relocation(self):
        for prefix in ["", "自行设计。比较两种不同布置。","自行设计。保持设备位置。","自行设计。包装台固定。",
                       "若扩建，自行设计。","自行设计。若搬迁，"]:
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                search_swaps(batch(), capture_request([prefix+GOAL]))

    def test_conflicting_priorities_have_no_recommendation(self):
        request = capture_request(["包装台的检修距离越短越好。复核台的检修距离越短越好。"])
        result = review(batch(),"equipmentComparison",request)
        self.assertIsNone(result["recommended"])
        self.assertEqual([],result["requestReview"]["eligible"])

    def test_missing_or_wrong_candidate_cannot_suppress_conflict(self):
        for proposals in (None, [], [dict(subject="底板",clause="u1.0",attribute="width")]):
            with self.subTest(proposals=proposals), self.assertRaisesRegex(ValueError,"高度"):
                bind_proposals(sample("底板高度控制在20厘米整"), proposals, complete=True)

    def test_complete_requires_full_predicate(self):
        for text in ("底板高度控制在20厘米以内","若修改，底板高度控制在20厘米整",
                     "底板高度控制在20厘米整或减小","不得将底板高度控制在20厘米整"):
            plan = sample(text)
            bind_proposals(plan,[],complete=True)
            self.assertFalse(plan["requirements"])
        plan = sample("底板高度控制在18厘米整")
        bind_proposals(plan,[dict(subject="底板",clause="u1.0",attribute="width")],complete=True)
        self.assertEqual(["未采纳","已绑定"],[r["status"] for r in plan["semanticReview"]])
        self.assertEqual("原文独立识别",plan["semanticReview"][1]["origin"])
