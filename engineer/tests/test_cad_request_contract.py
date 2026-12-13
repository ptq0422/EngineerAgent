from unittest import TestCase

from cad_coverage import drawing_criteria
from cad_request_contract import attach_contract, capture_request, planning_brief
from cad_request_trace import attach_trace
from cad_trace_report import task_section


class RequestContractTests(TestCase):
    def test_preplan_sources_and_literal_offsets(self):
        text = "绘制构件，起点 (100,200)，终点 [300, 400]。禁止打孔；保持厚度。颜色自行决定，长度由条件推算。"
        docs = [{"cell": "G2", "expected": {"value": 12}}]
        contract = capture_request([text], docs)
        docs[0]["expected"]["value"] = 30
        self.assertEqual(12, contract["documents"][0]["expected"]["value"])
        self.assertEqual(["明确要求", "给定数值", "给定数值", "禁止", "保持", "自主决定", "可推导"],
                         [row["kind"] for row in contract["clauses"]])
        for row in contract["clauses"]:
            self.assertTrue(text.startswith(row["text"], row["offset"]))

    def test_withdrawal_keeps_distinct_subjects(self):
        request = capture_request(["同时要求洞宽 2000 mm，墙高 2000 mm。", "撤销 2000 mm 的洞宽要求，保持墙高。"])
        rows = request["clauses"]
        self.assertEqual(rows[2]["id"], rows[0]["withdrawnBy"])
        self.assertEqual([rows[1]["text"], rows[3]["text"]], [x[2] for x in planning_brief(request)["条目"]])

    def test_ambiguous_or_unmatched_withdrawal_does_not_delete(self):
        for text in ("孔径 10 mm，孔径 10 mm", "孔径 10 mm，另一组孔径 10 mm", "孔径 110 mm", "孔径 10 cm"):
            rows = capture_request([text, "取消 10 mm 的孔径要求"])["clauses"]
            self.assertTrue(rows[-1]["needsReview"])
            self.assertFalse(any("withdrawnBy" in row for row in rows))
        rows = capture_request(["不要保留圆角，禁止自行决定板厚，取消倒角"])["clauses"]
        self.assertEqual(["待核对", "禁止", "撤销"], [r["kind"] for r in rows])

    def test_history_and_unverified_text_are_independent(self):
        text = "验收：1 个圆"
        original = {}
        attach_contract(original, capture_request([text], criteria=drawing_criteria(text)))
        self.assertEqual(1, len(original["requestContract"]["requests"][0]["criteria"]))
        plan = {"outputTitle": "test"}
        message = "请保留 <script> 自由文字"
        attach_contract(plan, capture_request([message]), original)
        attach_trace(plan, message)
        self.assertEqual(2, len(plan["requestContract"]["requests"]))
        self.assertEqual(1, len(original["requestContract"]["requests"]))
        self.assertEqual(message, plan["requestTrace"]["review"][0]["text"])
        self.assertNotIn("<script>", task_section({"plan": plan}, None))
        attach_contract(plan, capture_request([message]), {})
        self.assertTrue(plan["requestContract"]["inheritedMissing"])
