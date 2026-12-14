from unittest import TestCase

from cad_geometry_checks import compiled_geometry
from cad_relations import evaluate_relation
from cad_request_dimensions import bind_dimensions
from cad_request_evidence import assess_request
from cad_request_semantics import Proposal, bind_proposals, ground
from cad_request_trace import attach_trace
from test_cad_request_dimensions import sample
from test_cad_request_decisions import workshop


def proposal(subject="底板", attribute="height", clause="u1.0"):
    return dict(clause=clause, subject=subject, attribute=attribute)


class SemanticTests(TestCase):
    def test_original_values_and_evidence(self):
        text = "底板高度取18厘米"
        plan = sample(text)
        bind_proposals(plan, [proposal()])
        rule, = plan["requirements"]
        self.assertEqual(180, rule["expected"]["items"][0]["target"])
        self.assertEqual(text, rule["source"])
        attach_trace(plan, text)
        self.assertEqual("待实测", assess_request(plan)["rows"][0]["status"])
        facts = compiled_geometry(plan["calls"],plan["callOutputs"])
        self.assertTrue(evaluate_relation(rule, facts)[0])
        del facts["plate"]
        self.assertFalse(evaluate_relation(rule, facts)[0])
        with self.assertRaisesRegex(ValueError,"底板高度取19厘米"):
            bind_proposals(sample("底板高度取19厘米"), [proposal()])

    def test_bad_candidates_cannot_force_a_rule(self):
        for proposals in [[proposal(attribute="width")], [proposal(subject="板")],
                          [proposal(clause="u1.9")], [proposal(),proposal()],
                          [dict(proposal(),value=180)], [None], [{}], "bad"]:
            with self.subTest(proposals=proposals):
                plan = sample("底板高度取19厘米")
                bind_proposals(plan, proposals)
                self.assertFalse(plan["requirements"])
        plan = sample("底板高度取19厘米")
        plan["revisionBase"] = {"id":"prior"}
        bind_proposals(plan, [proposal()])
        self.assertFalse(plan["requirements"])

    def test_native_evidence_cannot_be_removed_or_duplicated(self):
        plan = sample("板高180mm")
        plan["requirements"] = bind_dimensions(plan)
        bind_proposals(plan,[proposal("板")])
        self.assertEqual(1,len(plan["requirements"]))
        with self.assertRaisesRegex(ValueError, "板高181mm"):
            bind_dimensions(sample("板高181mm"))

    def test_axes_and_context(self):
        p = Proposal(**proposal("孔位","grid"))
        for text in ("孔位排列为5列3排","孔位按3行5列布置"):
            self.assertEqual(("grid",[5,3]),ground(p,text))
        self.assertIsNone(ground(p,"孔位按3行5排"))
        for text in ["如有余量，底板高度取19厘米", "若改变方向，底板高度取19厘米",
                     "底板高度取19厘米或20厘米", "底板高度取19", "底板高度取19厘米？"]:
            with self.subTest(text=text):
                plan = sample(text)
                last = plan["requestContract"]["requests"][0]["clauses"][-1]
                bind_proposals(plan, [proposal(clause=last["id"])])
                self.assertFalse(plan["requirements"])

    def test_unproven_candidate_is_explained_without_granting_credit(self):
        text = "底板高度取18厘米"
        for candidate, reason in [(proposal("牵引板"), "未逐字"), (proposal(attribute="width"), "原文无法")]:
            plan = sample(text)
            bind_proposals(plan,[candidate])
            attach_trace(plan,text)
            row, = assess_request(plan)["rows"]
            self.assertIn(reason, row["proposalNotes"][0])
            self.assertEqual("无独立证据", row["status"])
            plan["revisionBase"] = {"id": "previous"}
            self.assertNotIn("proposalNotes", assess_request(plan)["rows"][0])

    def test_replay_not_model_vote(self):
        message = "让检测台的检修路线尽量短"
        p = proposal("检测台","route")
        plan = workshop(message, 0)
        plan["planV2"] = {"unit":"mm"}
        with self.assertRaisesRegex(ValueError,"选案不满足"):
            bind_proposals(plan,[p])
        bind_proposals(plan,[proposal("装配台","route")])
        self.assertEqual("未采纳",plan["semanticReview"][0]["status"])
