from copy import deepcopy
from unittest import TestCase

from cad_clause_measurements import bind_measurements, measure_clauses
from cad_request_contract import capture_request, attach_contract
from cad_request_evidence import assess_request


class ClauseMeasurementTests(TestCase):
    def setUp(self):
        self.plan = {"planV2":{"unit":"cm","views":[{"id":"v","scale":2}],
            "features":[{"id":"w","kind":"wall","view":"v"},
                        {"id":"win","kind":"window_opening","view":"v","geometry":{"wall":"w"}}]}}
        self.raw = {k:{"start":[0,y], "end":[40,y]} for k,y in [
            ("w.start_cap",800), ("w.end_cap",0), ("win.start_jamb",620), ("win.end_jamb",260)]}

    def bind(self, text):
        return bind_measurements(self.plan, self.plan, capture_request([text]))

    def test_direction_units_and_scope(self):
        rules = self.bind("窗洞距墙起点 900 mm、距墙终点1.3米，禁止修改墙厚，保持墙长不变")
        self.assertEqual(len(rules),3)
        rows = measure_clauses(rules,self.raw,self.raw,"cm")
        self.assertEqual([d["after"][0] for row in rows for d in row["details"]],[90,130,20,400])
        self.assertTrue(all(d["passed"] for row in rows for d in row["details"]))
        self.assertFalse(measure_clauses(self.bind("距墙终点900mm"),self.raw,self.raw,"cm")[0]["details"][0]["passed"])

    def test_ambiguous_and_partial_cases(self):
        for text in ("距墙终点900", "墙长和材质保持不变", "其他保持不变", "禁止修改墙厚或颜色"):
            self.assertEqual([], self.bind(text))
        self.plan["planV2"]["features"].append({"id":"w2","kind":"wall","view":"v"})
        self.assertEqual([], self.bind("保持墙长"))
        self.assertEqual(1,len(self.bind("保持w.长度")))

    def test_balance_requires_equal_margins_in_new_version(self):
        plan = {"excelRevision":{"changes":[{}]}, "planV2":{"unit":"mm","views":[],
            "features":[{"id":"p","kind":"polyline"},{"id":"a","kind":"hole"},{"id":"b","kind":"hole"}],
            "hole_patterns":[{"outline":"p","holes":["a","b"]}]}}
        rules = bind_measurements(plan,plan,capture_request(["按新版 Excel 更新当前图纸，孔阵列居中"]))
        old = {"p":{"vertices":[[0,0],[100,0],[100,30],[0,30]]},"a":{"center":[10,5]},"b":{"center":[80,5]}}
        new = deepcopy(old)
        new["a"]["center"][0] = 20
        self.assertFalse(measure_clauses(rules,old,old,"mm")[0]["details"][0]["passed"])
        detail = measure_clauses(rules,old,new,"mm")[0]["details"][0]
        self.assertTrue(detail["passed"])
        self.assertEqual(detail["after"],[20,20])

    def test_keep_conflict_missing_and_previous_request(self):
        text = "墙长和墙厚保持不变"
        request = capture_request([text])
        bindings = self.bind(text)
        new = deepcopy(self.raw)
        new["w.end_cap"]["end"][0] += 1
        plan = self.plan
        attach_contract(plan, request)
        attach_contract(plan, request, dict(plan))
        plan["revisionCheck"] = dict(clauses=bindings, before=self.raw, after=self.raw, unit="cm")
        self.assertEqual(["无独立证据","待实测"], [r["status"] for r in assess_request(plan)["rows"]])
        result = {"verified":True,"revisionComparison":{}}
        self.assertEqual("缺实测证据",assess_request(plan,result)["rows"][-1]["status"])
        for old, status in [(self.raw, "冲突"), ({}, "缺实测证据")]:
            result["revisionComparison"]["clauseMeasurements"] = measure_clauses(bindings,old,new,"cm")
            self.assertEqual(status,assess_request(plan,result)["rows"][-1]["status"])
