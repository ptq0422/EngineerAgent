from unittest import TestCase

from cad_coverage import DrawingCriterion
from cad_request_contract import capture_request, attach_contract
from cad_request_evidence import assess_request
from cad_request_trace import attach_trace
from cad_trace_report import task_section


def example(text, source="1 个圆"):
    rule = dict(id="r", kind="request_coverage", source=source, expected={"groups": [[{"output": "rim"}]]})
    plan = dict(requirements=[rule])
    attach_contract(plan, capture_request([text], criteria=[DrawingCriterion(source, "circle")]))
    attach_trace(plan, text)
    return plan, dict(verified=True, requirements=[dict(kind="request_coverage", id="r", passed=True)])


class EvidenceTests(TestCase):
    def test_short_request_does_not_turn_assumptions_into_user_intent(self):
        plan, result = example("画一辆汽车")
        plan["geometry"] = {"assumptions": ["四门轿车", "车长 4800 mm"]}
        evidence = assess_request(plan, result)
        self.assertEqual("一辆汽车", evidence["rows"][0]["subject"])
        self.assertEqual({"无独立证据": 1}, evidence["counts"])
        self.assertEqual(2, len(evidence["assumptions"]))

    def test_partial_negative_and_repeated_phrases(self):
        for text, expected in [("验收：1 个圆", "已核实"), ("画1 个圆并倒角", "部分关联"),
                               ("不要画1 个圆", "部分关联"), ("保持1 个圆", "部分关联"),
                               ("画1 个圆，另画1 个圆", "无独立证据")]:
            plan, result = example(text)
            self.assertEqual(expected, assess_request(plan, result)["rows"][0]["status"])

    def test_planned_missing_failed_and_ambiguous(self):
        plan, result = example("绘制1 个圆")
        self.assertEqual({"待实测": 1}, assess_request(plan)["counts"])
        result["requirements"][0]["passed"] = False
        self.assertEqual({"冲突": 1}, assess_request(plan, result)["counts"])
        result["requirements"] *= 2
        self.assertEqual({"缺实测证据": 1}, assess_request(plan, result)["counts"])

    def test_missing_compiled_requirement_is_not_just_uncertain_language(self):
        plan, result = example("验收：1 个圆")
        plan["requirements"] = []
        attach_trace(plan, "验收：1 个圆")
        self.assertEqual({"缺少验收规则": 1}, assess_request(plan, result)["counts"])

    def test_model_quote_never_proves_a_clause(self):
        plan = dict(requirements=[dict(kind="feature_diameter", id="a", target="rim", expected={"value":10}, request_quote="孔径10")])
        attach_contract(plan, capture_request(["孔径10"]))
        attach_trace(plan, "孔径10")
        saved = dict(verified=True, requirements=[dict(kind="feature_diameter", id="a", passed=True)])
        self.assertEqual({"无独立证据": 1}, assess_request(plan, saved)["counts"])

    def test_version_identity_and_wrong_source_value(self):
        doc = dict(source="表 · G2", cell="G2", kind="feature_diameter", target="rim", view="front",
                   source_sha256="old", expected={"value":10,"unit":"mm"})
        plan = dict(requirements=[dict(doc, id="a", source_expected=doc["expected"])])
        attach_contract(plan, capture_request(["原稿"], [doc]))
        attach_trace(plan, "原稿")
        revised = {**plan}
        attach_contract(revised, capture_request(["修订"], [{**doc,"source_sha256":"new"}]), plan)
        attach_trace(revised, "修订", plan)
        rows = assess_request(revised)["rows"]
        self.assertEqual(["历史版本","缺少验收规则"], [r["status"] for r in rows if r["category"]=="资料"])
        revised["requirements"][0].update(source_sha256="new",source_expected={"value":11,"unit":"mm"})
        self.assertIn("冲突", assess_request(revised)["counts"])
        self.assertIn("逐条需求核对", task_section({"plan":revised,"id":"test"}, None))
