from copy import deepcopy
from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook

from cad_source_checks import read_sheet_rules, reconcile_sources, source_rules
from cad_request_trace import build_trace
from cad_relations import evaluate_relation
from cad_geometry_checks import compiled_geometry
from test_cad_complex_plate import prepare
from run_cad_joint_plan import workbook


class JointPlanTests(TestCase):
    def setUp(self):
        rows = read_sheet_rules(load_workbook(BytesIO(workbook())).active)
        self.rules, errors = source_rules({"test.xlsx": {"book": {"sha256": "hash", "drawing_acceptance": rows}}})
        self.assertFalse(errors)

    def test_named_values_keep_unit_provenance_and_actual_members(self):
        message = "板宽为24厘米，安装孔径 12 mm。横向孔距=9cm。外观需人工核对。"
        self.assertEqual([], reconcile_sources(message, self.rules, set()))
        payload = prepare(self.rules)
        links = build_trace(payload, [message])
        source = [link for link in links["links"] if link["origin"] == "document"]
        self.assertEqual(4, len(source))
        self.assertEqual(6, len(source[1]["outputs"]))
        self.assertIn("安装孔径 12 mm", source[1]["source"])
        self.assertEqual(["外观需人工核对"], [row["text"] for row in links["review"]])
        rule = next(r for r in payload["requirements"] if r["id"] == "source_acceptance:2")
        self.assertEqual("cm", rule["source_expected"]["unit"])
        self.assertEqual(12, rule["expected"]["value"])
        facts = compiled_geometry(payload["calls"], payload["callOutputs"])
        facts["holes_5"]["radius"] = 8
        self.assertFalse(evaluate_relation(rule, facts)[0])

    def test_unknown_qualifiers_and_ambiguous_names_are_manual(self):
        other = {**self.rules[0], "view": "other"}
        rules = [*self.rules, other]
        self.assertFalse(reconcile_sources("横向孔距 95 mm，板宽约 22 cm，安装孔径不大于10mm，板宽 250", rules, set()))
        self.assertFalse(any("matched_clauses" in row for row in rules))

    def test_conflicting_sources_and_wrong_diameter(self):
        other = deepcopy(self.rules[1])
        other["expected"]["value"] = 2
        with self.assertRaisesRegex(ValueError, "冲突"):
            reconcile_sources("", [*self.rules, other], set())
        with self.assertRaisesRegex(ValueError, "G3"):
            prepare([other])
