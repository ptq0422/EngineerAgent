from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cad_plan import normalize_plan
from cad_plan_audit import print_trace
from cad_request_trace import attach_trace, trace_rows


class TraceTests(unittest.TestCase):
    def test_report_preserves_history_and_escapes_untrusted_text(self):
        from cad_trace_report import task_section, write_report
        plan = {"outputTitle": "F <drawing>", "requirements": [{"kind": "request_coverage", "id": "one",
                "source": "1 个圆", "expected": {"groups": [[{"output": "rim"}]]}}]}
        task = {"plan": plan, "result": {"geometryHandles": [["rim", "F4"]],
                "requirements": [{"kind": "request_coverage", "id": "one", "passed": True, "actual": 1}]}}
        old = task_section(task, None)
        self.assertIn("历史版本缺少完整请求原文", old)
        self.assertIn("#F4", old)
        attach_trace(plan, "1 个圆。<script>unknown</script>")
        section = task_section(task, ("failed", "moved"))
        self.assertIn("当前 DWG · 未通过", section)
        self.assertNotIn("<script>", section)
        self.assertIn("&lt;script&gt;", section)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.html"
            write_report(path, [section])
            with self.assertRaises(FileExistsError):
                write_report(path, [old])
            self.assertIn(section, path.read_text(encoding="utf8"))


    def test_model_link_never_discharges_unparsed_text(self):
        _, plan = normalize_plan(None, {
            "features": [{"id": "bore", "kind": "circle", "geometry": {"center": [1, 2], "radius": 5}}],
            "requirements": [{"id": "dia", "kind": "feature_diameter", "target": "bore",
                              "request_quote": "孔径为 10", "expected": {"value": 10}},
                             {"id": "invented", "kind": "feature_diameter", "target": "bore",
                              "request_quote": "抛光", "expected": {"value": 10}}]})
        attach_trace(plan, "孔径为 10，孔边倒角。")
        trace = plan["requestTrace"]
        self.assertEqual(["孔径为 10，孔边倒角"], [row["text"] for row in trace["review"]])
        link, = trace["links"]
        self.assertEqual(("model", ["bore"]), (link["origin"], link["outputs"]))
        task = {"plan": plan, "result": {"verified": True, "requirements": []}}
        self.assertIsNone(next(trace_rows(task))["passed"])
        task["result"]["requirements"].append({"kind": "feature_diameter", "id": "dia", "passed": True})
        buf = StringIO()
        with redirect_stdout(buf):
            print_trace(task)
        self.assertIn("独立规则 0 项", buf.getvalue())
        self.assertIn("孔边倒角", buf.getvalue())
        self.assertIn("模型关联", buf.getvalue())

    def test_revision_rebinds_objects_and_keeps_changed_request_visible(self):
        def plan(key):
            return {"requirements": [{"kind": "request_coverage", "id": "one", "source": "2 个圆",
                     "expected": {"groups": [[{"output": key}], [{"output": "other"}]]}}]}
        original, revision = plan("before"), plan("after")
        attach_trace(original, "孔口去毛刺。\n验收要求：\n1. 2 个圆")
        attach_trace(revision, "2 个圆也要加中心线。", original)
        trace = revision["requestTrace"]
        self.assertEqual(["after", "other"], trace["links"][0]["outputs"])
        self.assertEqual(["孔口去毛刺", "2 个圆也要加中心线"], [row["text"] for row in trace["review"]])
        self.assertEqual(1, len(original["requestTrace"]["messages"]))
        attach_trace(revision, "换图名", {})
        self.assertTrue(revision["requestTrace"]["inheritedMissing"])

    def test_duplicate_evidence_and_deferred_rules_cannot_claim_success(self):
        link = {"kind": "request_coverage", "id": "count", "source": "1 个圆",
                "expected": {"groups": [[{"output": "ring"}]]}}
        plan = {"requirements": [link, link, {"kind": "deferred", "id": "finish"}]}
        attach_trace(plan, "验收：1 个圆")
        task = {"plan": plan, "result": {"verified": True, "requirements": [
            {"kind": r["kind"], "id": r["id"], "passed": True} for r in plan["requirements"]]}}
        self.assertEqual([None, None, None], [row["passed"] for row in trace_rows(task)])

    def test_document_evidence_handles_and_failed_result(self):
        plan = {"requirements": [{"kind": "feature_diameter", "id": "source_acceptance:1",
                "source_sha256": "hash", "source": "参数表 A4", "target": "holes",
                "expected": {"members": ["a", "b"]}}]}
        attach_trace(plan, "按参数表加工")
        result = {"geometryHandles": [["a", "12"], ["b", "1F"]],
                  "requirements": [{"id": "source_acceptance:1", "kind": "feature_diameter",
                                    "passed": False, "actual": "孔径偏差"}]}
        buf = StringIO()
        with redirect_stdout(buf):
            print_trace({"plan": plan, "result": result})
        for text in ("资料要求", "规则未通过", "孔径偏差", "b #1F"):
            self.assertIn(text, buf.getvalue())
