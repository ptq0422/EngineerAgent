import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_backend as app
from agent_backend import WorkflowBatchSubmission, WorkflowSubmission
from engineering_tasks import TaskStore, digest
from workflow_routing import WorkflowRouting


class WorkflowSubmissionTests(unittest.TestCase):
    def test_explicit_motion_skips_intent_model(self):
        from chat_workflows import _semantic_steps
        from types import SimpleNamespace
        origin = SimpleNamespace(content="帮我给该总装模型依据参数文档添加运动")
        source, steps = asyncio.run(_semantic_steps(app, None, origin, ["a.SLDASM"], [], None, None))
        self.assertIs(source, origin)
        self.assertEqual(["motion_selected"], [step.action for step in steps])


    def test_explicit_build_intent_accepts_original_request_and_selected_files(self):
        submission = WorkflowSubmission(
            action="solidworks_assembly",
            user_request="Assemble the already-created parts",
            selected_files=["base.sldprt", "bracket.sldprt"],
        )
        self.assertEqual("solidworks_assembly", submission.action)
        self.assertEqual("Assemble the already-created parts", submission.user_request)
        self.assertEqual(["base.sldprt", "bracket.sldprt"], submission.selected_files)

    def test_chat_and_read_only_actions_cannot_submit_a_build_workflow(self):
        for action in ("chat", "solidworks_batch_read", "workspace"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                WorkflowSubmission(action=action, user_request="Look up the model dimensions")

    def test_static_repair_is_unavailable_to_router_and_both_chat_tools(self):
        request = "请修复已有总装的干涉"
        step = {"action": "solidworks_repair", "request": request}
        for schema, data in (
            (WorkflowRouting, {"steps": [step]}),
            (WorkflowSubmission, {"user_request": request, "action": step["action"]}),
            (WorkflowBatchSubmission, {"user_request": request, "steps": [step]}),
        ):
            with self.subTest(schema=schema.__name__):
                with self.assertRaises(ValueError):
                    schema.model_validate(data)
                actions = json.dumps(schema.model_json_schema())
                self.assertNotIn("solidworks_repair", actions)
                self.assertIn("solidworks_edit", actions)

    def test_batch_checks_quotes_dependencies_and_actions(self):
        step = {"action": "cad_create", "request": "画图"}
        for steps in ([], [step, step], [dict(step, request="新建模型")], [dict(step, after=0)],
                      [dict(step, action="chat")], [step, dict(step, after=2)]):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                WorkflowBatchSubmission(user_request="画图", steps=steps)


class WorkflowPlanningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(app, "STORE", TaskStore(self.root)))
        self.enterContext(patch.object(app, "drawing_unit", AsyncMock(return_value=None)))
        self.enterContext(patch.object(app, "catalog_for", AsyncMock(return_value={})))
        self.enterContext(patch.object(app, "WPS_ROOT", self.root))
        self.enterContext(patch.object(app, "spawn"))

    def body(self, text):
        return app.ChatRequest(user_id=uuid4(), workspace_path=str(self.root), web_search=False,
                               messages=[{"role": "user", "content": text}])

    async def test_stale_repair_route_can_only_reach_edit_through_valid_submission(self):
        request = "继续修复静态总装的干涉，调整滑块位置"
        calls = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            calls.append((context.get("action", "router"), app.REQUEST_MODEL.get()))
            self.assertIn("solidworks_edit", instructions)
            self.assertNotIn("solidworks_repair", instructions)
            if "schema" in context:
                return json.dumps({"steps": [{"action": "solidworks_repair", "request": request}]})
            functions = {tool.name: tool for tool in tools}
            if context["action"] == "chat":
                result = await functions["submit_workflow"].invoke(
                    {"user_request": request, "action": "solidworks_edit"})
                self.assertEqual("accepted", result["status"])
                return "已提交"
            self.assertEqual(request, context["assigned_step"]["request"])
            self.assertNotIn("resume_solidworks_project", functions)
            self.assertIn("plan_solidworks_operations", functions)
            await functions["clarify_workflows"].invoke({"groups": [
                {"family": "solidworks", "questions": [{"label": "源总装", "prompt": "要修改哪份总装文件？"}]}
            ]})
            return "请指定源总装文件。"

        async def analyze(*args, **kwargs):
            calls.append(("analysis", app.REQUEST_MODEL.get()))
            return {"parameters": [], "conditions": []}

        body = self.body(request)
        body.model_profile, body.analysis_model = "main", "light"
        with (patch.object(app, "run_react", model), patch("chat_workflows.recovery_plan") as recovery,
              patch.object(app, "available_models", return_value=["main", "light"]),
              patch.object(app, "plan_solidworks_requirements", analyze)):
            result = await app.invoke_request(body, app.chat)
        self.assertEqual([("router", "light"), ("chat", "main"), ("analysis", "light"),
                          ("solidworks_edit", "main")], calls)
        self.assertIn("workflowClarification", result)
        self.assertNotIn("engineeringTasks", result)
        recovery.assert_not_called()

    async def test_explicit_resume_and_retest_use_original_project(self):
        project = {"plan": {"outputFolder": str(self.root)}}
        for action, request, mode in (("solidworks_resume", "按原规格续建中断工程", "resume"),
                                      ("solidworks_retest", "只复测静态总装", "inspect")):
            route = json.dumps({"steps": [{"action": action, "request": request}]})
            plan = {"outputTitle": request}
            with (self.subTest(action=action), patch.object(app, "run_react", return_value=route),
                  patch("chat_workflows.project_source", return_value=project),
                  patch("chat_workflows.recovery_plan", return_value=plan) as recovery):
                result = await app.chat(self.body(request))
                self.assertEqual(request, result["engineeringTask"]["plan"]["outputTitle"])
                self.assertEqual((mode, digest), recovery.call_args.args[2:])

    async def test_model_routes_three_independent_planners_without_rules(self):
        body = self.body("照旧交付平面稿、实体和说明，各自准备")
        steps = [{"action": action, "request": request} for action, request in
                 (("cad_create", "平面稿"), ("solidworks_part", "实体"), ("wps_document", "说明"))]
        started, ready = set(), asyncio.Event()
        template = self.root / "part.prtdot"
        template.write_bytes(b"template")

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            if "schema" in context:
                return json.dumps({"steps": steps})
            action = context["assigned_step"]["action"]
            started.add(action)
            if len(started) == 3:
                ready.set()
            await asyncio.wait_for(ready.wait(), 2)
            functions = {tool.name: tool.func for tool in tools}
            if action == "solidworks_part":
                status = await functions["create_solidworks_part"](output_title="法兰", outer_diameter=150, thickness=20)
            elif action == "cad_create":
                status = await functions["create_drawing"](output_title="正视图",
                    entities=[{"kind": "circle", "points": [[0, 0]], "radius": 75}])
            else:
                status = await functions["create_wps_document"]("说明", [{"heading": "范围", "paragraphs": ["法兰。"]}])
            self.assertEqual("planned", status["status"])
            return "已规划"

        with (patch.object(app, "plan_solidworks_requirements", AsyncMock(return_value={"parameters": [], "conditions": []})),
              patch.object(app, "run_react", model), patch.object(app, "server_config", return_value=(template, [])),
              patch.object(app, "part_template", return_value=template), patch("workflow_intent.workflow_steps") as rules):
            result = await app.chat(body)
        rules.assert_not_called()
        self.assertEqual(["create", "solidworks", "wps"], [row["kind"] for row in result["engineeringTasks"]])
        self.assertTrue(all("dependsOn" not in row["plan"] for row in result["engineeringTasks"]))
        app.spawn.assert_not_called()

    async def test_intent_model_is_scoped_to_routing(self):
        request = "什么是公差？"
        custom = app.RequestModel(url="https://example.org/v1", name="small", key="test")
        for selected, expected in [("light", "light"), (custom, custom.model_dump()), (None, "main")]:
            body = self.body(request)
            body.model_profile, body.reasoning_effort = "main", "high"
            body.analysis_model = selected
            calls = []

            async def model(query, instructions, *tools, **kwargs):
                context = json.loads(query)
                calls.append((context.get("action", "router"), app.REQUEST_MODEL.get(),
                              app.REQUEST_REASONING_EFFORT.get()))
                if "schema" in context:
                    if selected == custom:
                        raise TimeoutError
                    return json.dumps({"steps": [{"action": "chat", "request": request}]})
                return "公差是允许的变动量。"

            with (self.subTest(selected=selected), patch.object(app, "run_react", model),
                  patch.object(app, "available_models", return_value=["main", "light"]),
                  patch.object(app, "reasoning_efforts", return_value=["high"]),
                  patch("chat_workflows.reasoning_efforts", return_value=["low"])):
                await app.invoke_request(body, app.chat)
                self.assertEqual([("router", expected, None if selected == custom else "low"),
                                  ("chat", "main", "high")], calls)

    async def test_invalid_route_and_chat_never_fall_back_to_keyword_dispatch(self):
        request = "请用 AutoCAD 画一张图，同时编写 WPS 报告"
        for raw in ("bad json", json.dumps({"steps": [{"action": "chat", "request": request}]})):
            calls = []

            async def model(query, instructions, *tools, **kwargs):
                context = json.loads(query)
                if "schema" in context:
                    return raw
                calls.append(context["action"])
                return "请说明具体需求。"

            with self.subTest(raw=raw), patch.object(app, "run_react", model):
                result = await app.chat(self.body(request))
                self.assertEqual(["chat"], calls)
                self.assertNotIn("engineeringTasks", result)

    async def test_model_distinguishes_a_free_form_answer_from_a_new_question(self):
        for resume, text in ((True, "就叫装配说明"), (False, "装配时应该注意什么？")):
            body = self.body("整理一份说明")
            body.messages.extend([app.Message(role="assistant", content=app.WORKFLOW_CONFIRMATION + "\n名称？"),
                                  app.Message(role="user", content=text)])
            action = "wps_document" if resume else "chat"
            source = body.messages[0 if resume else -1]
            response = {"continue_previous": resume, "steps": [{"action": action, "request": source.content}]}
            with (self.subTest(resume=resume), patch.object(app, "run_react", return_value=json.dumps(response)) as model,
                  patch.object(app, "_plan_chat", return_value={"text": "完成"}) as plan):
                await app.chat(body)
                self.assertEqual("整理一份说明", json.loads(model.call_args.args[0])["pendingRequest"])
                self.assertIs(source, plan.call_args.args[1])
                self.assertEqual(action, plan.call_args.kwargs["workflow_action"])

    async def test_chat_tool_submits_same_kind_and_non_adjacent_dependency_once(self):
        body = self.body("请整理甲稿、乙稿，甲稿之后再整理丙稿")
        ready = asyncio.Event()
        started = []
        routed = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            if "schema" in context:
                routed.append(context["request"])
                return json.dumps({"steps": [{"action": "chat", "request": context["request"]}]})
            functions = {tool.name: tool for tool in tools}
            if context["action"] == "chat":
                steps = [{"action": "wps_document", "request": name} for name in ("甲稿", "乙稿", "丙稿")]
                steps[2]["after"] = 0
                result = await functions["submit_workflows"].invoke({"user_request": context["current_request"],
                                                                     "steps": steps})
                self.assertEqual("accepted", result["status"])
                self.assertTrue(kwargs["completed"]())
                return "已提交"
            title = context["assigned_step"]["request"]
            started.append(title)
            if title == "乙稿":
                ready.set()
            if title == "甲稿":
                await asyncio.wait_for(ready.wait(), 2)
            if title == "丙稿":
                self.assertEqual("甲稿", context["already_planned"][0]["title"])
            await functions["create_wps_document"].func(title, [{"heading": "范围", "paragraphs": [title]}])
            return "已规划"

        with patch.object(app, "run_react", model):
            result = await app.chat(body)
        self.assertEqual(1, len(routed))
        first, second, last = result["engineeringTasks"]
        self.assertEqual(["甲稿", "乙稿", "丙稿"], [row["plan"]["outputTitle"] for row in result["engineeringTasks"]])
        self.assertNotIn("dependsOn", second["plan"])
        self.assertEqual(first["id"], last["plan"]["dependsOn"])
        self.assertEqual(3, len(started))
        app.spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
