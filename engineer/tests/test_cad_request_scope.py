from unittest import TestCase

from cad_request_decisions import bind_decisions
from cad_request_dimensions import bind_dimensions
from test_cad_request_decisions import workshop
from test_cad_request_dimensions import sample


class RequestScopeTests(TestCase):
    def test_local_condition_preserves_original_and_neighboring_requirements(self):
        text = "板宽320mm，假如更换材料，板厚20mm，孔阵列3列4排；板厚12mm。"
        plan = sample(text)
        self.assertEqual(["板宽320mm", "板厚12mm"], [r["source"] for r in bind_dimensions(plan)])
        self.assertEqual(5, len(plan["requestContract"]["requests"][0]["clauses"]))
        with self.assertRaisesRegex(ValueError, "板厚20mm"):
            bind_dimensions(sample("如果换材料，板厚12mm。板厚20mm"))

    def test_indefinite_quantity_is_not_a_condition(self):
        rule, = bind_dimensions(sample("需要若干开槽，板厚12mm"))
        self.assertEqual("板厚12mm", rule["source"])

    def test_conditional_defaults_and_expired_subjects(self):
        for text in ["板厚12。若采用公制，单位厘米", "安装板。厚30mm",
                     "请在说明中提及衬板，厚30mm", "安装孔，印刷内容，三列四排"]:
            with self.subTest(text=text):
                self.assertEqual([], bind_dimensions(sample(text)))

    def test_condition_cannot_prove_or_reject_a_choice(self):
        text = "一旦调整工序，优先缩短到检测台的距离。比较两种不同布置"
        for index in (0, 1):
            rule, = bind_decisions(workshop(text, index))
            self.assertEqual("比较两种不同布置", rule["source"])
