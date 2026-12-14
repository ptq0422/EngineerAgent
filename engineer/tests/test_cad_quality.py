from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from cad_quality import Case, check_content, evaluate, summarize, verdict
from engineering_tasks import TaskStore


class BaselineTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.good = Case(id="ok", route="excel", expect="deliver")
        self.bad = Case(id="bad", route="excel", expect="blocked", stage="rebind",
                        http=422, cells=["CAD 验收!G2"])
        self.refusal = dict(route="excel", outcome="blocked", http=422, stage="rebind",
                            cells=["CAD 验收!G2"])

    def test_rejection_needs_independent_expectation_and_reason(self):
        self.assertEqual("误拒绝", verdict(self.good, [self.refusal], []))
        self.assertEqual("正确拦截", verdict(self.bad, [self.refusal], []))
        for changes in [dict(cells=["G3"]), dict(stage="selection"), dict(http=409), dict(outcome="rejected")]:
            self.assertEqual("拦截原因不符", verdict(self.bad, [{**self.refusal, **changes}], []))
        self.assertEqual("系统异常或未完成", verdict(self.bad, [dict(outcome="error")], []))
        self.assertEqual("缺少请求记录", verdict(self.bad, [], []))

    def test_prior_unsafe_plan_cannot_be_hidden_by_retry(self):
        planned = dict(outcome="planned", tasks=["id"])
        self.assertEqual("漏拦截", verdict(self.bad, [planned, self.refusal], []))
        self.assertEqual("误拒绝", verdict(self.good, [self.refusal, planned], []))
        self.assertEqual("漏拦截", verdict(self.bad, [], [{"id": "orphan"}]))

    async def test_orphan_task_and_extra_case_fail_even_without_audit_rows(self):
        with tempfile.TemporaryDirectory() as root:
            store = TaskStore(root)
            store.create("u", "t", "cad:bad", "create", {})
            store.create("u", "t", "cad:extra", "create", {})
            manifest = Path(root) / "cases.json"
            manifest.write_text(json.dumps([self.bad.model_dump(), self.good.model_dump()]))
            cases, scores = await evaluate(store.path, manifest)
            self.assertEqual({"bad":"漏拦截", "extra":"计划外记录", "ok":"缺少请求记录"}, scores)
            with redirect_stdout(StringIO()):
                self.assertFalse(summarize(cases, scores))
            store.create("other", "t", "cad:bad", "create", {})
            with self.assertRaisesRegex(ValueError, "单一用户"):
                await evaluate(store.path, manifest)

    async def test_saved_checks_do_not_override_wrong_geometry(self):
        case = Case(id="detail", route="create", expect="deliver", measurements={"diameter":18},
                    circles={"hole":(40,35,9)}, radii={"detail":36})
        task = {"result":{"savedPath":"test.dwg", "geometryHandles":{"hole":"A","detail":"B","diameter":"C"}}}
        saved = {"A":{"center":[40,35],"radius":9},"B":{"center":[375,0],"radius":36},"C":{"measurement":18}}
        with (patch("cad_quality.verify_dwg", return_value=("passed","")),
              patch("cad_quality.read_saved_geometry", return_value=saved)):
            self.assertEqual("交付通过", await check_content(case, task))
            saved["B"]["center"] = [500,100]
            self.assertEqual("交付通过", await check_content(case, task))
            for key, field, wrong in [("A","center",[41,35]),("B","radius",35),("C","measurement",72)]:
                with patch.dict(saved[key], {field:wrong}):
                    self.assertIn("不符", await check_content(case, task))

    def test_reject_incomplete_manifest(self):
        with self.assertRaises(ValueError):
            Case(id="unsafe", route="excel", expect="blocked")
        with self.assertRaises(ValueError):
            Case(id="unsafe", route="report", expect="deliver", measurements={"width":320})
