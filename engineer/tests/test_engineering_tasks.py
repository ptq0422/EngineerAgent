import asyncio
from contextlib import asynccontextmanager
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engineering_tasks import TaskStore, digest
from engineering_parameters import bind_geometry, bind_text
from solidworks_authoring_skills import guidance as authoring
from starlette.exceptions import HTTPException


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TaskStore(self.tmp.name)
        self.owner = str(uuid4())

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, key='request', **kwargs):
        return self.store.create(self.owner, 'chat-A', key, 'create', {'unit': 'mm'}, **kwargs)

    def test_report_version_follows_verified_parent_and_blocks_queue(self):
        plan = {"cadReportSource": {"taskId": "parent"}}
        def create(key, data=plan, kind="wps", thread="chat-A"):
            return self.store.create(self.owner, thread, key, kind, data)

        pending = create("pending")
        running = create("queued")
        queued = self.store.confirm(self.owner, running["id"], 1)
        sibling = create("other", {"cadReportSource": {"taskId": "sibling"}})
        revision = {"revisionBase": {"taskId": "parent"}}
        other = create("external", revision, "create", "chat-B")
        self.store.state(other, "completed", result={"verified": True})
        child = create("revision", revision, "create")
        self.store.state(child, "failed", result={"verified": True})
        self.store.check_report_version(self.owner, "chat-A", "parent")
        self.store.state(child, "completed", result={"verified": True})
        versions = {t["id"]: t.get("reportOutdated") for t in self.store.list(self.owner, "chat-A")}
        self.assertTrue(versions[pending["id"]])
        self.assertFalse(versions[sibling["id"]])
        with self.assertRaisesRegex(HTTPException, "修订版"):
            self.store.confirm(self.owner, pending["id"], 1)
        with self.assertRaisesRegex(HTTPException, "修订版"):
            self.store.claim(queued)
        self.assertEqual("queued", self.store.confirm(self.owner, sibling["id"], 1)["status"])

    def test_idempotent_and_owner_isolated(self):
        first = self.create()
        self.assertEqual(first['id'], self.create()['id'])
        with self.assertRaises(HTTPException):
            self.store.get(str(uuid4()), first['id'])
        self.assertEqual([], self.store.list(self.owner, 'chat-B'))

    def test_records_execution_on_legacy_activity_list(self):
        task = self.create()
        first_run = {"id": "planning", "events": [{"name": "create"}]}
        self.store.change(self.owner, task["id"], lambda row: row.update(activityRuns=[first_run]))
        self.store.record_activity(task, "execute", "确认执行", "done", [{"name": "save"}])
        runs = self.store.get(self.owner, task["id"])["activityRuns"]
        self.assertEqual(first_run, runs["planning"])
        self.assertEqual([{"name": "save"}], runs["execute"]["events"])

    def test_confirmation_version_and_parameter_invalidation(self):
        task = self.create()
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 2)
        self.store.save_parameters(self.owner, 'chat-A', 0, [{'name': '孔半径', 'value': '15', 'unit': 'mm', 'source': '设计输入'}])
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)
        self.assertTrue(self.store.list(self.owner, 'chat-A')[0]['outdated'])

    def test_parameter_optimistic_lock_and_planning_snapshot(self):
        snapshot = self.store.parameters(self.owner, 'chat-A')
        self.store.save_parameters(self.owner, 'chat-A', 0, [])
        with self.assertRaises(HTTPException):
            self.store.save_parameters(self.owner, 'chat-A', 0, [])
        task = self.create(parameters=snapshot)
        self.assertEqual(0, task['parameterVersion'])
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)

    def test_template_fixed_per_conversation(self):
        source = Path(self.tmp.name) / 'original.dwt'
        source.write_bytes(b'original template')
        one = self.store.bind_template(self.owner, 'chat-A', 'cad', source.name, source)
        source.write_bytes(b'changed template')
        again = self.store.bind_template(self.owner, 'chat-A', 'cad', source.name, source)
        other = self.store.bind_template(self.owner, 'chat-B', 'cad', source.name, source)
        self.assertEqual(one['digest'], again['digest'])
        self.assertNotEqual(one['digest'], other['digest'])
        self.assertEqual(b'original template', Path(one['snapshot']).read_bytes())

    def test_confirm_is_idempotent_and_recovery_checks_file(self):
        task = self.create()
        self.store.confirm(self.owner, task['id'], 1)
        self.assertEqual('queued', self.store.confirm(self.owner, task['id'], 1)['status'])
        artifact = Path(self.tmp.name) / 'result.dwg'
        artifact.write_bytes(b'AC1032artifact')
        self.store.checkpoint(task, {'cadId': task['id']}, artifact)
        reopened = TaskStore(self.tmp.name)
        self.assertEqual(task['id'], reopened.recovered_result(task)['cadId'])
        artifact.write_bytes(b'corrupt')
        with self.assertRaises(HTTPException):
            reopened.recovered_result(task)

    def test_shared_parameter_resolution(self):
        snapshot = {'rows': [{'name': '孔半径', 'value': '2', 'unit': 'cm'}]}
        geometry = bind_geometry({'entities': [{'radius': 1}]}, {'entities.0.radius': '孔半径'}, snapshot, 'mm')
        self.assertEqual(20, geometry['entities'][0]['radius'])
        self.assertEqual('尺寸 2 cm', bind_text('尺寸 {{参数:孔半径}}', snapshot))
        self.assertEqual('尺寸 2cm', bind_text('尺寸 {{孔半径}}cm', snapshot))
        with self.assertRaises(HTTPException):
            bind_geometry({}, {'sourcePath': '孔半径'}, snapshot, 'mm')


class ComponentResourceTests(unittest.TestCase):
    def test_changed_component_source_or_metadata_invalidates_plan(self):
        from agent_workflows import component_resource_digest, verify_component_resources

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'Valve.dwg'
            sidecar = source.with_suffix('.components.json')
            source.write_bytes(b'original-dwg')
            sidecar.write_text('{"VALVE": {"name": "阀门"}}', encoding='utf-8')
            resource = {'name': '阀门', 'source': str(source), 'sha256': component_resource_digest(source)}
            verify_component_resources([resource])

            sidecar.write_text('{"VALVE": {"name": "截止阀"}}', encoding='utf-8')
            with self.assertRaises(HTTPException):
                verify_component_resources([resource])


class ComponentRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_publishes_only_inspected_pairs_and_preserves_existing_files(self):
        from base64 import b64encode
        from component_registration import ComponentUpload, register_component
        from project_components import component_identity

        @asynccontextmanager
        async def service(_):
            yield object()

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            root = data / "user"
            content = b"AC1032actual-pair-fixture"
            body = ComponentUpload(name="valve.dwg", dwg=b64encode(content).decode(),
                                   metadata='{"VALVE":{"name":"试验阀门"}}')
            accepted = False

            async def tool(client, name, *, path=None, **kwargs):
                if name == "acad_start":
                    return {}
                source = Path(path)
                self.assertEqual(content, source.read_bytes())
                self.assertEqual(body.metadata, source.with_suffix(".components.json").read_text(encoding="utf-8"))
                return ({"valid": True, "blocks": [{"block_name": "VALVE", "name": "试验阀门", "unit": "mm"}]}
                        if accepted else {"valid": False, "error": "块名不匹配"})

            with self.assertRaisesRegex(HTTPException, "块名不匹配"):
                await register_component(body, root, data, service, tool, builtin_roots=())
            self.assertFalse(root.exists())
            accepted = True
            result = await register_component(body, root, data, service, tool, builtin_roots=())
            target = root / body.name
            self.assertEqual(component_identity(target, "VALVE"), result["blocks"][0]["component_id"])
            with self.assertRaises(HTTPException) as duplicate:
                await register_component(body, root, data, service, tool, builtin_roots=())
            self.assertEqual(409, duplicate.exception.status_code)
            self.assertEqual(content, target.read_bytes())
            self.assertEqual(body.metadata, target.with_suffix(".components.json").read_text(encoding="utf-8"))


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import agent_backend
        import engineering_runtime
        self.app = agent_backend
        self.runtime = engineering_runtime
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = TaskStore(self.root / 'engineering')
        self.owner = uuid4()
        self.patches = [patch.object(self.app, 'STORE', self.store), patch.object(self.runtime, 'STORE', self.store),
                        patch.object(self.app, 'DATA', self.root), patch.object(self.app, 'output_folder', AsyncMock(return_value=None)), patch.object(self.app, 'drawing_unit', AsyncMock(return_value=None)),
                        patch.object(self.app, 'spawn'),
                        patch('solidworks_requirement_plan.run_react', AsyncMock(return_value='{"parameters":[],"conditions":[],"orders":[]}')),
                        patch.object(self.app, "search_knowledge", AsyncMock(return_value={"hits": []})),
                        patch.object(self.app, 'publish_output', AsyncMock(return_value={'savedPath': 'test-output'}))]
        for item in self.patches:
            item.start()
        self.runtime.JOBS.clear()
        self.runtime.QUEUES = {'cad': asyncio.Lock(), 'wps': asyncio.Lock()}

    def mock_route(self, *steps, **options):
        """Keep planner mocks independent from the separate routing model call."""
        from workflow_routing import WorkflowStep

        async def route(app, body, origin, refs, tasks, project, pending):
            source = pending or origin
            request = app.request_text(source.content)
            return source, [WorkflowStep(request=request, **({"action": item, **options} if isinstance(item, str) else item))
                            for item in steps]

        self.enterContext(patch("chat_workflows._semantic_steps", route))

    async def test_solidworks_foreground_only_even_with_legacy_settings(self):
        client = SimpleNamespace(connect=AsyncMock(return_value=True), disconnect=AsyncMock())
        executable = self.root / "solidworks-mcp.exe"
        executable.touch()
        request = self.app.Preferences(user_id=self.owner, solidworks_mode="background")
        (self.root / "solidworks").mkdir(exist_ok=True)
        (self.root / "solidworks" / "run-mode").write_text("background")
        with (patch.dict(self.app.os.environ, {"SOLIDWORKS_MCP_HEADLESS": "1"}),
              patch.object(self.app, "cad_template", AsyncMock(return_value=None)),
              patch.object(self.app, "server_config", return_value=(executable, [])),
              patch.object(self.app, "ensure_solidworks", AsyncMock(return_value=123)) as ensure,
              patch.object(self.app, "StdioClient", return_value=client) as connect):
            self.assertNotIn("solidworksMode", await self.app.preferences(request))
            async with self.app.service("solidworks"):
                env = connect.call_args.args[0].params["env"]
                self.assertEqual("0", env["SOLIDWORKS_MCP_HEADLESS"])
                self.assertEqual("123", env["ENGINEER_SW_INSTANCE"])
                ensure.assert_awaited_once_with(1)
            client.disconnect.assert_awaited_once()

    @patch("engineering_tasks.now", new=lambda: "2026-12-17T00:00:00.123456+00:00")
    async def test_cad_acknowledgement_is_reversible_and_bound_to_snapshot(self):
        task = self.store.create(self.owner, 'A', 'ack', 'create', {})
        result = dict(verified=True, cadId='file', requirements=[dict(passed=False), dict(passed=None)])
        task = self.store.state(task, 'completed', result=result)
        body = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'],
                                        action='acknowledge_cad', review_snapshot=task['updatedAt'])
        for update in [{'thread_id': 'B'}, {'revision': 2}, {'user_id': 'unrelated'}]:
            with self.assertRaises(HTTPException):
                await self.runtime.request(body.model_copy(update=update))
        await self.runtime.request(body)
        saved = self.store.get(self.owner, task['id'])
        self.assertEqual(saved['result'], result)
        self.assertEqual(saved['cadReviewReceipt']['cadId'], 'file')
        with self.assertRaises(HTTPException):
            await self.runtime.request(body)
        await self.runtime.request(body.model_copy(update={'action': 'reopen_cad', 'review_snapshot': saved['updatedAt']}))
        self.assertNotIn('cadReviewReceipt', self.store.get(self.owner, task['id']))
        for kind in ['wps', 'create']:
            row = self.store.change(self.owner, task['id'], lambda t: t.update(kind=kind, result={**result, 'verified': kind=='wps'}))
            with self.assertRaises(HTTPException):
                await self.runtime.request(body.model_copy(update={'review_snapshot': row['updatedAt']}))

    async def test_cad_confirmation_keeps_workbook_and_blocks_conflicts_before_model(self):
        self.mock_route('cad_create')
        from base64 import b64encode
        from run_cad_joint_plan import workbook
        from test_cad_complex_plate import plate

        uploaded = await self.app.extract_chat_attachment(self.app.ChatAttachment(
            user_id=self.owner, name="test.xlsx", content_base64=b64encode(workbook()).decode()))
        messages = [{"role": "user", "content": "按附件用 AutoCAD 新建定位板二维工程图。横向孔距 92 mm，安装孔径 12 mm。"}]
        ids = [uploaded["attachmentId"]]

        async def ask(keys):
            return await self.app.chat(self.app.ChatRequest(user_id=self.owner, thread_id="joint",
                                                            messages=messages, attachment_ids=keys))

        async def model(query, instructions, *tools, **kwargs):
            rules = json.loads(query)["source_drawing_acceptance"]
            self.assertEqual("横向孔距 92 mm", rules[0]["confirmed_clauses"][0]["original"])
            create = next(tool for tool in tools if tool.__name__ == "create_drawing")
            result = await create(plan=plate())
            self.assertEqual("planned", result["status"], result)
            return "已提交"

        with patch.object(self.app, "run_react", AsyncMock()) as react:
            response = await ask(ids)
            group, = response["workflowClarification"]["groups"]
            row, = group["questions"]
            self.assertIn("G2", row["prompt"])
            self.assertEqual([], self.store.list(self.owner, "joint"))
            messages.append({"role": "assistant", "content": response["text"]})
            messages.append({"role": "user", "content": "工程确认单答复\n仍按 92 mm"})
            self.assertIn("workflowClarification", await ask(ids))
            with self.assertRaisesRegex(HTTPException, "验收表缺失"):
                await ask([])
            react.assert_not_awaited()

        keys = response["workflowClarification"]["cadAttachmentIds"]
        messages[-1]["content"] = f"工程确认单答复\n{group['title']}\n{row['label']}（{row['prompt']}）：{row['options'][0]}"
        with patch.object(self.app, "run_react", model), patch.object(self.app, "ability", lambda fn, *_: fn):
            plan = (await ask(keys))["engineeringTask"]["plan"]
        self.assertEqual(4, len([r for r in plan["requirements"] if r.get("source_sha256")]))
        self.assertIn("已确认按验收表采用 90 mm", str(plan["requestTrace"]["links"]))
        self.assertNotIn("92 mm", str(plan["requestTrace"]["review"]))
        self.assertIn("92 mm", str(plan["requestTrace"]["messages"]))

    async def test_bound_revision_chat_exposes_constraints_and_keeps_approved_base(self):
        self.mock_route('cad_edit')
        from engineering_tasks import digest
        from test_cad_parameter_guard import bound_plate

        drawing = str(uuid4())
        source = self.root / "cad" / f"{drawing}.dwg"
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"verified-test-drawing")
        original = {"id": "original", "kind": "create", "status": "completed", "plan": bound_plate(),
                    "result": {"cadId": drawing, "savedPath": str(source), "geometryHandles": [["holes_1", "A"]]}}
        checkpoint = {"file": str(source), "digest": digest(source), "result": {"verified": True}}

        async def model(query, instructions, *tools, **kwargs):
            ctx = json.loads(query)
            self.assertIn("G3", ctx["active_drawing_plan"]["parameter_constraints"][0]["source"])
            self.assertEqual(6, len(ctx["active_hole_revision"]["holes"]))
            calls = {fn.__name__: fn for fn in tools}
            conflict = await calls["revise_linked_holes"](section_view_id="section", diameter_mm=16)
            self.assertIn("G3", conflict["error"])
            direct = await calls["modify_drawing"](source=drawing, edits=[{"operation": "radius", "handle": "A", "radius": 8}])
            self.assertIn("关联修订", direct["error"])
            self.assertIn("原计划", (await calls["create_drawing"](plan={}))["error"])
            moved = await calls["revise_linked_holes"](section_view_id="section", offset_mm=[0, 5])
            self.assertEqual("planned", moved["status"])
            return "已提交"

        body = self.app.ChatRequest(user_id=self.owner, active_dwg=drawing, thread_id="bound",
            messages=[{"role": "user", "content": "修改当前图纸，下排孔上移 5 mm，保留孔径。"}])
        with (patch.object(self.store, "list", return_value=[original]),
              patch.object(self.store, "recovered_record", return_value=checkpoint),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            task = (await self.app.chat(body))["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertEqual("original", task["plan"]["revisionBase"]["taskId"])
        self.assertEqual(6, len(task["plan"]["parameterTargets"]["features.holes.geometry.diameter"]))
        self.assertEqual(1, len(self.store.list(self.owner, "bound")))

    async def test_cad_record_checks_current_file_and_refuses_stale_wps_execution(self):
        self.mock_route("wps_report", use_active_dwg=True)
        drawing = str(uuid4())
        path = self.root / "cad" / (drawing + ".dwg")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"test version")
        plan = {"planV2": {"views": [], "features": [], "unit": "mm"}, "outputTitle": "样件"}
        task = {"id": "source", "kind": "create", "status": "completed", "plan": plan,
                "result": {"cadId": drawing, "savedPath": str(path), "verified": True,
                           "geometryHandles": [["overall", "E1"]]}}
        body = self.app.ChatRequest(user_id=self.owner, thread_id="review", active_dwg=drawing,
            workspace_path=str(self.root), messages=[{"role": "user", "content": "请读取当前 DWG，生成 WPS 验收报告"}])
        with (patch.object(self.store, "list", return_value=[task]),
              patch.object(self.app, "WPS_ROOT", self.root),
              patch.object(self.app, "run_react", side_effect=AssertionError("不应让模型猜测尺寸")),
              patch("cad_wps_report.verify_dwg", return_value=("passed", "1 项几何关系通过")),
              patch("cad_wps_report.read_saved_geometry", return_value={"E1": {"measurement": 240, "axis": "x"}})):
            report = (await self.app.chat(body))["engineeringTask"]
        self.assertEqual("wps", report["kind"])
        self.assertIn("240（#E1）", str(report["plan"]["documentSections"]))
        self.assertEqual("source", report["plan"]["cadReportSource"]["taskId"])
        path.write_bytes(b"changed version")
        queued = self.store.confirm(self.owner, report["id"], report["revision"])
        with patch.object(self.runtime, "execute_new_document") as writer:
            await self.runtime.execute_task(queued)
            writer.assert_not_awaited()
        self.assertIn("来源 DWG", self.store.get(self.owner, queued["id"])["error"])

    def test_revision_null_collections_use_defaults_but_required_title_remains_required(self):
        revision = self.app.DrawingPlanRevision.model_validate({"output_title": "增窗", "summary": "新增窗",
            "geometry_updates": None, "input_updates": None, "remove_annotations": None,
            "add_features": [{"id": "window"}]})
        self.assertEqual({}, revision.geometry_updates)
        self.assertEqual([], revision.remove_annotations)
        self.assertEqual("window", revision.add_features[0]["id"])
        with self.assertRaises(ValueError):
            self.app.DrawingPlanRevision.model_validate({"output_title": None, "summary": "增窗"})

    async def asyncTearDown(self):
        await asyncio.gather(*self.runtime.JOBS.values(), return_exceptions=True)
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    async def test_autonomous_tasks_dispatch_in_dependency_order(self):
        first, second = self.store.create_batch(
            self.owner, "A", [("cad:r", "create", {}, None), ("wps:r", "wps", {}, "cad:r")],
            self.store.parameters(self.owner, "A"), auto_execute=True,
        )
        self.assertEqual(["awaiting_confirmation", "queued"], [task["status"] for task in (first, second)])
        self.assertNotIn("confirmedAt", first)
        first = self.store.confirm(self.owner, first["id"], first["revision"])
        executed = []

        async def execute(task):
            self.assertTrue(self.store.claim(task))
            executed.append(task["id"])
            self.store.state(task, "completed")

        with patch.object(self.runtime, "execute_task", execute):
            self.runtime.spawn(second)
            self.assertNotIn(second["id"], self.runtime.JOBS)
            self.runtime.spawn(first)
            await self.runtime.JOBS[first["id"]]
            await self.runtime.JOBS[second["id"]]
        self.assertEqual([first["id"], second["id"]], executed)

    async def test_automatic_repair_can_replace_a_dependency_without_confirming_the_downstream_task(self):
        model, drawing = self.store.create_batch(
            self.owner, "A", [("model", "solidworks_mcp", {}, None), ("drawing", "create", {}, "model")],
            self.store.parameters(self.owner, "A"),
        )
        model = self.store.state(model, "failed")
        repair = self.store.queue_solidworks_continuation(model, {"outputTitle": "修复模型"})
        drawing = self.store.get(self.owner, drawing["id"])
        self.assertEqual("queued", repair["status"])
        self.assertTrue(repair["autoExecute"])
        self.assertEqual("awaiting_confirmation", drawing["status"])
        self.assertEqual(repair["id"], drawing["plan"]["dependsOn"])

    async def test_missing_schedule_is_completed_before_auto_execution(self):
        plan = {"outputTitle": "骨架", "outputNames": ["skeleton.sldprt"]}

        async def model(query, instructions, schedule, **kwargs):
            await schedule(["外壳", "装配"])

        with (patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", model)):
            await self.app.ensure_delivery_plan(plan, "请分阶段执行", staged_delivery=True)
        self.assertTrue(plan["autoAdvance"])
        notice = self.runtime.delivery_progress_text(plan, "queued")
        self.assertIn("3 个任务单", notice)
        self.assertIn("3. 装配", notice)
        task = self.store.create(self.owner, "A", "initial", "solidworks_mcp", plan, "queued")
        failed = self.store.state(task, "failed")
        repair = self.store.queue_solidworks_continuation(failed, {"outputTitle": "修复骨架"})
        self.assertEqual(task["plan"]["deliveryId"], repair["plan"]["deliveryId"])
        self.assertEqual(plan["deliveryProgress"], repair["plan"]["deliveryProgress"])

    async def test_completed_solidworks_stage_automatically_plans_next_stage(self):
        source = self.root / "first.sldprt"
        source.write_bytes(b"completed stage")
        progress = {"titles": ["试件", "母曲面"], "current": 1}
        task = self.store.create(self.owner, "A", "staged", "solidworks_mcp", {
            "outputTitle": "试件", "outputNames": [source.name], "outputFolder": str(self.root),
            "operations": [{"id": "create", "tool": "create_part", "arguments": {}}],
            "autoAdvance": True, "deliveryProgress": progress, "finalVerification": {"solid_body_count": 1},
        }, "queued")
        default_tools = self.app.DEFAULT_PLANNING_TOOLS
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}}
                   for name in (*default_tools, "create_assembly", "generate_drawing_package")}
        source_hit = {"kind": "design", "name": "试件设计手册.md", "section": "母曲面", "text": "连接面取切线过渡。"}

        async def execute(row):
            self.assertTrue(self.store.claim(row))
            self.store.state(row, "completed", result={"files": [str(source)]})

        async def model(query, instructions, *tools, **kwargs):
            payload = json.loads(query)
            self.assertEqual(default_tools, tuple(tool["name"] for tool in payload["solidworks_tool_schemas"]))
            self.assertIn("create_assembly", payload["solidworks_capabilities"])
            context = payload["continuation"]
            self.assertIn(authoring("planning"), instructions)
            self.assertNotIn(authoring("recovery"), instructions)
            self.assertEqual(2, context["next_stage"])
            self.assertEqual("母曲面", context["next_stage_title"])
            self.assertEqual(str(source), context["models"][0]["path"])
            locate = next(fn for fn in tools if fn.__name__ == "search_standards")
            self.assertEqual([source_hit], (await locate("母曲面连接", "design"))["hits"])
            submit = next(fn for fn in tools if fn.__name__ == "plan_solidworks_operations")
            accepted = await submit("母曲面", [
                {"id": "open", "tool": "open_model", "arguments": {"input_data": {"file_path": str(source)}}},
                {"id": "save", "tool": "save_file", "arguments": {"input_data": {"file_path": {"$output": "second.sldprt"}}}},
            ])
            self.assertEqual({"status": "planned"}, accepted)
            return "已规划"

        with (patch.object(self.runtime, "execute_task", execute), patch.object(self.runtime, "spawn") as dispatch,
              patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
              patch.object(self.app, "search_knowledge", AsyncMock(return_value={"hits": [source_hit]})),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            await self.runtime.run(task)
            await self.runtime.CONTINUATION_JOBS[task["id"]]
        previous = self.store.get(self.owner, task["id"])
        child = self.store.get(self.owner, previous["continuation"]["taskId"])
        self.assertEqual({**progress, "current": 2}, child["plan"]["deliveryProgress"])
        self.assertEqual([{key: source_hit[key] for key in ("kind", "name", "section")}], child["plan"]["librarySources"])
        self.assertNotIn("finalVerification", child["plan"])
        self.assertEqual("queued", child["status"])
        dispatch.assert_called_once_with(child)
        completion_id = f"{task['id']}:{task['revision']}:complete"
        self.assertEqual([completion_id], list(previous["progressNotes"]))

        def add_legacy_notes(row):
            self.runtime.record_continuation_note(row, "planning", "正在自动规划第 2/2 阶段「母曲面」。")
            self.runtime.record_continuation_note(row, "queued", "已生成续建任务单「母曲面」，正在自动执行。")

        self.store.change(self.owner, task["id"], add_legacy_notes)
        snapshot = await self.runtime.request(self.runtime.TaskRequest(user_id=str(self.owner), thread_id="A", action="list"))
        self.assertEqual([completion_id], [note["id"] for note in snapshot["conversationNotes"]])

    async def test_continuation_does_not_replay_model_failures(self):
        from agent_react import ModelTemporarilyUnavailable, temporary_model_failure
        self.assertTrue(temporary_model_failure(RuntimeError("APIConnectionError: Connection error.")))
        self.assertTrue(temporary_model_failure(RuntimeError(
            "BadRequestError: Error code: 400 - {'error': {'message': 'Upstream request failed'}}")))
        self.assertFalse(temporary_model_failure(RuntimeError(
            "BadRequestError: Error code: 400 - {'error': {'message': 'Invalid model parameters'}}")))
        outage = ModelTemporarilyUnavailable("test")
        accepted = AsyncMock(side_effect=outage)
        self.assertEqual("", await self.app.request_continuation_plan(accepted, {"solidworks": {"plan": {}}}, "task"))
        self.assertEqual(1, accepted.await_count)
        invalid = AsyncMock(side_effect=HTTPException(422, "invalid"))
        self.assertEqual("invalid", await self.app.request_continuation_plan(invalid, {}, "task"))
        exhausted = AsyncMock(side_effect=outage)
        with self.assertRaises(ModelTemporarilyUnavailable):
            await self.app.request_continuation_plan(exhausted, {}, "task")
        self.assertEqual(1, exhausted.await_count)

    async def test_exhausted_continuation_model_failure_stays_out_of_conversation(self):
        from agent_react import ModelTemporarilyUnavailable
        task = self.store.create(self.owner, "A", "outage", "solidworks_mcp",
                                 {"outputFolder": str(self.root)}, "failed")
        with patch.object(self.app, "replan_solidworks_task", AsyncMock(side_effect=ModelTemporarilyUnavailable("test"))):
            await self.runtime.continue_solidworks(task)
        stored = self.store.get(self.owner, task["id"])
        self.assertEqual("failed", stored["continuation"]["status"])
        self.assertFalse(stored.get("progressNotes"))

    def test_repair_history_tracks_actual_picks_across_renames_and_stops_at_completed_stage(self):
        previous = self.store.create(self.owner, "A", "stage1", "solidworks_mcp", {}, "completed")
        for name in ("first", "renamed"):
            plan = {"continuationFrom": previous["id"], "operations": [
                {"id": "probe", "tool": "list_faces", "arguments": {}},
                {"id": name, "tool": "create_boundary_surface", "arguments": {}}]}
            previous = self.store.create(self.owner, "A", name, "solidworks_mcp", plan, "failed")
            trace = self.app.SolidWorksTrace(self.app.task_artifact(previous, self.root).with_suffix(".trace"))
            session = trace.new_session()
            trace.step = "probe"
            with trace.call(session, "list_faces", {}) as outcome:
                outcome["result"] = {"count": 0, "faces": []}
            trace.step = name
            args = {"input_data": {"direction_1": [{"sketch": name, "point_mm": [-11, 19, 0]}]}}
            with trace.call(session, "create_boundary_surface", args) as outcome:
                outcome["result"] = {"status": "error", "message": "no feature"}
            self.store.change(self.owner, previous["id"], lambda t: t.update(nodeStates={name: {"status": "failed"}}))
        first, retry = self.app._repair_history(self.store.get(self.owner, previous["id"]))
        self.assertEqual(first["task_id"], retry["repeats_pick_points_mm_of"])
        self.assertNotIn("repeats_arguments_of", retry)
        self.assertEqual(args, retry["actual_arguments"])
        self.assertEqual(0, json.loads(first["measurements"][0]["result"])["count"])

    async def test_failed_solidworks_task_notifies_then_queues_new_plan_from_saved_model(self):
        source = self.root / "saved.sldprt"
        source.write_bytes(b"model before failure")
        plan = {"outputTitle": "箱体", "outputNames": [source.name], "outputFolder": str(self.root),
                "autonomous": True, "operations": [{"id": "cut", "tool": "create_cut_extrude", "arguments": {}}]}
        task = self.store.create(self.owner, "A", "original", "solidworks_mcp", plan, "queued")
        dependent = self.store.create(self.owner, "A", "downstream", "wps", {"dependsOn": task["id"]}, "queued")
        self.store.claim(task)
        self.store.change(self.owner, task["id"], lambda row: row.update(
            nodeStates={"cut": {"status": "failed"}},
            savedModels={"save": {"savedModel": str(source), "digest": self.app.saved_file_digest(source)}},
        ))
        fresh = "repaired.sldprt"
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}}
                   for name in ("open_model", "save_file")}

        async def chat_model(query, instructions, *tools, **kwargs):
            with self.app.activity("model", "gpt-6.2-sol"):
                snapshot = await self.runtime.request(self.runtime.TaskRequest(
                    user_id=str(self.owner), thread_id="A", action="list",
                ))
                parent = next(row for row in snapshot["tasks"] if row["id"] == task["id"])
                live = next(run for run in parent["activityRuns"].values() if run["id"].startswith("continuation:"))
                self.assertEqual("running", live["status"])
                self.assertEqual(("gpt-6.2-sol", "running"),
                                 (live["events"][-1]["name"], live["events"][-1]["status"]))
            details = json.loads(query)["continuation"]
            self.assertIn(authoring("recovery"), instructions)
            self.assertEqual("cut", details["failed_node"]["id"])
            self.assertEqual("cut", details["repair_history"][0]["node"])
            self.assertEqual(str(source), details["models"][0]["path"])
            notices = self.store.get(self.owner, task["id"])["progressNotes"]
            self.assertIn("正在修复", next(iter(notices.values()))["text"])
            self.assertNotIn("revise_solidworks_operations", {action.__name__ for action in tools})
            submit = next(action for action in tools if action.__name__ == "plan_solidworks_operations")
            result = await submit("箱体续建", [
                {"id": "open", "tool": "open_model", "arguments": {"input_data": {"file_path": str(source)}}},
                {"id": "save", "tool": "save_file", "arguments": {"input_data": {"file_path": {"$output": fresh}}}},
            ])
            self.assertEqual({"status": "planned"}, result)
            return "已规划"

        await self.runtime.handle_failure(task, HTTPException(502, "切除未切到实体"), self.root / "report.json", True)
        task = self.store.get(self.owner, task["id"])
        with (patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
              patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", chat_model), patch.object(self.runtime, "spawn") as dispatch):
            await self.runtime.continue_solidworks(task)
        stopped = self.store.get(self.owner, task["id"])
        self.assertEqual(plan, stopped["plan"])
        self.assertEqual("failed", stopped["status"])
        activity = next(run for run in stopped["activityRuns"].values() if run["id"].startswith("continuation:"))
        self.assertEqual("done", activity["status"])
        self.assertEqual("done", activity["events"][-1]["status"])
        child = self.store.get(self.owner, stopped["continuation"]["taskId"])
        self.assertEqual("queued", child["status"])
        self.assertEqual([fresh], child["plan"]["outputNames"])
        self.assertEqual(child["id"], self.store.get(self.owner, dependent["id"])["plan"]["dependsOn"])
        dispatch.assert_called_once_with(child)
        self.assertEqual(b"model before failure", source.read_bytes())

    async def test_reuses_source_and_reports_failed_checks_after_delivery(self):
        self.runtime.QUEUES["solidworks"] = asyncio.Lock()
        source = self.root / "front.sldprt"
        source.write_bytes(b"verified source")
        output = self.root / "controller.sldasm"
        export = self.root / "controller.step"
        operations = [
            {"id": "create", "tool": "create_assembly", "arguments": {}},
            {"id": "insert", "tool": "insert_component", "arguments": {"input_data": {"file_path": {"$workspace": source.name}}}},
            {"id": "save", "tool": "save_file", "arguments": {"input_data": {"file_path": {"$output": output.name}}}},
            {"id": "export", "tool": "export_step", "arguments": {"input_data": {"file_path": {"$output": export.name}}}},
        ]
        task = self.store.create(self.owner, "same-chat", "verification", "solidworks_mcp", {
            "operations": operations, "outputFolder": str(self.root), "outputNames": [output.name, export.name],
            "finalVerification": {"component_count": 3},
        }, status="queued")
        names = ("create_assembly", "insert_component", "verify_model", "save_file", "export_step", "rebuild_model",
                 "open_model", "close_model", "list_open_documents")
        cards = [SimpleNamespace(name=name, description="", input_params={"type": "object"}) for name in names]
        client = SimpleNamespace(list_tools=AsyncMock(return_value=cards))
        active = None
        recorded = []

        @asynccontextmanager
        async def service(_):
            yield client

        async def tool(_, name, **params):
            nonlocal active
            inputs = params.get("input_data", {})
            if name == "list_open_documents":
                return {"documents": [{"is_active": True, "path": active}] if active else []}
            recorded.append(name)
            if name == "create_assembly":
                active = "Assembly"
            elif name == "insert_component":
                self.assertEqual(str(source), inputs["file_path"])
            elif name == "save_file":
                active = inputs["file_path"]
                Path(active).write_bytes(b"assembly")
            elif name == "open_model":
                active = inputs["file_path"]
                self.assertTrue(inputs["read_only"])
                self.assertEqual(output.parent, Path(active).parent)
                self.assertNotEqual(output, Path(active))
                self.assertEqual(output.read_bytes(), Path(active).read_bytes())
            elif name == "verify_model":
                self.assertEqual({"component_count": 3, "no_interference": True}, inputs)
                self.assertNotEqual(output, Path(active))
                return {"status": "success", "verdict": "fail", "checks": [
                    {"name": "component_count", "passed": False, "expected": 3, "actual": 1},
                ]}
            elif name == "close_model":
                self.assertEqual({"save": False}, inputs)
                active = str(output)
            elif name == "export_step":
                Path(inputs["file_path"]).write_bytes(b"exported")
            return {"status": "success"}

        with (patch.object(self.app, "service", service), patch.object(self.app, "tool", tool),
              patch.object(self.app, "propose_solidworks_repair", AsyncMock()) as repair):
            await self.runtime.run(task)
            repair.assert_not_called()
        finished = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", finished["status"])
        self.assertEqual(["create_assembly", "insert_component", "save_file", "export_step", "open_model",
                          "verify_model", "close_model"], recorded)
        self.assertEqual("fail", finished["result"]["modelChecks"][0]["result"]["verdict"])
        report = next(iter(finished["progressNotes"].values()))["text"]
        self.assertIn("组件实例数 · 未通过", report)
        self.assertIn("实测 1，预期 3", report)
        self.assertEqual(output.name, finished["result"]["filename"])
        timing = finished["executionAttempts"][0]
        self.assertEqual((1, "completed"), (timing["attempt"], timing["status"]))
        self.assertLessEqual(timing["startedAt"], timing["finishedAt"])
        self.assertGreaterEqual(timing["durationMs"], 0)
        self.assertEqual(b"verified source", source.read_bytes())

    async def planned(self, workspace=None):
        self.mock_route('cad_create')
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[{'kind': 'circle', 'points': [[0, 0]], 'radius': 10}], unit='mm')
            return 'planned'
        body = self.app.ChatRequest(user_id=self.owner, thread_id='A', request_id='one',
                                    workspace_path=str(workspace) if workspace else None,
                                    messages=[{'role': 'user', 'content': 'Draw a circle.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            result = await self.app.chat(body)
        self.assertNotIn('cadId', result)
        self.assertEqual('awaiting_confirmation', result['engineeringTask']['status'])
        return result['engineeringTask']

    async def test_bound_workspace_is_the_direct_output_folder(self):
        workspace = self.root / 'project'
        task = await self.planned(workspace)
        self.assertEqual(workspace, Path(task['plan']['outputFolder']))

    async def test_cad_streamed_confirmation_and_replay_cannot_authorize_drawing(self):
        self.mock_route('cad_create')
        async def model(query, instructions, *tools, **kwargs):
            sink = self.app.TEXT_STREAM.get()
            await sink({"delta": "先绘制零件外轮廓。"})
            await tools[0](entities=[{'kind': 'circle', 'points': [[0, 0]], 'radius': 10}], unit='mm')
            await sink({"delta": "方案已确认。"})
            return "方案已确认。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id='A', request_id='intro',
                                    messages=[{'role': 'user', 'content': 'Draw a circle.'}])
        sink = AsyncMock()
        token = self.app.TEXT_STREAM.set(sink)
        try:
            with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
                result = await self.app.invoke_request(body, self.app.chat)
                replay = await self.app.invoke_request(body, self.app.chat)
        finally:
            self.app.TEXT_STREAM.reset(token)
        self.app.spawn.assert_not_called()
        self.assertIn("点击确认执行", result["text"])
        for response in (result, replay):
            task = response["engineeringTask"]
            self.assertEqual("awaiting_confirmation", task["status"])
            self.assertNotIn("autoExecute", task)
            self.assertNotIn("confirmedRevision", task)
            self.assertNotIn("confirmedAt", task)
        self.assertEqual(result['engineeringTask']['id'], replay['engineeringTask']['id'])
    async def test_cad_first_submission_schema_units_and_audit(self):
        self.mock_route('cad_create')
        from contextlib import redirect_stdout
        from io import StringIO
        from cad_plan_audit import audit, checkpoint
        from cad_plan_contract import SUPPORTED_OPERATION_KINDS

        schema = self.app.Geometry.model_json_schema()
        options = schema["properties"]["plan"]["anyOf"]
        self.assertEqual([{"$ref": "#/$defs/CadPlanV2"}, {"type": "null"}], options)
        for name in ("PlanOperation", "PlanAnnotation"):
            self.assertEqual(SUPPORTED_OPERATION_KINDS, set(schema["$defs"][name]["properties"]["kind"]["enum"]))
        cursor = checkpoint(self.store.path)
        self.app.drawing_unit.return_value = "cm"
        async def model(query, instructions, *tools, **kwargs):
            self.assertNotIn(authoring("planning"), instructions)
            draw = next(tool.func for tool in tools if tool.name == "create_drawing")
            raw = {"features": [{"id": "plate", "kind": "rectangle", "geometry": {"width": 8, "height": 4}}]}
            result = await draw(plan=raw, **options_for_request)
            self.assertEqual("planned", result["status"], result)
            return "已建单"

        with patch.object(self.app, "run_react", model):
            for unit, code, options_for_request in (("cm", 5, {}), ("in", 1, {"unit": "in"})):
                request = self.app.ChatRequest(user_id=self.owner, thread_id=unit, request_id=unit,
                    messages=[{"role": "user", "content": "绘制一份矩形板二维 AutoCAD DWG。"}])
                result = await self.app.invoke_request(request, self.app.chat)
                plan = result["engineeringTask"]["plan"]
                self.assertEqual(unit, plan["planV2"]["unit"])
                self.assertEqual(unit, plan["geometry"]["unit"])
                self.assertEqual(code, plan["unitCode"])
                self.assertEqual("draw_polyline", plan["calls"][0][0])
        output = StringIO()
        with redirect_stdout(output):
            audit(self.store.path, 1, after=cursor, expected=3)
        self.assertIn("首稿通过 2/3，未找到任务单 1", output.getvalue())
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "超过预期"):
            audit(self.store.path, 1, after=cursor, expected=1)

    async def test_same_sheet_details_use_blank_layout_or_registered_template(self):
        self.mock_route('cad_create')
        directory = self.root / "templates"
        directory.mkdir()
        (directory / "test.dwt").write_bytes(b"AC1032test template")
        (directory / "test.cad-template.json").write_text(json.dumps({
            "model_area": [-100, -120, 500, 270],
            "title_block": {"text_slots": {"图名": [80, -40, 440, -15, 6], "工程索引": [80, -50, 440, -41, 6]},
                            "sheet_fields": {"drawing_number": "工程索引"}},
        }, ensure_ascii=False), encoding="utf-8")
        sheet = {"title": "安装布置", "drawing_number": "T-001", "notes": ["原图尺寸供安装核对。" * 24]}
        plan = {"views": [
            {"id": "front", "kind": "front", "origin": [0, 90]},
            {"id": "top", "kind": "top", "origin": [0, 0]},
        ], "features": [
            {"id": "body", "kind": "line", "view": "front", "geometry": {"points": [[0, 0], [380, 40]]}},
            {"id": "bore", "kind": "circle", "view": "top", "geometry": {"center": [40, 30], "radius": 9}},
        ], "annotations": [
            {"id": "length", "kind": "rotated_dimension", "inputs": {"view": "front"},
             "parameters": {"points": [[0, 0], [380, 0], [190, -25]], "rotation": 0}},
        ]}
        self.assertNotIn("title_fields", self.app.Geometry.model_json_schema()["properties"])

        async def submit(mode, template_name, *, manual=False, fields=None):
            async def model(query, instructions, *tools, **kwargs):
                context = json.loads(query)["cad_sheet"]
                self.assertEqual("template" if template_name else "blank", context["mode"])
                self.assertEqual(fields or [], context["registered_title_fields"])
                draft = {**plan, "presentation": {"layout": "manual"}} if manual else plan
                response = await tools[0](plan=draft, sheet=sheet)
                self.assertEqual("planned", response.get("status"), response)
                return "已建单"
            request = self.app.ChatRequest(user_id=self.owner, thread_id=mode, request_id=mode,
                cad_template=template_name, messages=[{"role": "user", "content": "画一张二维图纸"}])
            with patch.object(self.app, "run_react", model):
                return (await self.app.chat(request))["engineeringTask"]["plan"]

        (directory / "frame.dwg").write_bytes(b"AC1032unregistered frame")
        with patch.object(self.app, "TEMPLATE_ROOT", directory), patch.object(self.app, "ability", lambda fn, *_: fn):
            blank = await submit("blank", None)
            with patch("cad_sheet.infer_template_profile", return_value={"model_area": [-100, -120, 500, 270]}):
                framed = await submit("frame", "frame.dwg")
            templated = await submit("template", "test.dwt", fields=["图名", "工程索引"])
            manual = await submit("manual", None, manual=True)
        self.assertEqual({}, blank["geometry"]["title_fields"])
        self.assertTrue(any(args.get("content") == sheet["title"] for _, args in blank["calls"]))
        self.assertEqual({"图名": "安装布置", "工程索引": "T-001"}, templated["geometry"]["title_fields"])
        self.assertFalse(any(args.get("content") == sheet["title"] for _, args in templated["calls"]))
        self.assertEqual({}, framed["geometry"]["title_fields"])
        self.assertTrue(any(args.get("content") == sheet["title"] for _, args in framed["calls"]))
        for compiled in (blank, framed, templated, manual):
            dimension = next(args for name, args in compiled["calls"] if name == "dimension_create")
            self.assertEqual([[0, 90], [380, 90]], dimension["points"][:2])
            if compiled is manual:
                self.assertNotIn("annotation_scale", dimension)
                self.assertEqual([190, 65], dimension["points"][2])
            else:
                self.assertGreater(dimension["annotation_scale"], 1)
            note = next(args for name, args in compiled["calls"] if name == "text_create" and args["layer"] == "TECHNICAL_NOTE")
            self.assertIn("\n", note["content"])
            self.assertEqual(sheet["notes"][0], note["content"].replace("\n", ""))
            x, y = note["insertion_point"]
            if compiled is blank:
                self.assertTrue(y < 21 or (x > 49 and y < 90))
            else:
                self.assertLess(y, 21)

    async def test_source_cells_drive_the_plan_and_limits_and_conflicts_cannot_bind(self):
        self.mock_route('cad_create')
        from base64 import b64encode
        from io import BytesIO
        from openpyxl import Workbook

        raw = BytesIO()
        book = Workbook()
        book.active.title = "出图参数"
        book.active["D8"] = "数值"
        book.active["E8"] = "单位"
        book.active["D9"] = 16
        book.active["D10"] = 12
        book.active["D11"] = 4
        book.active["E11"] = "个"
        book.save(raw)
        attachment = self.app.ChatAttachment(user_id=self.owner, name="参数.xlsx", content_base64=b64encode(raw.getvalue()).decode())
        draft = {"features": [{"id": "bore", "kind": "circle", "geometry": {"center": [50, 30]}}],
                 "operations": [{"id": "diameter", "kind": "hole_diameter_dimension", "inputs": {"feature_refs": ["bore"]}}]}
        reports = [{"id": "bore_d", "label": "孔径", "unit": "mm", "evidence": [{"source_id": 1, "cell": "D9"}]},
                   {"id": "pin_max", "label": "销孔上限", "unit": "mm",
                    "evidence": [{"source_id": 1, "cell": "D10", "qualifier": "maximum"}]}]
        visual = [{"path": "上传/原图.pdf", "location": "第 1 页", "detail": "标注 18", "evidence": "正视图孔引线", "status": "observed"}]

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual(visual, json.loads(query)["visual_observations"])
            create = tools[0]
            wrong_count = {"id": "count", "label": "孔数", "unit": "mm", "evidence": [{"source_id": 1, "cell": "D11"}]}
            rejected = await create(plan=draft, source_parameters=[wrong_count])
            self.assertEqual("invalid_draft", rejected["status"])
            self.assertIn("计数使用 count", rejected["error"])
            if "仅有上限" in query:
                pending = await create(plan=draft, source_parameters=reports,
                                       parameter_bindings={"features.bore.geometry.diameter": "pin_max"})
                self.assertEqual("awaiting_user", pending["status"])
                self.assertEqual("awaiting_user", (await create(plan=draft))["status"])
                return "等待确认"
            conflict = {**reports[0], "evidence": [*reports[0]["evidence"],
                        {"source_id": 2, "locator": "正视图孔引线", "value": 18}]}
            rejected = await create(plan=draft, source_parameters=[conflict],
                                    parameter_bindings={"features.bore.geometry.diameter": "bore_d"})
            self.assertEqual("invalid_draft", rejected["status"])
            agreeing = {**reports[0], "evidence": [*reports[0]["evidence"],
                        {"source_id": 2, "locator": "正视图孔引线", "value": 1.6, "unit": "cm"}]}
            proposed = await create(plan=draft, source_parameters=[agreeing, reports[1], {**wrong_count, "unit": "count"}],
                                    parameter_bindings={"features.bore.geometry.diameter": "bore_d"})
            self.assertEqual("planned", proposed["status"], proposed)
            return "已生成任务单"

        with patch.object(self.app, "DATA", self.root), patch.object(self.app, "ability", lambda fn, *_: fn), \
             patch.object(self.app, "run_react", model), patch.object(self.app, "read_visual_sources", return_value=visual) as read_visual:
            uploaded = await self.app.extract_chat_attachment(attachment)
            request = self.app.ChatRequest(user_id=self.owner, thread_id="sources", request_id="sources",
                attachment_ids=[uploaded["attachmentId"]], workspace={"files": [
                    {"path": "上传/参数.xlsx", "content": uploaded["content"]}]},
                messages=[{"role": "user", "content": "请根据资料生成样件 A 的可编辑二维 AutoCAD DWG 待确认任务单。"}])
            limited = request.model_copy(deep=True, update={"thread_id":"limit", "request_id":"limit"})
            limited.messages[0].content += "仅有上限。"
            response = await self.app.chat(limited)
            group, = response["workflowClarification"]["groups"]
            question, = group["questions"]
            self.assertIn("上限 12 mm", question["prompt"])
            self.assertEqual([], self.store.list(self.owner, "limit"))
            plan = (await self.app.chat(request))["engineeringTask"]["plan"]
        self.assertTrue(read_visual.await_args.kwargs["cad_drawing"])
        self.assertEqual(visual, plan["visualObservations"])
        self.assertEqual([], plan["componentResources"])
        self.assertEqual(8, plan["calls"][0][1]["radius"])
        self.assertEqual(["resolved", "pending", "resolved"], [row["status"] for row in plan["drawingParameters"]])
        self.assertEqual("count", plan["drawingParameters"][2]["unit"])
        self.assertEqual("D9", plan["drawingParameters"][0]["evidence"][0]["cell"])
        self.assertTrue(plan["drawingParameters"][0]["evidence"][0]["sha256"])
        self.assertEqual("diameter_relation", plan["requirements"][0]["kind"])

    async def test_old_confirmed_plan_with_unverifiable_requirement_fails_before_autocad(self):
        from cad_create_workflow import cad_workflow

        def service(_):
            self.fail("An unexecutable requirement must fail before acquiring AutoCAD.")

        with self.assertRaisesRegex(HTTPException, "必验规则尚无自动检查.*verify_configuration") as error:
            await cad_workflow(service, None, self.root, [], "毫米", 4, None,
                requirements=[{"id": "verify_configuration", "kind": "deferred", "severity": "error"}])
        self.assertEqual(422, error.exception.status_code)

    async def test_workbook_requirements_survive_planning_and_check_native_geometry(self):
        self.mock_route('cad_create')
        from base64 import b64encode
        from copy import deepcopy
        from io import BytesIO
        from openpyxl import Workbook
        from cad_create_workflow import cad_workflow
        from cad_geometry_checks import compiled_geometry

        raw = BytesIO()
        book = Workbook()
        book.active.title = "CAD 验收"
        book.active.append(["要求类型", "视图 ID", "对象 ID", "图元类型", "起点", "终点", "方向", "数值", "单位", "名称"])
        book.active.append(["线性尺寸", "left", "wheelbase", None, "front_wheel:center", "rear_wheel:center",
                            "x", 2682, "mm", "轴距"])
        book.active.append(["必画图元", "rear", "rear_lamp", "polyline", None, None, None, None, None, "尾灯"])
        book.active.append(["线性尺寸", "rear", "clearance", None, "datum:start", "rear_lamp:vertex.0",
                            "y", 12, "cm", "距基准高度"])
        book.save(raw)
        attachment = self.app.ChatAttachment(user_id=self.owner, name="验收.xlsx", content_base64=b64encode(raw.getvalue()).decode())
        draft = {
            "views": [{"id": "left", "kind": "left", "origin": [100, 500]},
                      {"id": "rear", "kind": "rear", "origin": [600, 0]}],
            "features": [
                {"id": "front_wheel", "kind": "circle", "view": "left", "geometry": {"center": [879, 300], "radius": 300}},
                {"id": "rear_wheel", "kind": "circle", "view": "left", "geometry": {"center": [3561, 300], "radius": 300}},
                {"id": "datum", "kind": "line", "view": "rear", "geometry": {"points": [[0, 0], [20, 0]]}},
                {"id": "rear_lamp", "kind": "polyline", "view": "rear",
                 "geometry": {"points": [[0, 120], [0, 125], [5, 128]]}},
            ],
            "requirements": [{"id": "front_size", "kind": "circle", "target": "front_wheel",
                              "expected": {"center": [879, 300], "diameter": 600}}],
            "annotations": [
                {"id": "wheelbase", "kind": "rotated_dimension", "inputs": {"view": "left"},
                 "parameters": {"rotation": 0, "points": [[879, 300], [3561, 300], [2000, -50]]}},
                {"id": "front_x", "kind": "hole_location_dimension",
                 "inputs": {"view": "left", "feature_refs": ["front_wheel"], "datum": [0, 0]},
                 "parameters": {"axis": "x", "position": [400, -100]}},
                {"id": "clearance", "kind": "anchored_dimension",
                 "inputs": {"view": "rear", "anchors": ["datum:start", "rear_lamp:vertex.0"]},
                 "parameters": {"axis": "y", "position": [-20, 60]}},
            ],
        }

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual(3, len(json.loads(query)["source_drawing_acceptance"]))
            create = next(tool for tool in tools if tool.__name__ == "create_drawing")
            shifted = deepcopy(draft)
            shifted["annotations"][0]["parameters"]["points"] = [[879, 330], [3561, 330], [2000, -50]]
            rejected = await create(plan=shifted)
            self.assertEqual("invalid_draft", rejected["status"])
            self.assertIn("CAD 验收!H2", rejected["error"])
            self.assertIn("测量点没有落在", rejected["error"])
            missing = deepcopy(draft)
            missing["features"].pop()
            missing["annotations"].pop()
            rejected = await create(plan=missing)
            self.assertEqual("invalid_draft", rejected["status"])
            self.assertIn("CAD 验收!A3 · 尾灯 视图 rear 缺少对象 rear_lamp", rejected["error"])
            submitted = await create(plan=draft)
            self.assertEqual("planned", submitted["status"], submitted)
            return "已提交"

        with (
            patch.object(self.app, "DATA", self.root),
            patch.object(self.app, "ability", lambda fn, *_: fn),
            patch.object(self.app, "run_react", model),
        ):
            uploaded = await self.app.extract_chat_attachment(attachment)
            request = self.app.ChatRequest(user_id=self.owner, thread_id="source-audit", request_id="source-audit",
                attachment_ids=[uploaded["attachmentId"]], messages=[{"role": "user", "content": "按附件画二维图纸"}])
            plan = (await self.app.chat(request))["engineeringTask"]["plan"]

        rules = plan["requirements"]
        self.assertEqual(3, sum(bool(rule.get("source_sha256")) for rule in rules))
        self.assertEqual(120, rules[-1]["expected"]["value"])
        facts = compiled_geometry(plan["calls"], plan["callOutputs"])
        self.assertEqual([[600, 0], [600, 120]], facts["clearance"]["witnesses"])

        catalog, layers = {}, set()

        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, /, **args):
            if name == "drawing_new":
                return {"name": "draft"}
            if name == "drawing_lineweights_apply":
                return {"layers": args["layers"]}
            if name == "drawing_save":
                Path(args["new_path"]).write_bytes(b"AC1032test")
                return {"name": "saved"}
            if name == "system_variable":
                return {"value": 4}
            if name == "layer_create":
                layers.add(args["name"])
            if name == "layer_list":
                return {"layers": [{"name": layer} for layer in layers]}
            if name == "drawing_entity_catalog":
                return {"entities": list(catalog.values())}
            if name == "entity_inspect":
                return catalog[args["handle"]]
            if name in ("draw_circle", "draw_line", "draw_polyline", "dimension_create", "text_create"):
                handle = f"{len(catalog) + 1:X}"
                catalog[handle] = {"handle": handle, "type": name, "layer": args.get("layer")}
                return catalog[handle]
            return {}

        async def draw(change=None):
            catalog.clear()
            layers.clear()

            async def read_geometry(path, handles):
                self.assertTrue(path.is_file())
                readback = deepcopy(facts)
                if change == "shifted":
                    readback["wheelbase"]["witnesses"] = [[979, 830], [3661, 830]]
                elif change == "wrong_radius":
                    readback["front_wheel"]["radius"] -= 1
                elif change == "wrong_datum":
                    readback["front_x"]["witnesses"][0] = [100, 501]
                elif change == "missing":
                    del readback["rear_lamp"]
                return {handle: readback[output] for handle, output in zip(catalog, plan["callOutputs"])
                        if handle in handles and output in readback}

            with patch("cad_create_workflow.read_saved_geometry", read_geometry):
                return await cad_workflow(service, tool, self.root, plan["calls"], "毫米", 4, None,
                    call_outputs=plan["callOutputs"], call_views=plan["callViews"], requirements=rules)

        self.assertTrue((await draw())["verified"])
        with self.assertRaisesRegex(HTTPException, "front_size.*直径 598"):
            await draw("wrong_radius")
        with self.assertRaisesRegex(HTTPException, "location:front_x.*测量点没有落在"):
            await draw("wrong_datum")
        with self.assertRaisesRegex(HTTPException, r"CAD 验收!H2.*测量点没有落在"):
            await draw("shifted")
        # The workbook presence rule also checks geometry that wasn't used by a dimension.
        rules[:] = [rule for rule in rules if rule.get("target") != "clearance"]
        with self.assertRaisesRegex(HTTPException, r"CAD 验收!A3.*缺少 rear_lamp"):
            await draw("missing")

    async def test_clarification_exposes_visual_limit_notice_alongside_text_sources(self):
        self.mock_route('cad_create')
        notice = "本轮附件图像识读被模型通道限流（HTTP 429）。"

        async def model(query, instructions, *tools, **kwargs):
            clarify = next(tool for tool in tools if tool.__name__ == "clarify_workflows")
            await clarify(groups=[{"family": "cad", "questions": [
                {"label": "来源图", "prompt": "请提供用于确认轮廓的原图。"}
            ]}])
            return "请补充原图。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="limited-image",
                                    attachment_ids=[uuid4()], workspace={"files": [
                                        {"path": "上传/规格.xlsx", "content": "[规格]\nC4=孔径 | E4=16"}
                                    ]}, messages=[{"role": "user", "content": "画一个轴承座"}])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "load_visuals", return_value=([{"location": "第 1 页"}], [])), \
             patch.object(self.app, "read_visual_sources", side_effect=HTTPException(429, notice)):
            result = await self.app.chat(body)
        self.assertEqual([notice], result["workflowClarification"]["notices"])
        self.assertEqual("cad", result["workflowClarification"]["groups"][0]["family"])

    async def test_v2_plan_is_saved_for_confirmation_and_execution(self):
        self.mock_route('cad_create')
        v2 = {
            'plan_version': 2,
            'unit': 'mm',
            'coordinate_system': {'model': 'world', 'sheet': 'paper'},
            'features': [{'id': 'bore', 'kind': 'circle', 'geometry': {
                'center': [10, 20], 'radius': 16,
            }}],
            'operations': [{'id': 'axis', 'kind': 'centerline',
                            'inputs': {'feature_refs': ['bore']}}],
            'requirements': [{'id': 'bore_exists', 'kind': 'entity_exists',
                              'entity_type': 'CIRCLE', 'minimum': 1}],
        }

        async def model(query, instructions, *tools, **kwargs):
            await tools[0](plan=v2)
            return 'planned'

        body = self.app.ChatRequest(user_id=self.owner, thread_id='V2', request_id='v2',
                                    messages=[{'role': 'user', 'content': 'Create a 2D drawing.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            result = await self.app.chat(body)

        task = result['engineeringTask']
        self.assertEqual('awaiting_confirmation', task['status'])
        self.assertEqual('world', task['plan']['planV2']['coordinate_system']['model'])
        self.assertEqual('paper', task['plan']['planV2']['coordinate_system']['sheet'])
        self.assertEqual(['bore', 'axis.bore.x', 'axis.bore.y'], task['plan']['callOutputs'])
        self.assertEqual('CIRCLE', task['plan']['requirements'][0]['expected']['entity_type'])

    async def test_user_acceptance_rejects_an_incomplete_plan_before_confirmation(self):
        self.mock_route('cad_create')
        from copy import deepcopy

        base = {
            'views': [{'id': 'front', 'kind': 'front', 'origin': [0, 0]},
                      {'id': 'top', 'kind': 'top', 'parent_view': 'front', 'origin': [0, 80]}],
            'features': [
                {'id': 'plate', 'kind': 'rectangular_plate', 'view': 'front', 'geometry': {'width': 100, 'height': 60}},
                {'id': 'bores', 'kind': 'hole_pattern', 'view': 'front',
                 'geometry': {'diameter': 6, 'centers': [[10, 10], [30, 10], [50, 10]]}},
                {'id': 'slots', 'kind': 'slot_pattern', 'view': 'front',
                 'geometry': {'width': 10, 'height': 6, 'origins': [[15, 30], [35, 30]]}},
            ],
            'operations': [
                {'id': 'edge', 'kind': 'plate_edge_view', 'inputs': {'view': 'top', 'outline': 'plate'},
                 'parameters': {'thickness': 8}},
                {'id': 'axis', 'kind': 'centerline', 'inputs': {'view': 'front', 'feature_refs': ['bores_1']}},
            ],
            'requirements': [{'id': 'model_slot_check', 'kind': 'entity_exists', 'view': 'front',
                              'expected': {'entity_type': 'Polyline', 'minimum': 2}}],
        }
        requirement = '验收：正视图 3 个圆孔、正视图 4 个矩形槽、正视图 2 条中心线；俯视图。'

        async def submit(raw, request_id, expected_status, history=(), current=requirement):
            async def model(query, instructions, *tools, **kwargs):
                result = await tools[0](plan=raw)
                if expected_status == 'rejected':
                    self.assertEqual('count_mismatch', result['coverage'][1]['status'])
                    self.assertEqual(2, result['coverage'][1]['planned'])
                else:
                    self.assertEqual('planned', result['status'])
                return '计划已生成。'

            body = self.app.ChatRequest(user_id=self.owner, thread_id='COVERAGE', request_id=request_id,
                                        messages=[*history, {'role': 'user', 'content': current}])
            with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
                return await self.app.chat(body)

        rejected = await submit(base, 'incomplete', 'rejected')
        self.assertIn('「正视图 4 个矩形槽」要求 4 项，任务单实际规划 2 项', rejected['text'])
        self.assertNotIn('engineeringTask', rejected)
        self.assertEqual([], self.store.list(self.owner, 'COVERAGE'))

        complete = deepcopy(base)
        complete['features'][2]['geometry']['origins'].extend([[55, 30], [75, 30]])
        response = await submit(complete, 'complete', 'ready', history=[{'role': 'user', 'content': '验收：99 个矩形槽'}])
        submitted = response['engineeringTask']['plan']
        self.assertEqual([3, 4, 2, 1], [row['planned'] for row in submitted['coverage']])
        self.assertEqual('rectangular_slot', submitted['drawingCriteria'][1]['kind'])
        trace = submitted["requestTrace"]
        self.assertEqual([requirement], trace["messages"])
        self.assertEqual(["slots_1", "slots_2", "slots_3", "slots_4"], trace["links"][1]["outputs"])
        self.assertEqual([], trace["review"])
        slot_rule = next(row for row in submitted['requirements'] if row['id'] == 'request_coverage_2')
        self.assertEqual('request_coverage', slot_rule['kind'])
        self.assertEqual(['slots_1', 'slots_2', 'slots_3', 'slots_4'], [group[0]['output'] for group in slot_rule['expected']['groups']])

        followup = await submit(base, 'clarification', 'rejected', history=[
            {'role': 'user', 'content': requirement}, {'role': 'assistant', 'content': '请先确认以下事项。\n板厚？'},
        ], current='新建图纸确认\n板厚（板厚是多少？）：8 mm')
        self.assertIn('「正视图 4 个矩形槽」要求 4 项，任务单实际规划 2 项', followup['text'])

    async def test_original_request_rejects_a_self_consistent_but_incomplete_circle_plan(self):
        self.mock_route('cad_create')
        from copy import deepcopy
        draft = {"unit": "mm", "views": [{"id": "front", "kind": "front"}],
                 "features": [{"id": f"c{n}", "view": "front", "kind": "circle",
                               "geometry": {"center": [20, 30], "radius": n/2}} for n in (16, 24, 38)],
                 "annotations": [{"id": f"d{n}", "kind": "hole_diameter_dimension",
                                  "inputs": {"feature_refs": [f"c{n}"]}} for n in (16, 24, 38)]}
        async def model(query, instructions, *tools, **kwargs):
            partial = deepcopy(draft)
            partial["features"].pop()
            partial["annotations"].pop()
            rejected = await tools[0](plan=partial)
            self.assertEqual("invalid_draft", rejected["status"])
            self.assertIn("缺少 Ø38", rejected["coverage"][0]["planned"])
            complete = await tools[0](plan=draft)
            self.assertEqual("planned", complete["status"])
            return "已重新核对。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="circle-coverage", request_id="rings",
            messages=[{"role": "user", "content": "绘制 AutoCAD 图。以 (20,30) 为共同圆心，画直径 16、24、38 的三个同心圆。每个圆标一个原生直径尺寸。"}])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        submitted = response["engineeringTask"]["plan"]
        geometry, = [rule["expected"]["geometry"] for rule in submitted["requirements"]
                     if rule["kind"] == "request_coverage"]
        self.assertEqual(6, len(geometry["outputs"]))
        self.assertEqual(set(geometry["outputs"].values()), set(submitted["requestTrace"]["links"][0]["outputs"]))
        self.assertTrue(geometry["dimensioned"])

    async def test_compact_plate_plan_expands_cutouts_patterns_and_axes(self):
        self.mock_route('cad_create')
        outer_notches = [
            {'edge': 'bottom', 'start': 120, 'width': 24, 'depth': 16},
            {'edge': 'top', 'start': 160, 'width': 28, 'depth': 16},
            *[{'edge': edge, 'start': start, 'width': 20, 'depth': 20}
              for edge in ('left', 'right') for start in (52, 128)],
        ]
        plan = {'plan_version': 2, 'unit': 'mm', 'features': [
            {'id': 'plate', 'kind': 'notched_plate',
             'geometry': {'width': 320, 'height': 200, 'notches': outer_notches}},
            {'id': 'mounting', 'kind': 'hole_pattern',
             'geometry': {'diameter': 12, 'grid': {'x': [40, 88, 136, 184, 232, 280], 'y': [30, 170]}}},
            {'id': 'small', 'kind': 'hole_pattern',
             'geometry': {'diameter': 8, 'grid': {'x': [65, 125, 195, 255], 'y': [83, 117]}}},
            {'id': 'slots', 'kind': 'slot_pattern',
             'geometry': {'width': 28, 'height': 10, 'grid': {'x': [52, 116, 180, 244], 'y': [55, 133]}}},
        ], 'operations': [
            {'id': 'axes', 'kind': 'centerline', 'inputs': {'feature_refs': ['mounting']},
             'parameters': {'extension': 1.5, 'layer': 'CENTER'}},
        ]}

        async def model(query, instructions, *tools, **kwargs):
            result = await tools[0](plan=plan)
            self.assertEqual('planned', result["status"])
            return 'planned'

        body = self.app.ChatRequest(user_id=self.owner, thread_id='PATTERNS', request_id='compact',
                                    messages=[{'role': 'user', 'content': 'Create a 2D plate.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            response = await self.app.chat(body)
        task = response['engineeringTask']['plan']
        calls = task['calls']

        self.assertEqual(53, len(calls))
        self.assertEqual([[0, 0], [120, 0], [120, 16], [144, 16], [144, 0],
                          [320, 0], [320, 52], [300, 52], [300, 72], [320, 72],
                          [320, 128], [300, 128], [300, 148], [320, 148], [320, 200],
                          [188, 200], [188, 184], [160, 184], [160, 200], [0, 200],
                          [0, 148], [20, 148], [20, 128], [0, 128], [0, 72], [20, 72],
                          [20, 52], [0, 52]], calls[0][1]['vertices'])
        self.assertEqual(20, sum(name == 'draw_circle' for name, _ in calls))
        self.assertEqual(9, sum(name == 'draw_polyline' and args['closed'] for name, args in calls))
        self.assertEqual(24, sum(name == 'draw_line' and args['layer'] == 'CENTER' for name, args in calls))
        self.assertEqual([[244, 133], [272, 133], [272, 143], [244, 143]],
                         calls[task['callOutputs'].index('slots_8')][1]['vertices'])
        self.assertEqual({'start': [31, 30], 'end': [49, 30], 'layer': 'CENTER'},
                         calls[task['callOutputs'].index('axes.mounting_1.x')][1])

    async def test_iteration_limit_returns_a_task_if_already_created(self):
        self.mock_route('cad_create')
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[{'kind': 'circle', 'points': [[0, 0]], 'radius': 10}])
            raise self.app.ReActIterationLimit()

        body = self.app.ChatRequest(user_id=self.owner, thread_id='LIMIT', request_id='created',
                                    messages=[{'role': 'user', 'content': 'Create a circle.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            response = await self.app.chat(body)
        self.assertEqual('awaiting_confirmation', response['engineeringTask']['status'])
        self.assertNotIn('cadId', response)

    async def test_fresh_drawing_request_cannot_return_a_previous_preview_as_its_result(self):
        self.mock_route('cad_create')
        old_id = uuid4()
        responses = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertTrue(context["cad_creation_requested"])
            self.assertNotIn("active_dwg", context)
            self.assertNotIn("engineering_artifacts", context)
            responses.append(context.get("plan_only_workflow"))
            if len(responses) == 2:
                draw = next(tool for tool in tools if tool.__name__ == "create_drawing")
                await draw(entities=[{"kind": "circle", "points": [[0, 0]], "radius": 10}], output_title="新样图")
            return "汽车模型已绘制完成，正在显示昨天的 DWG。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="another-car",
            active_dwg=str(old_id), messages=[
                {"role": "assistant", "content": "昨天已生成汽车模型", "cad_id": old_id},
                {"role": "user", "content": "帮我画一个汽车模型，尺寸样子你定，我只看结果"},
            ])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        self.assertEqual([None, "AutoCAD 二维图纸"], responses)
        self.assertEqual("create", response["engineeringTask"]["kind"])
        self.assertEqual("awaiting_confirmation", response["engineeringTask"]["status"])
        self.assertEqual("新样图", response["engineeringTask"]["plan"]["outputTitle"])
        self.assertNotIn("cadId", response)

    async def test_fresh_drawing_recovers_plan_error_if_model_turn_fails_after_tool_rejection(self):
        self.mock_route('cad_create')
        attempts = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            names = {tool.name for tool in tools}
            self.assertTrue(names.isdisjoint({"modify_drawing", "create_wps_document", "plan_solidworks_operations"}))
            draw = next(tool.func for tool in tools if tool.name == "create_drawing")
            attempts.append(context.get("last_cad_planning_error"))
            if len(attempts) == 1:
                rejected = await draw(entities=[])
                self.assertIn("至少需要一个几何实体", rejected["error"])
                raise HTTPException(502, "模型未能完成请求。")
            await draw(entities=[{"kind": "circle", "points": [[0, 0]], "radius": 10}])
            return "已规划"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="attached-cad-recovery",
            messages=[{"role": "user", "content": (
                "请根据上传的 NSK 图纸和 Excel 参数表，生成一份可编辑的二维 AutoCAD DWG 任务单。"
                "区分原图的长圆槽和定位销孔。"
            )}])
        with patch.object(self.app, "run_react", model):
            result = await self.app.invoke_request(body, self.app.chat)
        self.assertIsNone(attempts[0])
        self.assertIn("至少需要一个几何实体", attempts[1])
        task = self.store.get(self.owner, result["engineeringTask"]["id"])
        self.assertEqual("awaiting_confirmation", task["status"])
        planning = task["activityRuns"]["planning"]
        self.assertEqual("done", planning["status"])
        rejected, accepted = planning["events"]
        self.assertEqual("rejected", rejected["status"])
        self.assertEqual(attempts[1], rejected["detail"])
        self.assertEqual("done", accepted["status"])

    async def test_fallback_repairs_a_cad_draft_by_id_without_resending_the_plan(self):
        self.mock_route('cad_create')
        attempts = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            names = {tool.name: tool.func for tool in tools}
            self.assertTrue(context["cad_creation_requested"])
            attempts.append(context.get("draft_revision"))
            if attempts == [None]:
                result = await names["create_drawing"](
                    output_title="验收草稿", plan={"features": [
                        {"id": "outer", "kind": "rectangle",
                         "geometry": {"origin": [0, 0], "width": 100, "height": 40}},
                        {"id": "hole", "kind": "circle", "geometry": {"center": [50, 20], "radius": 5}},
                    ], "requirements": [
                        {"id": "width", "kind": "feature_dimension", "target": "outer",
                         "expected": {"axis": "x", "value": 90}},
                        {"id": "hole_size", "kind": "feature_diameter", "target": "hole",
                         "expected": {"value": 10}},
                    ]},
                )
                self.assertEqual(1, result["draft_revision"])
                self.assertIn("实测 100", result["error"])
                return "需要修订"
            self.assertEqual(1, context["draft_revision"])
            current = await names["read_drawing_draft"](ids=["width"])
            self.assertEqual(90, current["objects"][0]["object"]["expected"]["value"])
            change = {"section": "requirements", "id": "width", "values": {"expected": {"value": 100}}}
            stale = await names["patch_drawing_draft"](revision=2, changes=[change])
            self.assertIn("草稿版本", stale["error"])
            accepted = await names["patch_drawing_draft"](revision=1, changes=[change])
            self.assertEqual("planned", accepted["status"])
            return "已规划"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="patch-invalid-cad-draft",
                                    messages=[{"role": "user", "content": "设计一块盖板，输出一份可编辑的二维 AutoCAD DWG。确认后生成可编辑 DWG。"}])
        with patch.object(self.app, "run_react", model):
            response = await self.app.invoke_request(body, self.app.chat)
        self.assertEqual([None, 1], attempts)
        task = response["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertEqual(["outer", "hole"], [feature["id"] for feature in task["plan"]["planV2"]["features"]])
        self.assertEqual(["width", "hole_size"], [rule["id"] for rule in task["plan"]["planV2"]["requirements"]])

    async def test_attachment_based_cad_scheme_recovers_without_repeating_catalog_searches(self):
        self.mock_route('cad_create')
        attempts = []

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertTrue(context["cad_creation_requested"])
            by_name = {tool.name: tool.func for tool in tools}
            attempts.append(context.get("plan_only_workflow"))
            if len(attempts) == 1:
                result = await by_name["search_components"](queries=[{"query": "门"}, {"query": "门"}])
                self.assertEqual([0, 0], [row["total"] for row in result["results"]])
                raise self.app.ReActIterationLimit()
            self.assertNotIn("search_components", by_name)
            self.assertEqual(0, context["component_search_results"][0]["total"])
            await by_name["create_drawing"](entities=[{"kind": "circle", "points": [[0, 0]], "radius": 10}])
            return "已规划"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="attached-scheme-recovery",
            messages=[{"role": "user", "content": "根据附件构件表，设计一套住宅，出一套可编辑的二维 AutoCAD 建筑方案。"}])
        search = AsyncMock(return_value={"components": [], "total": 0, "warnings": []})
        with patch.object(self.app, "components", search), patch.object(self.app, "run_react", model):
            result = await self.app.invoke_request(body, self.app.chat)
        search.assert_awaited_once()
        self.assertEqual([None, "AutoCAD 二维图纸"], attempts)
        self.assertEqual("awaiting_confirmation", result["engineeringTask"]["status"])

    def test_explicit_edit_keeps_modify_workflow_with_new_output(self):
        from workflow_intent import standalone_cad_creation

        self.assertFalse(standalone_cad_creation("修改当前图纸上的定位孔，生成一份新的 DWG。", False))
        self.assertFalse(standalone_cad_creation("在原图基础上补圆角，生成一份 DWG。", False))
        self.assertFalse(standalone_cad_creation("在原图上补画安装示意，优先用组件库的标准件。", False))

    async def test_legacy_drawing_geometry_edits_are_submitted_as_one_confirmation(self):
        self.mock_route('cad_edit')
        source = self.root / 'layout.dwg'
        source.write_bytes(b'AC1032original')
        target_rows = [
            {'handle': 'A', 'type': 'AcDbLine', 'start': [0, 0, 0], 'end': [0, 30, 0]},
            {'handle': 'B', 'type': 'AcDbPolyline', 'vertices': [[30, 0], [0, 30]], 'bulges': [0.414], 'closed': False},
            {'handle': 'C', 'type': 'AcDbRotatedDimension', 'witnesses': [[0, 0], [30, 0]], 'measurement': 30.0,
             'dimension_point': [30, -6], 'rotation_angle': 0, 'plane_z': 0, 'text_override': ''},
        ]

        async def inspect(_service, _tool, _root, path, query):
            self.assertEqual(source, path)
            self.assertEqual(query.handles, ['A', 'B', 'C'])
            return {'entities': target_rows, 'next_offset': None, 'unit_code': 4}, 'source-digest'

        async def model(_query, _instructions, *tools, **_kwargs):
            calls = {fn.__name__: fn for fn in tools}
            await calls['inspect_drawing'](source=source.name, handles=['A', 'B', 'C'])
            result = await calls['modify_drawing'](source=source.name, edits=[
                {'handle': 'A', 'operation': 'line_endpoints', 'end': [0, 45]},
                {'handle': 'B', 'operation': 'polyline_vertices',
                 'changes': [{'index': 0, 'point': [45, 0]}, {'index': 1, 'point': [0, 45]}]},
                {'handle': 'C', 'operation': 'dimension_witnesses', 'second': [45, 0]},
            ])
            self.assertEqual('planned', result['status'])
            return '已提交任务单'

        body = self.app.ChatRequest(user_id=self.owner, thread_id='A', request_id='legacy-geometry',
            workspace_path=str(self.root), active_dwg=source.name,
            messages=[{'role': 'user', 'content': '把当前 DWG 的开口调整到 45 mm，同步修改相关尺寸，先给任务单。'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model), \
                patch.object(self.app, 'inspect_cad', inspect):
            response = await self.app.chat(body)
        task = response['engineeringTask']
        self.assertEqual(('modify', 'awaiting_confirmation'), (task['kind'], task['status']))
        self.assertTrue(task['plan']['geometryEditGroup'])
        self.assertEqual([45, -6], task['plan']['rows'][-1]['after']['dimension_point'])
        self.assertEqual(45, task['plan']['rows'][-1]['after']['measurement'])
        with self.assertRaisesRegex(HTTPException, '整体复核'):
            await self.runtime.change_scope(task, self.runtime.TaskRequest(user_id=str(self.owner),
                thread_id='A', task_id=task['id'], action='scope', handles=['A']))
        self.assertEqual(source.read_bytes(), b'AC1032original')

    async def test_separate_catalog_assembly_uses_source_plan_and_rejects_circle_only_draft(self):
        self.mock_route("cad_create", catalog_assembly=True)
        original_id, modification_id = str(uuid4()), str(uuid4())
        original_plan = {"unit": "mm", "views": [{"id": "face", "kind": "front"}], "features": [
            {"id": "plate", "kind": "polyline", "view": "face", "geometry": {"points": [[0, 0], [60, 0], [60, 45], [0, 45]], "closed": True}},
            {"id": "mount", "kind": "hole", "view": "face", "geometry": {"center": [20, 20], "radius": 5}}],
            "hole_patterns": [{"id": "fasteners", "outline": "plate", "holes": ["mount"], "count": 1}]}
        previous = [
            {"kind": "modify", "status": "completed", "result": {"cadId": modification_id},
             "plan": {"source": original_id}},
            {"kind": "create", "status": "completed", "result": {"cadId": original_id},
             "plan": {"outputTitle": "盖板零件图", "planV2": original_plan}},
        ]
        component_id = "a" * 24

        async def catalog(body, sink, **kwargs):
            sink[component_id] = {"component_id": component_id, "name": "六角头紧固件"}
            return {"total": 1, "components": [sink[component_id]]}

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertEqual(original_id, context["assembly_reference"]["cadId"])
            self.assertNotIn("plan", context["assembly_reference"])
            self.assertEqual([{"id": "fasteners", "count": 1}], context["assembly_reference"]["mounting_patterns"])
            tool = {fn.__name__: fn for fn in tools}
            self.assertIn("create_catalog_assembly", tool)
            self.assertNotIn("modify_drawing", tool)
            rejected = await tool["create_drawing"](plan=original_plan)
            self.assertIn("缺少从组件库检索并插入的真实图块", rejected["error"])
            await tool["search_components"]("六角头")
            accepted = await tool["create_catalog_assembly"]("fasteners", component_id, 11)
            self.assertEqual("planned", accepted["status"])
            return "已提交安装示意任务单"

        request = self.app.ChatRequest(user_id=self.owner, thread_id="ASSEMBLY", request_id="add-hardware",
            active_dwg=modification_id, messages=[{"role": "user", "content":
                "给一张装上螺栓的安装示意，优先选组件库里有的规格，并同步确定安装孔径。"}])
        with patch.object(self.store, "list", return_value=previous), patch.object(self.app, "components", catalog), \
                patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            task = (await self.app.chat(request))["engineeringTask"]
        self.assertEqual("create", task["kind"])
        self.assertEqual(original_id, task["plan"]["assemblySource"]["cadId"])
        self.assertEqual([5.5], [args["radius"] for name, args in task["plan"]["calls"] if name == "draw_circle"])
        self.assertEqual([[20, 20]], [args["position"] for name, args in task["plan"]["calls"] if name == "component_insert"])
        self.assertEqual(5, original_plan["features"][1]["geometry"]["radius"])

    async def test_engineering_drawing_cannot_drop_all_dimensions_after_a_rejection(self):
        self.mock_route("cad_create", require_dimensions=True)
        draft = {"features": [{"id": "base", "kind": "polyline", "geometry": {
            "points": [[0, 0], [100, 0], [100, 40], [0, 40]], "closed": True}}]}

        async def model(query, instructions, *tools, **kwargs):
            create = next(tool for tool in tools if tool.__name__ == "create_drawing")
            rejected = await create(plan=draft)
            self.assertIn("工程图缺少原生尺寸标注", rejected["error"])
            accepted = await create(plan={**draft, "operations": [{"id": "width", "kind": "anchored_dimension",
                "inputs": {"anchors": ["base:vertex.0", "base:vertex.1"]}}]})
            self.assertEqual("planned", accepted["status"])
            return "已提交任务单"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="CAD-SIZE", request_id="plate",
                                    messages=[{"role": "user", "content": "画一张底板的二维 CAD 工程图。"}])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            result = await self.app.chat(body)
        self.assertEqual("awaiting_confirmation", result["engineeringTask"]["status"])

    async def test_iteration_limit_reports_last_plan_rejection(self):
        self.mock_route('cad_create')
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[])
            raise self.app.ReActIterationLimit()

        body = self.app.ChatRequest(user_id=self.owner, thread_id='LIMIT', request_id='rejected',
                                    messages=[{'role': 'user', 'content': 'Create a circle.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            with self.assertRaises(HTTPException) as error:
                await self.app.chat(body)
        self.assertEqual(422, error.exception.status_code)
        self.assertIn("至少需要一个几何实体", error.exception.detail)
        self.assertEqual([], self.store.list(self.owner, 'LIMIT'))

    async def test_search_budget_keeps_sources_and_repairs_a_rejected_v2_plan(self):
        self.mock_route('cad_create')
        hits = [{"title": "Public source", "url": "https://help.autodesk.com/example", "host": "help.autodesk.com",
                 "date": None, "summary": "Public information", "official": True}]
        lookup = AsyncMock(return_value={"hits": hits})
        attempts = []
        geometry = {"points": [[0, 0], [60, 0], [30, 40]], "closed": True, "bulges": [0, 0, 0, 0.5]}
        plan = {"plan_version": 2, "unit": "mm", "features": [{"id": "outline", "kind": "profile", "geometry": geometry}]}

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            available = {tool.__name__: tool for tool in tools}
            submit = available["create_drawing"]
            attempts.append(context)
            if "rejected_drawing" not in context:
                search = available["search_online"]
                queries = ["Drawing Units", "drawing  units", *(f"query {index}" for index in range(2, 12))]
                results = await asyncio.gather(*(search(q) for q in queries))
                self.assertEqual({"hits": hits}, results[1])
                self.assertEqual({"hits": hits}, results[-2])
                self.assertEqual("skipped", results[-1]["status"])
                self.assertIn("10 次", results[-1]["message"])
                rejected = await submit(plan=plan)
                self.assertIn("需要 3 项 bulges", rejected["error"])
                return "计划生成失败"
            self.assertNotIn("search_online", available)
            self.assertEqual(hits, context["web_search_results"])
            candidate = context["rejected_drawing"]["candidate"]
            candidate["plan"]["features"][0]["geometry"]["bulges"] = [0, 0, 0]
            self.assertEqual({"status": "planned"}, await submit(**candidate))
            return "已修正"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="repair-cad", web_search=True, workspace_path=str(self.root),
                                    messages=[{"role": "user", "content": "查资料并绘制二维图纸"}])
        with (patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", model), patch.object(self.app, "search_web", lookup)):
            response = await self.app.chat(body)
        self.assertEqual(10, lookup.await_count)
        self.assertEqual(2, len(attempts))
        self.assertEqual("awaiting_confirmation", response["engineeringTask"]["status"])
        self.assertIsNone(response["webWarning"])

    async def test_create_workflow_draws_confirmed_stages_in_order(self):
        from cad_create_workflow import cad_workflow
        operations = []

        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, /, **args):
            operations.append(name)
            if name == 'drawing_new':
                return {'name': 'draft'}
            if name == 'drawing_lineweights_apply':
                self.assertEqual({'0': 35}, args['layers'])
                return {'layers': args['layers']}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'system_variable':
                return {'value': 4}
            return {'handle': str(len(operations))}

        result = await cad_workflow(service, tool, self.root,
            [('draw_polyline', {}), ('draw_circle', {}), ('draw_circle', {})],
            '毫米', 4, None, stages=[{'title': '主体', 'entity_count': 1}, {'title': '孔位', 'entity_count': 2}])
        self.assertEqual(3, result['entities'])
        self.assertEqual(['draw_polyline', 'draw_circle', 'draw_circle', 'drawing_save'],
                         [name for name in operations if name.startswith('draw_') or name == 'drawing_save'])

    async def test_create_workflow_filters_entity_requirements_by_view(self):
        from cad_create_workflow import cad_workflow

        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, /, **args):
            if name == 'drawing_new':
                return {'name': 'draft'}
            if name == 'drawing_lineweights_apply':
                return {'layers': args['layers']}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'drawing_entity_catalog':
                return {'entities': [
                    {'handle': 'A', 'type': 'AcDbCircle', 'layer': '0'},
                    {'handle': 'B', 'type': 'AcDbCircle', 'layer': '0'},
                ]}
            if name == 'system_variable':
                return {'value': 4}
            if name == 'layer_list':
                return {'layers': []}
            if name == 'draw_circle':
                return {'handle': 'A'}
            return {}

        with self.assertRaises(HTTPException) as error:
            await cad_workflow(
                service, tool, self.root, [('draw_circle', {'center': [0, 0], 'radius': 5})],
                '毫米', 4, None, call_outputs=['front_bore'], call_views=['front'],
                requirements=[{'id': 'two_front_circles', 'kind': 'entity_exists', 'view': 'front',
                               'expected': {'entity_type': 'CIRCLE', 'minimum': 2}}],
            )

        self.assertEqual(502, error.exception.status_code)

    async def test_plate_section_fills_generated_boundaries_and_checks_saved_hatches(self):
        from cad_coverage import check_drawing_coverage, drawing_criteria
        from cad_create_workflow import cad_workflow
        from cad_plan import normalize_plan

        plan, compiled = normalize_plan(None, {
            'views': [
                {'id': 'front', 'kind': 'front', 'origin': [0, 0]},
                {'id': 'top', 'kind': 'top', 'parent_view': 'front', 'origin': [0, 100]},
                {'id': 'cut.aa', 'kind': 'section', 'parent_view': 'front', 'origin': [140, 0],
                 'section': {'label': 'A-A', 'cutting_line': [[0, 25], [100, 25]], 'viewing_direction': 'up'}},
            ],
            'features': [
                {'id': 'body', 'kind': 'rectangular_plate', 'view': 'front', 'geometry': {'width': 100, 'height': 50}},
                {'id': 'hole', 'kind': 'hole', 'view': 'front', 'geometry': {'center': [50, 25], 'radius': 5}},
                {'id': 'slots', 'kind': 'slot_pattern', 'view': 'front',
                 'geometry': {'width': 10, 'height': 6, 'origins': [[60, 35]]}},
            ],
            'operations': [
                {'id': 'edge', 'kind': 'plate_edge_view',
                 'inputs': {'view': 'top', 'outline': 'body', 'feature_refs': ['hole']}, 'parameters': {'thickness': 10}},
                {'id': 'derived', 'kind': 'plate_section_view', 'inputs': {'view': 'cut.aa', 'source': 'edge'}},
            ],
        })
        criteria = drawing_criteria('验收：A-A 剖视图 2 个 ANSI31 填充；正视图 1 个矩形槽；正视图 圆孔 [50,25] Ø10 mm。')
        checklist, coverage_rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual([2, 1, '圆心 [50, 25]，孔径 Ø10（mm）'], [item['planned'] for item in checklist])
        requirements = [*compiled['requirements'], *coverage_rules]
        skipped_hatch = None
        open_slot = False
        moved_hole = False
        wrong_linetype = False
        stale_hatch = False
        drawing_closed = False
        catalog, layers, fills = {}, set(), []
        hidden_style = {'linetype': 'EA_HIDDEN', 'pattern': [1.5, -0.75], 'global_scale': 3}

        @asynccontextmanager
        async def service(_):
            yield object()

        def entity(kind, layer=None, vertices=None):
            handle = str(len(catalog) + 1)
            catalog[handle] = {'handle': handle, 'type': kind, 'layer': layer, 'vertices': vertices}
            return catalog[handle]

        async def tool(_, name, /, **args):
            nonlocal drawing_closed
            if name == 'drawing_new':
                drawing_closed = False
                return {'name': 'draft'}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'drawing_close':
                drawing_closed = True
            if name == 'system_variable':
                return {'value': 4}
            if name == 'layer_create':
                layers.add(args['name'])
            if name == 'layer_list':
                return {'layers': [{'name': layer} for layer in layers]}
            if name == 'layer_apply_drawing_linetype':
                self.assertEqual(('HIDDEN', 'HIDDEN'), (args['name'], args['role']))
                return hidden_style
            if name == 'drawing_lineweights_apply':
                self.assertEqual(18, args['layers']['HIDDEN'])
                return {'layers': args['layers']}
            if name == 'drawing_entity_catalog':
                self.assertEqual('saved', args['drawing'])
                return {'entities': [{k: v for k, v in entry.items() if k != 'pattern_name'}
                                     for handle, entry in catalog.items() if handle != skipped_hatch]}
            if name == 'entity_style':
                catalog[args['handle']]['layer'] = args['value']
            if name == 'boundary_create':
                self.assertEqual('ANSI31', args['pattern'])
                boundary, = args['handles']
                fills.append(catalog[boundary]['vertices'])
                hatch = entity('AcDbHatch', vertices=catalog[boundary]['vertices'])
                hatch['pattern_name'] = args['pattern']
                return {'entities': [hatch]}
            if name == 'draw_polyline':
                return entity('AcDbPolyline', args.get('layer'), args['vertices'])
            if name == 'draw_circle':
                return {**entity('AcDbCircle', args.get('layer')), 'radius': args['radius']}
            if name == 'draw_line' and args.get('layer') == 'HIDDEN':
                self.assertAlmostEqual(10 / (2 * 2.25 * 3), args['linetype_scale'])
                line = entity('AcDbLine', 'HIDDEN')
                line.update(start=args['start'], end=args['end'], scale=args['linetype_scale'])
                return line
            if name == 'draw_line':
                line = entity('AcDbLine', args['layer'])
                line.update(start=args['start'], end=args['end'], scale=1)
                return line
            if name.startswith('draw_') or name == 'text_create':
                return entity(name, args.get('layer'), args.get('vertices'))
            return {}

        async def read_geometry(path, handles):
            self.assertTrue(drawing_closed)
            self.assertTrue(path.is_file())
            circle, = [handle for handle in handles if catalog[handle]['type'] == 'AcDbCircle']
            slot, = [handle for handle in handles if catalog[handle]['type'] == 'AcDbPolyline'
                     and catalog[handle]['vertices'][0] == [60, 35]]
            self.assertEqual([60, 35], catalog[slot]['vertices'][0])
            facts = {circle: {'center': [52 if moved_hole else 50, 25], 'radius': 5}}
            if not open_slot:
                facts[slot] = {'vertices': catalog[slot]['vertices'], 'closed': True, 'bulges': [0] * 4}
            for handle in handles - {circle, slot}:
                line = catalog[handle]
                if line['type'] == 'AcDbHatch':
                    vertices = line['vertices']
                    if stale_hatch:
                        vertices = [[x + 2, y] for x, y in vertices]
                    facts[handle] = {'loops': [list(zip(vertices, vertices[1:] + vertices[:1]))], 'pattern': line['pattern_name']}
                elif line['type'] == 'AcDbPolyline':
                    facts[handle] = {'vertices': line['vertices'], 'closed': True, 'bulges': [], 'layer': line['layer']}
                else:
                    facts[handle] = {**line, 'linetype': {
                        'name': 'Continuous' if wrong_linetype else 'EA_HIDDEN', 'pattern': hidden_style['pattern'],
                        'scale': line['scale'] * hidden_style['global_scale'],
                    }}
            return facts

        async def draw():
            stages = [{'title': '主体', 'entity_count': 8},
                      {'title': '剖视', 'entity_count': len(compiled['calls']) - 8}]
            with patch('cad_create_workflow.read_saved_geometry', read_geometry):
                return await cad_workflow(service, tool, self.root, compiled['calls'], '毫米', 4, None,
                                          stages=stages,
                                          call_outputs=compiled['call_outputs'], call_views=compiled['call_views'],
                                          runtime_operations=compiled['runtime_operations'], requirements=requirements)

        result = await draw()
        self.assertIn("body", dict(result["geometryHandles"]))
        self.assertIn("edge.outline", dict(result["geometryHandles"]))
        self.assertEqual([{'id': 'derived', 'kind': 'entity_exists', 'passed': True},
                          {'id': 'derived:hatches', 'kind': 'section_hatch_relation', 'passed': True,
                           'actual': '已核对 2 处剖面填充的实际边界'},
                          {'id': 'section_mark:cut.aa', 'kind': 'generated_geometry', 'passed': True,
                           'actual': '已核对 5 个关联图元'},
                          {'id': 'projection:edge', 'kind': 'generated_geometry', 'passed': True,
                           'actual': '已核对 3 个关联图元'},
                          {'id': 'section_profile:derived', 'kind': 'generated_geometry', 'passed': True,
                           'actual': '已核对 2 个关联图元'},
                          {'id': 'pattern:slots', 'kind': 'generated_geometry', 'passed': True,
                           'actual': '已核对 1 个关联图元'},
                          {'id': 'design:body', 'kind': 'generated_geometry', 'passed': True,
                           'actual': '已核对 2 个关联图元'},
                          {'id': 'request_coverage_1', 'kind': 'request_coverage', 'passed': True, 'actual': 2},
                          {'id': 'request_coverage_2', 'kind': 'request_coverage', 'passed': True, 'actual': 1},
                          {'id': 'request_coverage_3', 'kind': 'request_coverage', 'passed': True,
                           'actual': '圆心 [50, 25]，孔径 Ø10（mm）'},
                          {'id': 'HIDDEN', 'kind': 'drawing_linetype', 'passed': True, 'actual': 'EA_HIDDEN'}],
                         result['requirements'])
        self.assertEqual([[[140, 0], [185, 0], [185, 10], [140, 10]],
                          [[195, 0], [240, 0], [240, 10], [195, 10]]], fills)
        skipped_hatch = str(len(catalog))
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, '图纸验收未通过：derived'):
            await draw()
        skipped_hatch = None
        stale_hatch = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, '填充边界与剖面轮廓不符'):
            await draw()
        stale_hatch = False
        open_slot = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, 'pattern:slots.*slots_1'):
            await draw()
        # Exercise the independent request-coverage check as well.
        requirements[:] = [rule for rule in requirements if rule['id'] != 'pattern:slots']
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, 'DWG 完整性验收未通过.*实际核对到 0 项'):
            await draw()
        open_slot = False
        moved_hole = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, r'DWG 实测 圆心 \[52, 25\]'):
            await draw()
        moved_hole = False
        wrong_linetype = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, '线型验收未通过.*HIDDEN'):
            await draw()

    async def test_new_drawing_waits_then_executes_exactly_once(self):
        writes = []
        async def draw(*args, artifact_id=None, phase=None, **kwargs):
            writes.append(artifact_id)
            with self.app.activity("mcp", "drawing_save"):
                current = self.store.get(self.owner, artifact_id)
                run = next(iter(current["activityRuns"].values()))
                self.assertEqual("running", run["events"][0]["status"])
            await phase('verifying')
            path = self.root / 'cad' / (artifact_id + '.dwg')
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'AC1032mock')
            return {'cadId': artifact_id, 'entities': 1, 'unit': '毫米', 'verified': True}
        with patch('agent_workflows.cad_workflow', draw), patch.object(self.app, 'spawn', self.runtime.spawn):
            task = await self.planned()
            self.runtime.spawn(task)
            self.assertNotIn(task['id'], self.runtime.JOBS)
            self.assertFalse(writes)
            task = self.store.confirm(self.owner, task["id"], task["revision"])
            self.runtime.spawn(task)
            self.runtime.spawn(task)
            await self.runtime.JOBS[task['id']]
        self.assertEqual([task['id']], writes)
        result = self.store.get(self.owner, task['id'])
        self.assertEqual('completed', result['status'])
        run = next(iter(result["activityRuns"].values()))
        self.assertEqual("done", run["status"])
        self.assertEqual([("drawing_save", "done"), ("deliver", "done")],
                         [(event["name"], event["status"]) for event in run["events"]])
        self.assertEqual(['awaiting_confirmation', 'queued', 'executing', 'verifying', 'completed'], [event['status'] for event in result['events']])

    async def test_search_reads_documents_without_archiving_and_chat_manages_workspace(self):
        self.mock_route('workspace_write')
        hit = {"url": "https://help.autodesk.com/example", "title": "CAD reference",
               "host": "help.autodesk.com", "official": True, "date": None, "summary": "Search summary"}
        workspace = self.root / "workspace"
        workspace.mkdir()
        lookup = AsyncMock(return_value={"hits": [hit]})
        fetch = AsyncMock(return_value={"content": "Technical reference."})

        async def model(query, instructions, *tools, **kwargs):
            available = {tool.__name__: tool for tool in tools}
            too_long = await available["search_online"]("x" * 129)
            self.assertIn("128 字符", too_long["error"])
            lookup.assert_not_awaited()
            found = await available["search_online"]("drawing units")
            self.assertNotIn("savedPath", found["hits"][0])
            read = await available["read_web_document"](hit["url"])
            self.assertIn("Technical reference.", read["excerpt"])
            self.assertNotIn("savedPath", read)
            self.assertFalse((workspace / "外部引用").exists())
            operate = available["manage_workspace_files"]
            await operate("mkdir", "notes/draft")
            await operate("write", "notes/draft/readme.txt", content="original")
            read = await operate("read", "notes/draft/readme.txt")
            self.assertIn("error", await operate("write", "notes/draft/readme.txt", content="overwrite"))
            await operate("write", "notes/draft/readme.txt", content="edited", version=read["version"])
            await operate("copy", "notes/draft", destination="notes/copy")
            await operate("move", "notes/copy", destination="notes/moved")
            trash = await operate("delete", "notes/moved")
            self.assertFalse((workspace / "notes/moved").exists())
            await operate("restore", trash["recycle_id"], destination="notes/restored")
            self.assertEqual("edited", (await operate("read", "notes/restored/readme.txt"))["content"])
            self.assertIn("error", await operate("delete", "../outside"))
            self.assertIn("error", await operate("delete", "C:\\outside"))
            return "已读取"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="web-files", web_search=True,
                                    workspace_path=str(workspace),
                                    messages=[{"role": "user", "content": "查资料并整理工作区文件"}])
        with (patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", model), patch.object(self.app, "search_web", lookup),
              patch.object(self.app, "fetch_document", fetch)):
            response = await self.app.chat(body)
        self.assertTrue(response["workspaceChanged"])
        self.assertEqual(hit["url"], response["webSources"][0]["url"])
        fetch.assert_awaited_once_with(hit["url"])

    async def test_web_fetch_failure_logs_reason_and_reading_writes_nothing(self):
        self.mock_route('chat')
        from deepseek_search import fetch_document

        url = "https://example.com/reference"
        with patch("deepseek_search.deepseek_tool", AsyncMock(side_effect=HTTPException(502, "DeepSeek fetch HTTP 403"))):
            with self.assertLogs("deepseek_search", level="WARNING") as recorded:
                self.assertIn("403", (await fetch_document(url))["error"])
        self.assertIn("正文读取失败", recorded.output[0])
        self.assertIn("403", recorded.output[0])

        async def model(_query, _instructions, *tools, **_kwargs):
            available = {tool.__name__: tool for tool in tools}
            await available["search_online"]("controller reference")
            result = await available["read_web_document"](url)
            self.assertEqual("Reference text", result["excerpt"])
            self.assertNotIn("savedPath", result)
            self.assertNotIn("failedStage", result)
            self.assertFalse((self.root / "外部引用").exists())
            return "已读取"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", web_search=True,
            workspace_path=str(self.root), messages=[{"role": "user", "content": "查外部资料"}])
        hit = {"url": url, "host": "example.com", "title": "Reference", "summary": "summary",
               "date": None, "official": False}
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "search_web", AsyncMock(return_value={"hits": [hit]})), \
             patch.object(self.app, "fetch_document", AsyncMock(return_value={"content": "Reference text"})):
            await self.app.chat(body)

    async def test_unconfirmed_drawing_creation_only_allows_manual_retry(self):
        from cad_create_workflow import DrawingCreationUncertain, cad_workflow
        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, **kwargs):
            if name == "drawing_new":
                raise HTTPException(502, "图档正在加载")
            return {}

        with self.assertRaises(DrawingCreationUncertain) as caught:
            await cad_workflow(service, tool, self.root, [("draw_circle", {})], "毫米", 4, None)
        task = await self.planned()
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id="A", task_id=task["id"], action="confirm")
        with patch("agent_workflows.cad_workflow", AsyncMock(side_effect=caught.exception)) as draw:
            await self.runtime.request(request)
            await self.runtime.JOBS[task["id"]]
            failed = self.store.get(self.owner, task["id"])
            self.assertEqual(("failed", 1, True), (failed["status"], failed["attempt"], failed["retryable"]))
            self.assertIn("图档正在加载", failed["error"])
            draw.assert_awaited_once()

    async def test_failed_task_retries_once_then_requires_manual_retry(self):
        task = await self.planned()
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
        draw = AsyncMock(side_effect=HTTPException(504, 'AutoCAD 超时'))
        with patch('agent_workflows.cad_workflow', draw):
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
            failed = self.store.get(self.owner, task['id'])
            self.assertEqual(('failed', 2, True), (failed['status'], failed['attempt'], failed['retryable']))
            request = request.model_copy(update={'action': 'retry', 'version': 2})
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
            with self.assertRaises(HTTPException):
                await self.runtime.request(request)
        self.assertEqual(3, draw.await_count)

    async def test_wps_retries_from_clean_copy_after_partial_save(self):
        source = self.root / 'source.docx'
        source.write_bytes(b'original')
        template = self.store.pin(source)
        task = self.store.create(self.owner, 'A', 'wps', 'wps', {
            'documentId': 'test', 'documentPath': str(source), 'documentDigest': template['digest'],
            'template': template, 'replacements': [{'old_text': 'old', 'new_text': 'new'}],
        })
        copies = []

        async def write(writer, tool, path, edits, phase):
            self.assertEqual(b'original', source.read_bytes())
            self.assertEqual(b'original', path.read_bytes())
            copies.append(path)
            path.write_bytes(b'edited')
            if len(copies) == 1:
                raise HTTPException(502, '保存后校验失败')
            return {'verified': True}

        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
        with patch('agent_workflows.wps_workflow', write):
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
        self.assertEqual(2, len(set(copies)))
        self.assertEqual(b'edited', source.read_bytes())
        self.assertEqual('completed', self.store.get(self.owner, task['id'])['status'])

    async def test_cold_start_launches_from_backend_before_waiting_for_mcp(self):
        from agent_activity import capture
        ready = {"version": "25.1", "hwnd": 42}
        invoke = AsyncMock(side_effect=[{"state": "not_running", "executable": "C:/AutoCAD/acad.exe"}, ready, ready])
        client = object()
        with patch.object(self.app, "_autocad_process", None), \
             patch.object(self.app, "invoke_mcp", invoke), patch.object(self.app.subprocess, "Popen") as launch:
            launch.return_value.pid = 4321
            events = []
            with capture(events):
                self.assertEqual(ready, await self.app.tool(client, "acad_start", wait_seconds=100))
                self.assertEqual(ready, await self.app.tool(client, "acad_start", wait_seconds=100))
            self.assertEqual([("launch", 4321), ("reuse", None)],
                             [(e["cadStartup"], e.get("cadLaunchPid")) for e in events])
        launch.assert_called_once()
        self.assertEqual([{"probe": True}, {"launch": False}, {"probe": True}],
                         [call.args[-1] for call in invoke.await_args_list])

    async def test_waits_for_an_existing_autocad_process_to_register(self):
        ready = {"version": "25.1", "hwnd": 42}
        invoke = AsyncMock(side_effect=[{"state": "running_unavailable", "process_ids": [51900]}, ready])
        client = object()
        with patch.object(self.app, "invoke_mcp", invoke), patch.object(self.app.subprocess, "Popen") as launch:
            self.assertEqual(ready, await self.app.ensure_autocad(client, 100))
        launch.assert_not_called()
        invoke.assert_awaited_with(client, "acad_start", 100, {"launch": False})

    async def test_recovery_never_reexecutes_uncertain_write(self):
        task = await self.planned()
        self.store.state(task, 'executing')
        await self.runtime.recover()
        self.assertEqual('interrupted', self.store.get(self.owner, task['id'])['status'])
        self.assertFalse(self.runtime.JOBS)

    async def test_recovery_uses_verified_checkpoint(self):
        task = await self.planned()
        self.store.state(task, 'verifying')
        file = self.root / 'recovered.dwg'
        file.write_bytes(b'AC1032result')
        self.store.checkpoint(task, {'cadId': task['id']}, file)
        await self.runtime.recover()
        self.assertEqual('completed', self.store.get(self.owner, task['id'])['status'])
        self.assertFalse(self.runtime.JOBS)

    async def test_solidworks_interruption_preserves_partial_without_replaying(self):
        class ProcessLost(BaseException):
            pass

        for mode in ('shutdown', 'process_lost', 'during_save', 'tampered_checkpoint'):
            with self.subTest(mode=mode):
                self.runtime.JOBS.clear()
                self.runtime.QUEUES['solidworks'] = asyncio.Lock()
                folder = self.root / mode
                output = folder / 'part.sldprt'
                steps = [
                    ('part', 'create_part', {}), ('base', 'create_extrusion', {'depth': 'base'}),
                    ('boss', 'create_extrusion', {'depth': 'boss'}),
                    ('save', 'save_file', {'input_data': {'file_path': {'$output': output.name}}}),
                ]
                operations = [{'id': step, 'tool': name, 'arguments': args} for step, name, args in steps]
                task = self.store.create(self.owner, mode, mode, 'solidworks_mcp', {
                    'operations': operations, 'outputFolder': str(folder), 'outputNames': [output.name],
                })
                task = self.store.confirm(self.owner, task['id'], 1)
                catalog = [SimpleNamespace(name=name, description=name, input_params={'type': 'object'})
                           for name in ('create_part', 'create_extrusion', 'save_as', 'save_file', 'open_model')]
                client = SimpleNamespace(list_tools=AsyncMock(return_value=catalog))
                active, geometry, writes, saved = None, b'', [], 0

                @asynccontextmanager
                async def service(_):
                    yield client

                async def tool(_, name, **kwargs):
                    nonlocal active, geometry, saved
                    if name == 'list_open_documents':
                        return {'documents': [{'path': active, 'is_active': True}]}
                    if name == 'create_part':
                        active = 'New part'
                    elif name == 'open_model':
                        active = kwargs['input_data']['file_path']
                        geometry = Path(active).read_bytes()
                    elif name == 'create_extrusion':
                        feature = kwargs['depth']
                        writes.append(feature)
                        geometry += feature.encode()
                        if feature == 'boss' and mode != 'during_save' and (writes.count('boss') == 1 or mode == 'repeated'):
                            if mode == 'shutdown':
                                raise asyncio.CancelledError()
                            raise ProcessLost()
                    elif name == 'save_as':
                        Path(kwargs['input_data']['file_path']).write_bytes(geometry)
                    elif name == 'save_file':
                        saved += 1
                        if mode == 'during_save':
                            raise ProcessLost()
                        output.write_bytes(geometry)
                        active = str(output)
                    return {'status': 'success'}

                with patch.object(self.app, 'service', service), patch.object(self.app, 'tool', tool), \
                     patch.object(self.runtime, 'spawn_failure_note'):
                    with self.assertRaises(asyncio.CancelledError if mode == 'shutdown' else ProcessLost):
                        await self.runtime.execute_task(task)
                    if mode == 'changed_parameters':
                        self.store.save_parameters(self.owner, mode, 0, [])
                    if mode == 'tampered_checkpoint':
                        artifact = self.runtime.task_artifact(task, self.root)
                        snapshot = next(artifact.with_suffix('.resume').glob('*.sldprt'))
                        snapshot.write_bytes(b'tampered')
                    await self.runtime.recover()
                    job = self.runtime.JOBS.get(task['id'])
                    status = self.store.get(self.owner, task['id'])
                if mode == 'tampered_checkpoint':
                    self.assertEqual('interrupted', status['status'])
                else:
                    self.assertEqual(('failed', 1), (status['status'], status['attempt']))
                    self.assertIn('partialResult', status)
                    self.assertFalse(status['retryable'])
                self.assertFalse(output.exists())
                self.assertIsNone(job)
                self.assertEqual(1 if mode == 'during_save' else 0, saved)
                self.assertEqual(['base', 'boss'], writes)


    async def test_scope_change_invalidates_confirmation_and_counts_targets(self):
        originals = {'A': {'handle': 'A', 'type': 'AcDbCircle', 'radius': 10, 'center': [0, 0, 0]},
                     'B': {'handle': 'B', 'type': 'AcDbCircle', 'radius': 10, 'center': [40, 0, 0]}}
        edits = self.app.CadModification.model_validate({'source': 'drawing.dwg', 'edits': [{'handle': 'A', 'operation': 'radius', 'radius': 15}]}).edits
        rows = self.runtime.edit_rows(edits, originals)
        task = self.store.create(self.owner, 'A', 'scope', 'modify', {'source': 'drawing.dwg', 'sourcePath': 'test.dwg', 'sourceDigest': 'digest',
            'seedEdits': [edit.model_dump() for edit in edits], 'seedRows': rows, 'rows': rows, 'edits': [edit.model_dump() for edit in edits]})
        @asynccontextmanager
        async def copy(*args, **kwargs):
            yield object(), {'path': 'copy.dwg'}, None, 'digest'
        async def tool(client, name, **kwargs):
            if name == 'entity_find':
                return {'entities': [{'handle': key} for key in originals], 'next_offset': None}
            return originals[kwargs['handle']]
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='scope', scope='same_radius')
        with patch('agent_workflows.cad_source_copy', copy), patch.object(self.app, 'tool', tool):
            result = await self.runtime.request(request)
        self.assertEqual(2, result['revision'])
        self.assertEqual(2, len(result['plan']['rows']))
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)

    async def test_block_definition_entities_cannot_be_modified_directly(self):
        edits = self.app.CadModification.model_validate({'source': 'drawing.dwg', 'edits': [{'handle': 'A', 'operation': 'radius', 'radius': 15}]}).edits
        with self.assertRaises(HTTPException):
            self.runtime.edit_rows(edits, {'A': {'type': 'AcDbCircle', 'radius': 10, 'editable_model_space': False}})

    async def test_cad_delivery_leaves_the_editable_workspace_copy_open(self):
        @asynccontextmanager
        async def service(name):
            services.append(name)
            yield name

        for kind, suffix, server in (("create", ".dwg", "autocad"),
                                     ("modify", ".dwg", "autocad"),
                                     ("solidworks", ".sldprt", "solidworks")):
            with self.subTest(kind=kind):
                services, calls = [], []
                published = self.root / ("workspace-" + kind + suffix)
                published.write_bytes(b"verified copy")
                task = self.store.create(self.owner, "keep-open", kind, kind, {"outputTitle": "成果"})
                archive = self.runtime.task_artifact(task, self.root)
                archive.parent.mkdir(exist_ok=True)
                archive.write_bytes(b"verified archive")

                async def tool(_, name, **kwargs):
                    calls.append((name, kwargs))
                    return {"model": {"path": str(published)}} if server == "solidworks" else {"path": str(published), "read_only": False}

                with patch.object(self.app, "service", service), patch.object(self.app, "tool", tool), \
                     patch.object(self.app, "publish_output", AsyncMock(return_value={"savedPath": str(published)})):
                    await self.runtime.deliver(task, {"verified": True})
                result = self.store.get(self.owner, task["id"])["result"]
                if server == "autocad":
                    self.assertTrue(result["desktopOpened"])
                    self.assertEqual([server], services)
                    self.assertEqual(["acad_start", "drawing_open"], [name for name, _ in calls])
                    self.assertEqual({"path": str(published), "read_only": False}, calls[-1][1])
                else:
                    self.assertNotIn("desktopOpened", result)
                    self.assertEqual([], services)
                    self.assertEqual([], calls)
                self.assertEqual(b"verified archive", archive.read_bytes())

    async def test_desktop_open_failure_retains_completed_delivery(self):
        published = self.root / "workspace.dwg"
        published.write_bytes(b"verified copy")
        task = self.store.create(self.owner, "keep-open", "opening-fails", "create", {"outputTitle": "成果"})
        open_failure = AsyncMock(side_effect=HTTPException(502, "workspace file could not be opened"))
        with patch.object(self.runtime, "open_published_geometry", open_failure), \
             patch.object(self.app, "publish_output", AsyncMock(return_value={"savedPath": str(published)})), \
             self.assertLogs("engineering_runtime", level="WARNING"):
            await self.runtime.deliver(task, {"verified": True})
        saved = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", saved["status"])
        self.assertEqual(str(published), saved["result"]["savedPath"])
        self.assertIn("桌面软件自动打开失败", saved["result"]["desktopOpenWarning"])

    async def test_wps_plan_pins_template_and_records_version_without_desktop_writes(self):
        template_id, document_id = uuid4(), uuid4()
        templates = self.root / 'templates'
        source = templates / str(template_id) / 'source.docx'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'original-template')
        document = self.root / 'tasks' / str(document_id) / 'document.docx'
        document.parent.mkdir(parents=True)
        document.write_bytes(b'task-copy')
        metadata = document.with_name('metadata.json')
        metadata.write_text(json.dumps({'templateDigest': 'old'}), encoding='utf-8')
        async def model(query, instructions, *tools, **kwargs):
            await tools[1](replacements=[{'old_text': 'old', 'new_text': 'new', 'replace_all': True}])
            return 'planned'
        body = self.app.WordRequest(user_id=self.owner, thread_id='A', template_id=template_id,
            template_title='固定模板', task_id=document_id, instruction='replace text')
        service = AsyncMock()
        with patch.object(self.app, 'WPS_ROOT', self.root), patch.dict('os.environ', {'WPS_TEMPLATE_ROOT': str(templates)}), \
             patch('wps_document_workflow.ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model), patch.object(self.app, 'service', service):
            result = await self.app.word(body)
        service.assert_not_called()
        plan = result['engineeringTask']['plan']
        self.assertEqual('固定模板', plan['template']['name'])
        self.assertEqual(plan['template']['digest'], json.loads(metadata.read_text(encoding='utf-8'))['templateDigest'])
        self.assertEqual(b'original-template', document.read_bytes())

    async def test_solidworks_plans_with_source_backed_parameters_before_independent_check(self):
        self.mock_route('solidworks_part')
        template = self.root / "part.prtdot"
        template.write_bytes(b"part template")

        async def modeling(query, _instructions, *tools, **_):
            rows = json.loads(query)["solidworks_requirements"]["parameters"]
            self.assertEqual(["6 mm"], [row["specification"] for row in rows])
            model = next(tool for tool in tools if tool.__name__ == "create_solidworks_part")
            self.assertEqual("planned", (await model("法兰模型", 20, 5, bore_diameter=6))["status"])
            return "草稿已提交"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="pre-model-requirements", solidworks_requirement_review=True,
            workspace_path=str(self.root), workspace={"files": [
                {"path": "法兰规格.txt", "content": "材质 6061-T6"},
                {"path": "安装接口.xlsx", "content": "定位孔距 | 12 | mm"},
            ]},
            messages=[{"role": "user", "content": "中心孔 6 mm。"},
                      {"role": "user", "content": "请用 SolidWorks 创建 A 型法兰。法兰外径 2 cm ±0.05 mm。"
                                                  "长度单位 mm。默认长度公差 ±0.05 mm。半径公式 R=外径/2。轴向厚度 8。"
                                                  "T06 直齿圆柱齿轮。无真实加工根部圆角。无修形。"
                                                  "轴向键槽 +X 侧。加工圆角 R2。切口 Y=±4。沿 Z 穿透全件。"}])
        async def analyze(query, *_args, **_kwargs):
            sources = json.loads(query)["sources"]
            key = next(k for k, row in sources.items() if "中心孔 6 mm" in row["text"])
            row = {"source_id": key, "quote": "中心孔 6 mm", "parameter": "中心孔直径",
                   "specification": "6 mm", "unit": "mm", "quantity": "length",
                   "observation": {"subject": "中心孔", "reading": "孔径", "kind": "geometry"}}
            return json.dumps({"parameters": [row, {**row, "specification": "16 mm"}], "conditions": [], "orders": []})

        with (patch("solidworks_requirement_plan.run_react", analyze),
              patch("solidworks_model_check._ask_inspector", AsyncMock()) as extract,
              patch.object(self.app, "run_react", AsyncMock(side_effect=modeling)),
              patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "server_config", return_value=(template, [])),
              patch.object(self.app, "part_template", return_value=template),
              patch.object(self.app, "catalog_for", AsyncMock(return_value={}))):
            response = await self.app.chat(body)
        extract.assert_not_awaited()
        plan = response["engineeringTask"]["plan"]
        self.assertEqual(["6 mm"], [r["specification"] for r in plan["modelRequirements"]["parameters"]])
        sources = str(plan["modelCheckRequest"]["sources"])
        self.assertIn("中心孔 6 mm", sources)
        self.assertIn("材质 6061-T6", sources)
        self.assertIn("定位孔距", sources)

    async def test_solidworks_staged_workbook_scopes_requirements_and_task_outputs(self):
        self.mock_route('solidworks_assembly')
        from openpyxl import Workbook
        from solidworks_requirement_plan import REFERENCE_MARKER

        parts = [f"Part{number:02}" for number in range(1, 33)]
        stages = [
            {"title": "基础零件", "parts": parts[:9]},
            {"title": "其余零件", "parts": parts[9:21]},
            {"title": "剩余零件及总装", "parts": parts[21:], "assemblies": ["Fixture"], "reference_parts": parts[:21]},
        ]
        book = Workbook()
        book.active.append(["零件代号", "宽度 mm"])
        for index, name in enumerate(parts, 2):
            book.active.append([name, index])
        book.active.append(["Fixture", 100])
        book.save(self.root / "参数.xlsx")
        request = "请按参数表分三个阶段使用 SolidWorks 完成零件及总装建模。"
        first_stage = "第一阶段只建 " + "、".join(parts[:9]) + "，共9个模型。"

        async def requirements(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            source, workbook = next((key, row["text"]) for key, row in context["sources"].items()
                                    if "参数.xlsx" in row["label"])
            self.assertIn(parts[-1], workbook)
            if "stage" in context:
                self.assertIn(context["stage"]["title"], [stage["title"] for stage in stages])
                return json.dumps({"parameters": [], "conditions": [], "orders": []})
            self.assertTrue(context["conversation"][1]["role"] == "assistant")
            self.assertTrue(context["conversation"][2]["content"].endswith(first_stage))
            return json.dumps({"stages": stages})

        def operations(names):
            return [op for name in names for op in [
                {"id": f"create_{name}", "tool": "create_part"},
                {"id": f"save_{name}", "tool": "save_file",
                 "arguments": {"input_data": {"file_path": {"$output": f"{name}.sldprt"}}}},
            ]]

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            if "selectedFiles" in context:
                return json.dumps({"steps": [{"action": "solidworks_part", "request": context["request"]}]})
            stage = stages[context["solidworks_stage_position"]["current"] - 1]
            assemblies = stage.get("assemblies", [])
            self.assertEqual(stage["parts"], context["solidworks_modeling_stage"]["parts"])
            self.assertIn("solidworks_requirements", context)
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_operations")
            if "continuation" not in context:
                extra = await submit(stage["title"], operations([*stage["parts"], parts[-1]]))
                self.assertIn("超出本阶段范围", extra["error"])
                missing = await submit(stage["title"], operations(stage["parts"][:-1]))
                self.assertIn("缺少本阶段模型", missing["error"])
            steps = operations(stage["parts"])
            if assemblies:
                self.assertIn("不需要添加任何运动效果", instructions)
                self.assertEqual(stage["reference_parts"], context["solidworks_modeling_stage"]["reference_parts"])
                self.assertEqual({f"{name}.sldprt" for name in parts[:21]},
                                 {Path(item["path"]).name for item in context["continuation"]["models"]})
                steps.extend([{"id": "assembly", "tool": "create_assembly"},
                              {"id": "save_assembly", "tool": "save_file", "arguments": {"input_data": {
                                  "file_path": {"$output": "Fixture.sldasm"}}}}])
            self.assertEqual({"status": "planned"}, await submit(stage["title"], steps))
            return "已规划"

        async def complete_stage(task):
            paths = list(self.app.solidworks_output_paths(task["plan"]).values())
            for path in paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"saved model")
            completed = self.store.state(task, "completed", result={"files": [str(path) for path in paths]})
            return completed, await asyncio.to_thread(self.runtime.continuation_models, completed)

        body = self.app.ChatRequest(
            user_id=self.owner, thread_id="A", request_id="sw-staged-workbook", solidworks_requirement_review=True, workspace_path=str(self.root),
            messages=[{"role": "user", "content": request},
                      {"role": "assistant", "content": "第一阶段计划从基础零件开始。"},
                      {"role": "user", "content": request + first_stage + REFERENCE_MARKER + '[{"path":"参数.xlsx"}]'}],
        )
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}}
                   for name in ("create_part", "save_file", "create_assembly")}
        with (patch("solidworks_requirement_plan.run_react", requirements),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model),
              patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog))):
            task = (await self.app.chat(body))["engineeringTask"]
            self.assertEqual("awaiting_confirmation", task["status"])
            self.assertNotIn("modelCheckRequest", task["plan"])
            self.assertEqual(parts[:9], self.store.staged_check_request(task)["stage"]["parts"])
            self.assertEqual([f"{name}.sldprt" for name in parts[:9]], task["plan"]["outputNames"])
            self.assertEqual({"titles": [stage["title"] for stage in stages], "current": 1}, task["plan"]["deliveryProgress"])
            completed, models = await complete_stage(task)
            next_plan, reason = await self.app.replan_solidworks_task(completed, models)
            self.assertIsNotNone(next_plan, reason)
            self.assertEqual(parts[9:21], next_plan["modelCheckRequest"]["stage"]["parts"])
            self.assertEqual(2, next_plan["deliveryProgress"]["current"])
            child = self.store.queue_solidworks_continuation(completed, next_plan)
            completed, models = await complete_stage(child)
            final_plan, reason = await self.app.replan_solidworks_task(completed, models)
            self.assertIsNotNone(final_plan, reason)
        self.assertEqual(stages[-1]["title"], final_plan["modelCheckRequest"]["stage"]["title"])
        self.assertEqual(3, final_plan["deliveryProgress"]["current"])
        self.assertIn("Fixture.sldasm", final_plan["outputNames"])

    async def test_solidworks_dwg_reference_reuses_read_only_analysis_and_pins_shared_rule(self):
        self.mock_route("solidworks_part", use_active_dwg=True)
        source = self.root / "mounting-plate.dwg"
        source.write_bytes(b"AC1032 sample")
        self.store.save_parameters(self.owner, "A", 0, [
            {"name": "板厚", "value": "0.5", "unit": "cm", "source": "设计输入"},
        ])
        calls = []

        @asynccontextmanager
        async def service(name):
            self.assertEqual("autocad", name)
            yield object()

        async def tool(_client, name, /, **kwargs):
            calls.append(name)
            if name == "drawing_open":
                self.assertTrue(kwargs["read_only"])
                self.assertNotEqual(source, Path(kwargs["path"]))
                return {"path": kwargs["path"]}
            if name == "system_variable":
                return {"value": 4}
            if name == "drawing_entity_catalog":
                return {"entities": [{"type": "AcDbCircle", "handle": "AB", "radius": 5}]}
            return {}

        async def model(_query, _instructions, *tools, **_):
            exposed = {fn.__name__: fn for fn in tools}
            self.assertNotIn("create_drawing", exposed)
            self.assertNotIn("modify_drawing", exposed)
            result = await exposed["inspect_solidworks_dwg"]()
            self.assertEqual(5, result["entities"][0]["radius"])
            rule, = (await exposed["read_solidworks_acceptance_rules"]())["rules"]
            result = await exposed["plan_solidworks_operations"](
                "安装板", [{"id": "start", "tool": "create_part", "arguments": {}}],
                acceptance_bindings=[{"rule": rule["id"], "measure": "bbox_z"}],
            )
            self.assertEqual("planned", result["status"])
            return "已规划"

        catalog = {"create_part": {"name": "create_part", "description": "", "schema": {"type": "object"}}}
        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-dwg-read",
            workspace_path=str(self.root), active_dwg=source.name,
            messages=[{"role": "user", "content": "读取当前 DWG，使用 SolidWorks 建模，提交待确认任务单"}])
        with (patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
              patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", model),
              patch.object(self.app, "service", service), patch.object(self.app, "tool", tool)):
            response = await self.app.chat(body)
        plan = response["engineeringTask"]["plan"]
        self.assertEqual(["acad_start", "drawing_open", "system_variable", "layer_list",
                          "drawing_entity_catalog", "system_variable", "drawing_close"], calls)
        self.assertEqual(5, plan["acceptanceRules"][0]["expected"])
        self.assertEqual(digest(source), plan["dwgReferences"][0]["sourceDigest"])
        self.assertEqual(b"AC1032 sample", source.read_bytes())

    async def test_solidworks_final_delivery_batches_acceptance_and_preserves_model_files(self):
        base = self.root / "底座.sldprt"
        shell = self.root / "外壳.sldprt"
        parameters = [
            {"id": "P001", "target": "底座", "wholeModel": True, "parameter": "X 向总长", "specification": "2 cm ±0.5 mm",
             "source": "用户对话", "quote": "底座 X 向总长 2 cm ±0.5 mm"},
            {"id": "P007", "target": "外壳", "parameter": "板厚", "specification": "4–5 mm",
             "source": "规格表.xlsx", "quote": "外壳板厚 4–5 mm"},
            {"id": "P010", "target": "外壳", "parameter": "表面处理", "specification": "阳极氧化",
             "source": "规格表.xlsx", "quote": "表面处理为阳极氧化"},
            {"id": "P012", "target": "外壳", "parameter": "齿中心角间隔", "specification": "90°"},
        ]
        task = self.store.create(self.owner, "A", "verify-parameters", "solidworks_mcp", {
            "outputTitle": "试件", "outputFolder": str(self.root), "modelRequirements": {"parameters": parameters},
        }, "queued")

        async def build(_plan, artifact, *_args, **_kwargs):
            for path in (base, shell):
                path.write_bytes(b"verified SolidWorks model")
            artifact.parent.mkdir(parents=True)
            artifact.write_text("{}", encoding="utf-8")
            return {"files": [str(base), str(shell)], "modelChecks": [{"result": {"verdict": "pass"}}]}

        async def inspect_batch(requests, *_args, **_kwargs):
            if len(requests) == 1:
                self.assertEqual(str(shell), requests[0]["reference"]["path"])
                self.assertEqual([], requests[0]["sections"])
                if ("rays", None) not in requests[0]["extra_queries"]:
                    self.assertIn(("topology", None), requests[0]["extra_queries"])
                    return [{"model_path": str(shell), "planes": {"faces": []}}]
                name, arguments, *_ = requests[0]["extra_queries"]["rays", None]
                self.assertEqual("list_ray_hits_batch", name)
                ray, = arguments["input_data"]["rays"]
                edges = [{"point_mm": point, "center_mm": [0, 0, 0], "axis": [0, 0, 1], "radius_mm": 2,
                          "closed": False, "id": f"E{i}"}
                         for i, point in enumerate(([2, 0, 0], [0, 2, 0], [-2, 0, 0], [0, -2, 0]), 1)]
                return [{"model_path": str(shell), "topology": {"edges": {"edges": edges}},
                         "rays": [{"node": ray["node"], "status": "success", "hits": [
                             {"distance_mm": 1, "enters": True}, {"distance_mm": 7, "exits": True},
                         ]}]}]
            self.assertEqual([str(base), str(shell)], [row["reference"]["path"] for row in requests])
            self.assertTrue(all(path.is_file() for path in (base, shell)))
            self.assertTrue(all("dimensions" in row["sections"] for row in requests))
            return [{"model_path": str(base), "geometry": {"bounding_box_mm": {"size": [20.4, 10, 9]}}},
                    {"model_path": str(shell), "dimensions": [{"full_name": "D3@齿阵列", "value_deg": 360.0}]}]

        async def acceptance_model(query, _instructions, *_tools, **_kwargs):
            context = json.loads(query)
            if "reviewItems" in context:
                self.assertEqual(["failed", "missing"], [item["status"] for item in context["reviewItems"]])
                return json.dumps({"reviews": [{"requirement": item["id"], "reason": "请复核原始读数。"}
                                                for item in context["reviewItems"]]})
            current = self.store.get(self.owner, task["id"])
            self.assertEqual("verifying", current["status"])
            progress = current["acceptanceProgress"]
            self.assertTrue(progress["saved"])
            self.assertEqual(20.4, progress["rows"][0]["actual"])
            self.assertEqual("checking", progress["rows"][1]["status"])
            self.assertNotIn("P001", [r["id"] for r in context["parameters"]])
            self.assertEqual(["2"], [entry["model"] for entry in context["inventory"]])
            observations = context["inventory"][0]["readings"]
            if not any(row.get("role") == "ray_hits" for row in observations):
                ray = {"origin": [0, 0, -1], "direction": [0, 0, 1]}
                return json.dumps({"probes": [
                    {"model": "2", "requirements": ["P007", "P012"], "sections": ["circular_edges"], "rays": [ray, ray]},
                ]})
            thickness = next(row["id"] for row in observations if row.get("label", "").endswith("材料厚度"))
            return json.dumps({"calculations": [{"requirement": "P007", "operation": "read", "readings": [thickness]}],
                               "missing": [{"requirement": "P010", "reason": "未取得表面处理记录。"}]})

        with (patch.object(self.runtime, "execute_sequence", build),
              patch("solidworks_requirement_acceptance.inspect_saved_models", AsyncMock(side_effect=inspect_batch)) as batch,
              patch("solidworks_requirement_acceptance.run_react", AsyncMock(side_effect=acceptance_model)) as diagnose):
            await self.runtime.execute_task(task)
        self.assertEqual(3, diagnose.await_count)
        self.assertEqual(3, batch.await_count)
        final = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", final["status"])
        rows = final["result"]["requirementAcceptance"]
        self.assertEqual([True, False, None, True], [row["passed"] for row in rows])
        self.assertEqual(["passed", "failed", "missing", "passed"], [row["status"] for row in rows])
        self.assertEqual([20.4, 6, None, 90], [row.get("actual") for row in rows])
        self.assertEqual(["P007", "P010"], [row["id"] for row in rows if row.get("agentReview")])
        self.assertIn("未取得", rows[2]["detail"])
        self.assertEqual(rows, self.store.recovered_result(task)["requirementAcceptance"])
        self.assertIn("通过 2 项，实测不符 1 项，待复核 1 项", self.runtime.solidworks_completion_text(final))

    async def test_solidworks_acceptance_combines_bore_and_slot_probes(self):
        from solidworks_requirement_acceptance import accept_required_parameters

        part = self.root / "传动件.sldprt"
        part.write_bytes(b"solidworks part")
        parameters = [
            {"id": "P021", "parameter": "轴向键槽方位", "specification": "+X 侧"},
            {"id": "P022", "parameter": "孔轴与端面关系", "specification": "垂直"},
        ]
        hole = {"id": "F1", "role": "hole", "axis": [0, 0, 1], "axis_point_mm": [0, 0, 0],
                "radius_mm": 12, "box_mm": [-12, -12, 0, 12, 12, 34]}
        async def inspect_batch(requests, *_args, **_kwargs):
            result = {"model_path": str(part)}
            request, = requests
            if "geometry" in request["sections"]:
                return [{**result, "geometry": {"solid_body_count": 1}}]
            queries = request["extra_queries"]
            if ("topology", None) in queries:
                result["topology"] = {"faces": {"faces": [hole]}, "edges": {"edges": [
                    {"id": "E1", "center_mm": [0, 0, 0], "axis": [0, 0, 1], "radius_mm": 12, "faces": ["F1"]},
                    {"id": "E2", "center_mm": [0, 0, 34], "axis": [0, 0, 1], "radius_mm": 12, "faces": ["F1"]},
                ]}}
                result["planes"] = {"faces": [{"id": "F2", "normal": [0, 0, 1], "point_mm": [0, 0, 0]}]}
                return [result]
            rays = queries["rays", None][1]["input_data"]["rays"]
            result["rays"] = [{"node": ray["node"], "status": "success",
                               "hits": [{"enters": True, "distance_mm": 15.3 if ray["direction"][0] else 4}]}
                              for ray in rays]
            return [result]

        async def assess(query, _prompt, **_kwargs):
            context = json.loads(query)
            facts = context["inventory"][0]["readings"]
            probe = {"model": "1", "requirements": ["P021"], "sections": ["cylinders", "circular_edges"],
                     "rays": [{"origin": [13.5, 0, 11], "direction": [0, sign, 0]} for sign in (1, -1)]}
            if any(r.get("role") == "ray_hits" for r in facts):
                self.assertFalse(any(r.get("role") == "slot_side" for r in facts))
                probe["rays"].append({"origin": [0, 0, 11], "direction": [1, 0, 0]})
                return json.dumps({"probes": [probe]})
            ids = [r["id"] for r in facts if r.get("role") in {"axis", "normal"}]
            return json.dumps({"probes": [probe], "calculations": [
                {"requirement": "P022", "operation": "relation", "readings": ids}]})

        with (patch("solidworks_requirement_acceptance.inspect_saved_models", side_effect=inspect_batch) as batch,
              patch("solidworks_requirement_acceptance.run_react", assess)):
            rows = await accept_required_parameters(parameters, [part], None, None, inventory_folder=self.root)
        self.assertEqual(["passed", "passed"], [row["status"] for row in rows])
        self.assertEqual(2, len(rows[1]["evidence"]))
        last = batch.await_args.args[0][0]["extra_queries"]
        self.assertNotIn(("topology", None), last)
        self.assertEqual(1, len(last["rays", None][1]["input_data"]["rays"]))

    async def test_parallel_delivery_acceptance_includes_parts_and_assembly(self):
        assembly = self.root / "总装.sldasm"
        base = self.root / "底座.sldprt"
        requirement = {"id": "total", "target": "总装", "parameter": "实例数", "specification": "2 个"}
        part_requirement = {"id": "base", "target": "P1", "parameter": "板厚", "specification": "5 mm"}
        task = self.store.create(self.owner, "A", "verify-assembly-only", "solidworks_mcp", {
            "outputTitle": "总装", "outputFolder": str(self.root),
            "parallelBuild": {"assembly": {"filename": assembly.name}, "parts": [{"id": "P1", "filename": base.name}]},
            "modelRequirements": {"parameters": [requirement, part_requirement]},
        }, "queued")

        async def build(_task, artifact, *_args, **_kwargs):
            for path in (assembly, base):
                path.write_bytes(b"SolidWorks file")
            artifact.parent.mkdir(parents=True)
            artifact.write_text("{}", encoding="utf-8")
            return {"files": [str(base), str(assembly)],
                    "parts": [{"id": "P1", "path": str(base)}],
                    "componentVersions": {"P1": digest(base)},
                    "assemblyReference": {"path": str(assembly), "digest": digest(assembly), "parts": [str(base)]}}

        row = {**requirement, "passed": True}
        with (patch.object(self.runtime, "execute_parallel_build", build),
              patch.object(self.runtime, "accept_required_parameters", AsyncMock(return_value=[row])) as accept):
            await self.runtime.execute_task(task)
        accept.assert_awaited_once()
        self.assertEqual(([requirement, part_requirement], [str(base), str(assembly)]), accept.await_args.args[:2])
        saved = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", saved["status"])
        self.assertEqual([row], saved["result"]["requirementAcceptance"])

    async def test_solidworks_focused_retry_reuses_tool_schemas_and_repairs_plan(self):
        self.mock_route('solidworks_part')
        default_tools = set(self.app.DEFAULT_PLANNING_TOOLS)
        catalog = {
            name: {"name": name, "description": name, "schema": {
                "type": "object", "properties": {"value": {"type": "string"}} if name == "add_rectangle" else {},
                "required": ["value"] if name == "add_rectangle" else [],
            }}
            for name in (*self.app.DEFAULT_PLANNING_TOOLS, "add_rectangle")
        }
        catalog_for = AsyncMock(return_value=catalog)
        workflow_passes = []

        async def model(query, instructions, *tools, **_):
            context = json.loads(query)
            tools = {tool.__name__: tool for tool in tools}
            schemas = {item["name"] for item in context["solidworks_tool_schemas"]}
            self.assertEqual(1, instructions.count(authoring("part")))
            self.assertNotIn(authoring("drawing"), instructions)
            self.assertNotIn(authoring("recovery"), instructions)
            workflow_passes.append(context.get("plan_only_workflow"))
            self.assertNotIn("create_drawing", tools)
            self.assertNotIn("create_wps_document", tools)
            if len(workflow_passes) == 1:
                self.assertEqual(default_tools, schemas)
                self.assertEqual(set(catalog), set(context["solidworks_capabilities"]))
                found = await tools["find_solidworks_tools"](names=["verify_model", "add_rectangle"])
                self.assertEqual(["add_rectangle"], [tool["name"] for tool in found["tools"]])
                self.assertEqual(["verify_model"], found["already_provided"])
                return "planning"
            self.assertEqual(set(catalog), schemas)
            self.assertIsNone(_["max_iterations"])
            self.assertTrue({"search_workspace_files", "manage_workspace_files", "inspect_workspace_images"} <= tools.keys())
            operations = [
                {"id": "part", "tool": "create_part", "arguments": {}},
                {"id": "sketch", "tool": "add_rectangle", "arguments": {"value": 12}},
                {"id": "check", "tool": "verify_model", "arguments": {}},
            ]
            rejected = await tools["plan_solidworks_operations"]("安装板", operations)
            self.assertIn("sketch", rejected["error"])
            self.assertEqual("sketch", rejected["node"])
            self.assertEqual("add_rectangle", rejected["tool"]["name"])
            operations[1]["arguments"]["value"] = "12"
            operations[2]["depends_on"] = ["sketch"]
            revised = await tools["revise_solidworks_operations"]([
                {"node": "sketch", "operations": [operations[1]]},
                {"node": "check", "operations": [operations[2]]},
            ])
            self.assertEqual("planned", revised.get("status"), revised)
            self.assertIn("禁止把 execute_macro 或 VBA 当作原生工具的替代", instructions)
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="solidworks-catalog",
            workspace_path=str(self.root),
            messages=[{"role": "user", "content": "请用 SolidWorks 创建矩形安装板"}])
        with patch.object(self.app, "catalog_for", catalog_for), patch.object(self.app, "ability", lambda fn, *_: fn), \
             patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        catalog_for.assert_awaited_once()
        self.assertEqual([None, "SolidWorks 三维模型"], workflow_passes)
        self.assertIn("确认执行", response["text"])
        self.assertEqual("solidworks_mcp", response["engineeringTask"]["kind"])
        self.assertEqual("awaiting_confirmation", response["engineeringTask"]["status"])
        saved = response["engineeringTask"]["plan"]["operations"]
        self.assertEqual(["part", "sketch", "check"], [item["id"] for item in saved])
        self.assertEqual({"value": "12"}, saved[1]["arguments"])
        self.assertEqual(["sketch"], saved[2]["depends_on"])

    async def test_solidworks_schemas_can_be_reloaded_after_automatic_compaction(self):
        self.mock_route('solidworks_part')
        from agent_react import CONTEXT_USAGE
        from context_budget import ContextBudget
        from openjiuwen.core.foundation.llm import UserMessage

        prose = "用法与注意事项的长段说明。" * 40
        catalog = {
            name: {"name": name, "description": f"{name} 的用途。\n{prose}",
                   "schema": {"type": "object", "properties": {
                       "value": {"type": "number"}, "profile": {"type": "object", "properties": {"x": {"type": "number"}}}},
                       "required": ["value"]}}
            for name in ("create_part", "add_rectangle", "verify_model")
        }
        seen = []

        async def model(query, _instructions, *tools, **_kwargs):
            messages, measured = ContextBudget("gpt-4o").fit([UserMessage(content=query)], [])
            CONTEXT_USAGE.set(measured)
            context = json.loads(messages[0].content)
            seen.append(context["solidworks_tool_schemas"])
            self.assertEqual("请用 SolidWorks 创建矩形安装板", context["messages"][-1]["content"])
            actions = {tool.__name__: tool for tool in tools}
            if "schema" not in seen[-1][0]:
                found = await actions["find_solidworks_tools"](names=["create_part"])
                self.assertEqual(["create_part"], [tool["name"] for tool in found["tools"]])
                self.assertIn("schema", found["tools"][0])
            await actions["plan_solidworks_operations"]("安装板", [{"id": "part", "tool": "create_part"}])
            return "planned"

        async def run(compact):
            seen.clear()
            history = [{"role": "assistant", "content": " measurement" * 205_000}] if compact else []
            body = self.app.ChatRequest(user_id=self.owner, thread_id="compact", request_id=f"compact-{compact}",
                workspace_path=str(self.root), messages=[*history, {"role": "user", "content": "请用 SolidWorks 创建矩形安装板"}])
            with patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)), \
                 patch.object(self.app, "ability", lambda fn, *_: fn), \
                 patch.object(self.app, "run_react", model):
                response = await self.app.chat(body)
            return response

        full = await run(False)
        self.assertIn("schema", seen[0][0])
        compact = await run(True)
        self.assertNotIn("schema", seen[0][0])
        self.assertEqual("find_solidworks_tools", seen[0][0]["full_schema_via"])
        self.assertEqual({"value": "number"}, seen[0][0]["required_inputs"])
        self.assertLessEqual(compact["contextUsage"]["tokens"], 180_000)
        self.assertTrue(compact["contextUsage"]["compacted"])
        self.assertFalse(full["contextUsage"].get("compacted"))

    async def test_large_solidworks_plan_ignores_legacy_stage_options_and_waits_for_review(self):
        self.mock_route('solidworks_part')
        names = ("create_part", "create_extrusion", "save_as")
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}} for name in names}

        async def model(query, _instructions, *tools, **_kwargs):
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_operations")
            self.assertNotIn("solidworks_initial_complexity", json.loads(query))
            operations = [{"id": "part", "tool": "create_part"}]
            operations += [{"id": f"boss{i}", "tool": "create_extrusion"} for i in range(269)]
            operations.append({"id": "save", "tool": "save_as", "arguments": {"input_data": {
                "file_path": {"$output": "large.sldprt"},
            }}})
            result = await submit("安装板", operations, stage_goal="旧阶段描述", checkpoint_file="missing.sldprt")
            self.assertEqual({"status": "planned"}, result)
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-large",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "用 SolidWorks 拉伸复杂安装板"}])
        with patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)), \
             patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        task = response["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        plan = task["plan"]
        self.assertEqual(271, len(plan["operations"]))
        self.assertNotIn("executionPhases", plan)
        self.assertEqual(1, len(response["engineeringTasks"]))
        self.assertNotIn("分 ", response["text"])
        self.assertNotIn("modelingStage", plan)
        self.assertNotIn("checkpointFile", plan)
        self.assertEqual(["large.sldprt"], plan["outputNames"])

    async def test_multi_part_assembly_accepts_a_single_operation_graph(self):
        self.mock_route('solidworks_assembly')
        operations = []
        for name, suffix in [("base", "sldprt"), ("arm", "sldprt"), ("assembly", "sldasm")]:
            operations.append({"id": name, "tool": "create_part" if suffix == "sldprt" else "create_assembly"})
            operations.append({"id": "save_" + name, "tool": "save_file",
                               "arguments": {"input_data": {"file_path": {"$output": f"{name}.{suffix}"}}}})
        catalog = {op["tool"]: {"name": op["tool"], "description": "", "schema": {"type": "object"}}
                   for op in operations}

        async def model(_query, _instructions, *tools, **_kwargs):
            self.assertIn("不需要添加任何运动效果", _instructions)
            self.assertIn("不调用 add_mate 或 add_mates", _instructions)
            self.assertNotIn("自动装配用 insert_components、list_components 和 add_mate", _instructions)
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_operations")
            self.assertEqual({"status": "planned"}, await submit("摆臂", operations))
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-sequence", solidworks_requirement_review=True,
            workspace_path=str(self.root), messages=[{"role": "user", "content": "用 SolidWorks 创建支座、摆臂和总装"}])
        with (patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            task = (await self.app.chat(body))["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertEqual("static", task["plan"]["stageKind"])
        self.assertEqual([], task["plan"]["motionIntent"]["parameters"])
        self.assertEqual([], task["plan"]["modelRequirements"]["parameters"])
        self.assertIn("modelCheckRequest", task["plan"])
        self.assertEqual(6, len(task["plan"]["operations"]))

    async def test_chat_plans_parallel_parts_with_one_assembly_barrier(self):
        self.mock_route("solidworks_assembly", native_drawing=True)
        async def model(_query, _instructions, *tools, **_kwargs):
            self.assertIn(authoring("planning"), _instructions)
            self.assertIn(authoring("drawing"), _instructions)
            self.assertNotIn(authoring("motion"), _instructions)
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_parallel")
            result = await submit("Fixture", [
                {"id": "base", "filename": "base.sldprt", "requirements": "20 mm plate"},
                {"id": "pin", "filename": "pin.sldprt", "requirements": "10 mm pin", "quantity": 2},
            ], "Use millimetres and align the pin axes with the base holes.", {
                "filename": "fixture.sldasm", "requirements": "Install two pins.", "include_bom": True,
            })
            self.assertEqual({"status": "planned"}, result)
            return "已提交并行建模方案。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-parallel",
            workspace_path=str(self.root), messages=[{
                "role": "user", "content": "使用 SolidWorks 分阶段并行创建底座和销，完成总装及出图",
            }])
        with (patch.object(self.app, "catalog_for", AsyncMock(return_value={})),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            response = await self.app.chat(body)
        task = response["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertEqual([], task["plan"]["operations"])
        manifest = task["plan"]["parallelBuild"]
        self.assertEqual(["base", "pin"], [unit["id"] for unit in manifest["parts"]])
        self.assertTrue(manifest["assembly"]["drawing"])
        self.assertTrue(manifest["assembly"]["include_bom"])
        self.assertEqual(task["plan"]["planningConversation"], [
            {"role": "user", "content": body.messages[0].content},
        ])
        self.assertNotIn("autoAdvance", task["plan"])

    async def test_general_conversation_only_exposes_readers(self):
        self.mock_route('chat')
        async def answer(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertNotIn("solidworks_requirements", context)
            self.assertNotIn("cad_sheet", context)
            self.assertEqual("part.sldprt", context["active_model"])
            actions = {tool.name: tool.func for tool in tools}
            self.assertTrue({"search_standards", "search_workspace_files", "manage_workspace_files",
                             "inspect_drawing", "inspect_solidworks_stage", "inspect_solidworks_stages"} <= actions.keys())
            self.assertFalse({"create_drawing", "modify_drawing", "create_wps_document", "plan_solidworks_operations",
                              "create_solidworks_part", "plan_solidworks_parallel", "save_drawing_unit"} & actions.keys())
            self.assertEqual(online, "search_online" in actions)
            self.assertIn("error", await actions["manage_workspace_files"]("write", "note.txt", content="x"))
            return "已答复"

        for online, text in ((False, "你好"), (True, "如何在 SolidWorks 建模并导出 WPS 报告？"),
                             (True, "给我看看WPS文档中提到的参数")):
            body = self.app.ChatRequest(user_id=self.owner, thread_id="general", active_model="part.sldprt",
                active_dwg="drawing.dwg", workspace_path=str(self.root), web_search=online,
                messages=[{"role": "user", "content": text}])
            with patch.object(self.app, "run_react", AsyncMock(side_effect=answer)) as model:
                result = await self.app.chat(body)
            model.assert_awaited_once()
            self.assertEqual("已答复", result["text"])
            self.assertNotIn("engineeringTask", result)
        self.assertFalse((self.root / "note.txt").exists())

    async def test_parameter_document_drives_one_parallel_plan_with_independent_check_off(self):
        from openpyxl import Workbook

        names = "Bed YBeam Column Arm ZBeam YRail YBlock Saddle XBlock XRail XBeam".split()
        self.mock_route("solidworks_parallel", part_ids=names)
        request = "基于给出的参数文档帮我使用solidworks实现" + " ".join(names) + " 等的建模任务"
        book = Workbook()
        book.active.append(["代号", "长度 mm"])
        for index, name in enumerate(names):
            book.active.append([name, 100 + index])
        book.save(self.root / "参数.xlsx")

        async def plan(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertIn("solidworks_requirements", context)
            self.assertEqual(names, context["requested_part_ids"])
            self.assertIn("A12=XBeam | B12=110", context["solidworks_workspace_documents"][0]["content"])
            actions = {tool.name: tool.func for tool in tools}
            self.assertFalse({"create_drawing", "create_wps_document", "plan_solidworks_operations",
                              "create_solidworks_part"} & actions.keys())
            submit = actions["plan_solidworks_parallel"]
            parts = [{"id": name, "filename": name + ".sldprt", "requirements": f"长度 {100 + i} mm"}
                     for i, name in enumerate(names)]
            incomplete = await submit("部件", parts[:-1], "毫米")
            self.assertIn("XBeam", incomplete["error"])
            self.assertEqual({"status": "planned"}, await submit("部件", parts, "毫米"))
            return "已提交"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="gantry", request_id="eleven",
            active_dwg="drawing.dwg", workspace_path=str(self.root), messages=[{"role": "user", "content": request}])
        with (patch.object(self.app, "run_react", AsyncMock(side_effect=plan)) as model,
              patch("solidworks_model_check._ask_inspector", AsyncMock()) as review):
            result = await self.app.chat(body)
        model.assert_awaited_once()
        review.assert_not_awaited()
        task, = result["engineeringTasks"]
        self.assertEqual("solidworks_mcp", task["kind"])
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertTrue(task["plan"]["solidworksRequirementReview"])
        self.assertNotIn("modelCheckRequest", task["plan"])
        self.assertEqual(names, [row["id"] for row in task["plan"]["parallelBuild"]["parts"]])
        self.assertIsNone(task["plan"]["parallelBuild"]["assembly"])
        self.assertNotIn("DWG", result["text"])
        self.app.spawn.assert_not_called()

    async def test_parallel_parts_then_wps_uses_separate_planners_and_order(self):
        self.mock_route({"action": "solidworks_parallel", "part_ids": ["Bed", "Column"]},
                        {"action": "wps_document", "after": 0})
        calls = []

        async def plan(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            actions = {tool.name: tool.func for tool in tools}
            self.assertNotIn("create_drawing", actions)
            calls.append(context["plan_only_workflow"])
            if "plan_solidworks_parallel" in actions:
                self.assertNotIn("create_wps_document", actions)
                self.assertEqual(["Bed", "Column"], context["requested_part_ids"])
                parts = [{"id": name, "filename": f"{name}.sldprt", "requirements": "长度 100 mm"}
                         for name in context["requested_part_ids"]]
                result = await actions["plan_solidworks_parallel"]("床身和立柱", parts, "毫米")
            else:
                self.assertNotIn("plan_solidworks_operations", actions)
                self.assertEqual("床身和立柱", context["already_planned"][0]["title"])
                result = await actions["create_wps_document"]("零件规格", [
                    {"heading": "设计要求", "paragraphs": ["Bed、Column 长度均为 100 mm。"]}])
            self.assertEqual("planned", result["status"])
            return "已提交"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="mixed", request_id="batch-and-report",
            workspace_path=str(self.root), messages=[{"role": "user", "content":
                "使用 SolidWorks 建模 Bed Column，长度均为 100 mm，然后生成 WPS 说明书"}])
        with patch.object(self.app, "run_react", plan), patch.object(self.app, "WPS_ROOT", self.root):
            result = await self.app.chat(body)
        self.assertEqual(["SolidWorks 三维模型", "WPS 文档"], calls)
        parts, report = result["engineeringTasks"]
        self.assertEqual(["solidworks_mcp", "wps"], [parts["kind"], report["kind"]])
        self.assertEqual(parts["id"], report["plan"]["dependsOn"])
        self.app.spawn.assert_not_called()

    async def test_motion_and_bom_wait_for_the_new_assembly(self):
        async def plan(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            if "schema" in context:
                return json.dumps({"steps": [
                    {"action": "solidworks_assembly", "request": "用 SolidWorks 创建滑台总装"},
                    {"action": "motion_selected", "request": "添加运动", "after": 0},
                    {"action": "solidworks_drawing", "request": "生成工程图和 BOM", "after": 1, "include_bom": True},
                ]})
            self.assertEqual("solidworks_assembly", context["action"])
            self.assertNotIn("solidworks_native_drawing_requested", context)
            actions = {tool.name: tool.func for tool in tools}
            result = await actions["plan_solidworks_parallel"]("滑台", [
                {"id": "base", "filename": "base.sldprt", "requirements": "20 mm plate"},
                {"id": "rail", "filename": "rail.sldprt", "requirements": "10 mm rail"},
            ], "mm", {"filename": "fixture.sldasm", "requirements": "共享原点"})
            self.assertEqual("planned", result["status"])
            return "已提交"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="slide", request_id="assembly-motion",
            workspace_path=str(self.root), messages=[{"role": "user", "content":
                "用 SolidWorks 创建滑台总装并添加运动，然后生成工程图和 BOM"}])
        with (patch.object(self.app, "run_react", plan), patch.object(self.app, "catalog_for", AsyncMock(return_value={}))):
            result = await self.app.chat(body)
        static, motion = result["engineeringTasks"]
        self.assertEqual(static["id"], motion["plan"]["dependsOn"])
        self.assertTrue(motion["plan"]["pendingMotion"]["drawing"])
        self.assertTrue(motion["plan"]["pendingMotion"]["bom"])
        self.assertEqual("awaiting_confirmation", motion["status"])
        self.app.spawn.assert_not_called()

    async def test_new_intent_replaces_an_unanswered_clarification(self):
        messages = [self.app.Message(role="user", content="编写一份 WPS 文档"),
                    self.app.Message(role="assistant", content=self.app.WORKFLOW_CONFIRMATION + "\n文档名称？")]
        for text in ("用 SolidWorks 创建零件", "如何查看 DWG？", "你好"):
            current = self.app.Message(role="user", content=text)
            self.assertIs(current, self.app.current_request([*messages, current]))
        answer = self.app.Message(role="user", content="工程确认单答复\n报告名称：用 SolidWorks 创建零件")
        self.assertIs(messages[0], self.app.current_request([*messages, answer]))

    async def test_failed_intent_classifier_does_not_offer_write_tools(self):
        async def model(query, instructions, *tools, **kwargs):
            if "selectedFiles" in json.loads(query):
                return '{"steps":[{"action":"wps_report","request":"编造的任务"}]}'
            self.assertEqual("chat", json.loads(query)["action"])
            self.assertNotIn("create_wps_document", [tool.name for tool in tools])
            return "请补充具体要求。"
        body = self.app.ChatRequest(user_id=self.owner, thread_id="ambiguous", workspace_path=str(self.root),
            messages=[{"role": "user", "content": "帮我做一下之前提到的那个"}])
        with patch.object(self.app, "run_react", AsyncMock(side_effect=model)) as run:
            result = await self.app.chat(body)
        self.assertEqual(2, run.await_count)
        self.assertNotIn("engineeringTasks", result)

    async def test_implicit_solidworks_batch_uses_the_modeling_planner(self):
        self.mock_route("solidworks_part")
        request = "基于文档给出的参数帮我分3次完成零件的构建任务"
        analysis = AsyncMock(return_value={"parameters": [], "conditions": [], "orders": []})
        catalog = AsyncMock(side_effect=HTTPException(503, "SolidWorks MCP unavailable"))

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual("solidworks_part", json.loads(query)["action"])
            analysis.assert_awaited_once()
            actions = {tool.name: tool.func for tool in tools}
            self.assertNotIn("create_drawing", actions)
            submissions = {"create_solidworks_part", "plan_solidworks_parallel", "plan_solidworks_operations",
                           "revise_solidworks_operations"}
            self.assertTrue(submissions <= actions.keys())
            directory = await actions["find_solidworks_tools"]()
            self.assertEqual(submissions, directory["task_submission_tools"].keys())
            found = await actions["find_solidworks_tools"](names=["plan_solidworks_parallel"])
            self.assertEqual({"plan_solidworks_parallel"}, found["task_submission_tools"].keys())
            self.assertEqual([], found["unknown"])
            result = await actions["plan_solidworks_parallel"]("第一批", [
                {"id": "base", "filename": "base.sldprt", "requirements": "20 mm plate"},
                {"id": "pin", "filename": "pin.sldprt", "requirements": "10 mm pin"},
            ], "Use millimetres.")
            self.assertEqual({"status": "planned"}, result)
            return "已提交第一批建模任务单。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="implicit-sw-batch", solidworks_requirement_review=True,
            workspace_path=str(self.root), messages=[{"role": "user", "content": request}])
        with (patch.object(self.app, "plan_solidworks_requirements", analysis),
              patch.object(self.app, "catalog_for", catalog), patch.object(self.app, "run_react", model)):
            task = (await self.app.chat(body))["engineeringTask"]
        analysis.assert_awaited_once()
        catalog.assert_awaited_once()
        self.assertEqual("solidworks_mcp", task["kind"])
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertEqual([], task["plan"]["modelRequirements"]["parameters"])
        self.assertIn("modelCheckRequest", task["plan"])
        self.assertEqual(["base", "pin"], [part["id"] for part in task["plan"]["parallelBuild"]["parts"]])

    async def test_solidworks_rejects_output_path_escape_without_stage_validation(self):
        self.mock_route('solidworks_part')
        names = ("create_part", "create_extrusion", "save_as")
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}} for name in names}
        checked_followup = False

        async def model(query, _instructions, *tools, **_kwargs):
            nonlocal checked_followup
            context = json.loads(query)
            if context.get("plan_only_workflow"):
                self.assertIn("$output", context["solidworks_plan_error"])
                checked_followup = True
                return "missing"
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_operations")
            save = {"file_path": {"$output": "../source.sldprt"}}
            operations = [
                {"id": "part", "tool": "create_part"},
                {"id": "base", "tool": "create_extrusion"},
                {"id": "save", "tool": "save_as", "arguments": {"input_data": save}},
            ]
            stage = {"milestones": ["底座", "开孔"], "checkpoint_file": "阶段1.sldprt"}
            rejected = await submit("安装板", operations, **stage)
            self.assertIn("$output", rejected["error"])
            return "missing"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-output-invalid",
            workspace_path=str(self.root),
            messages=[{"role": "user", "content": "用 SolidWorks 拉伸安装板"}])
        with patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)), \
             patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        self.assertTrue(checked_followup)
        self.assertNotIn("engineeringTask", response)
        self.assertIn("$output", response["text"])

    async def test_solidworks_stage_inspection_does_not_become_a_confirmable_milestone(self):
        self.mock_route('solidworks_edit')
        base = self.root / "base.sldprt"
        gear = self.root / "gear.sldprt"
        base.write_bytes(b"saved base")
        gear.write_bytes(b"saved gear")
        first = self.store.create(self.owner, "A", "sw-first", "solidworks_mcp", {
            "outputTitle": "底座", "outputFolder": str(self.root), "operations": [
                {"id": "gear_cut", "tool": "create_cut_extrude", "arguments": {
                    "input_data": {"sketch_name": "8mm键槽"},
                }},
            ],
        })
        self.store.state(first, "completed", result={"files": [str(base), str(gear)]})
        names = ("list_features", "list_model_dimensions", "open_model", "create_cut_extrude", "save_file")
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}} for name in names}
        inspection = AsyncMock(return_value={"features": [{"name": "Boss"}], "dimensions": []})

        async def model(query, instructions, *tools, **kwargs):
            tools = {tool.__name__: tool for tool in tools}
            published = json.loads(query)["solidworks_saved_tasks"][0]
            self.assertEqual(first["id"], published["task_id"])
            candidates = await tools["inspect_solidworks_stage"](first["id"])
            self.assertEqual([str(base), str(gear)], candidates["model_paths"])
            checked = await tools["inspect_solidworks_stage"](first["id"], model_path=str(gear))
            self.assertEqual("Boss", checked["features"][0]["name"])
            self.assertEqual(str(gear), checked["model_path"])
            nodes = await tools["find_solidworks_task_nodes"](first["id"], query="键槽")
            self.assertEqual(["gear_cut"], [node["id"] for node in nodes["nodes"]])
            rejected = await tools["read_solidworks_task_logs"](first["id"], "mcp", node="gear_keyway")
            self.assertEqual(["gear_cut"], [node["id"] for node in rejected["nodes"]])
            args = {"previous_task_id": first["id"], "checkpoint_file": "finish.sldprt", "stage_goal": "加工安装孔"}
            read = {"id": "features", "tool": "list_features"}
            save = {"id": "save", "tool": "save_file", "arguments": {"input_data": {
                "file_path": {"$output": "finish.sldprt"},
            }}}
            submit = tools["plan_solidworks_operations"]
            opened = {"id": "open", "tool": "open_model", "arguments": {
                "input_data": {"file_path": {"$workspace": "base.sldprt"}},
            }}
            cut = {"id": "cut", "tool": "create_cut_extrude", "description": "切除安装孔"}
            self.assertEqual("planned", (await submit("底座开孔", [opened, read, cut, save], **args))["status"])
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-second",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "继续下一阶段"}])
        scope = {"stages": [{"title": "加工安装孔", "parts": ["finish"], "reference_parts": ["base"]}]}
        with (
            patch("solidworks_requirement_plan.run_react", AsyncMock(side_effect=[json.dumps(scope),
                json.dumps({"parameters": [], "conditions": [], "orders": []})])),
            patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
            patch.object(self.app, "inspect_saved_model", inspection),
            patch.object(self.app, "ability", lambda fn, *_: fn),
            patch.object(self.app, "run_react", model),
        ):
            response = await self.app.chat(body)
        plan = response["engineeringTask"]["plan"]
        self.assertNotIn("modelingStage", plan)
        self.assertEqual(["open", "features", "cut", "save"], [op["id"] for op in plan["operations"]])
        self.assertEqual(str(gear), inspection.await_args.args[0]["path"])

    async def test_solidworks_chat_merges_queries_for_the_same_saved_model(self):
        self.mock_route('chat')
        front, back = (self.root / name for name in ("front.sldprt", "back.sldprt"))
        for path in (front, back):
            path.write_bytes(path.name.encode())

        async def read_batch(targets, *_args, **_kwargs):
            combined = list(targets)
            self.assertEqual([str(front), str(back)], [row["reference"]["path"] for row in combined])
            self.assertEqual(["features", "dimensions"], combined[0]["sections"])
            self.assertEqual(("Boss", "Bore"), combined[0]["dimension_features"])
            return [{"model_path": item["reference"]["path"], "counts": {}} for item in combined]

        async def model(_query, _instructions, *tools, **_kwargs):
            batch = next(tool for tool in tools if tool.__name__ == "inspect_solidworks_stages")
            result = await batch([
                {"model_path": str(front), "sections": ["features"]},
                {"model_path": str(front), "dimension_features": ["Boss", "Bore"]},
                {"model_path": str(back), "sections": ["bodies", "geometry"]},
            ])
            self.assertEqual(2, len(result["models"]))
            self.assertFalse(result["notices"])
            return "已检查。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-batch-inspect",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "核对 SolidWorks 前后两个已保存零件"}])
        with (patch.object(self.app, "catalog_for", AsyncMock(return_value={})),
              patch.object(self.app, "inspect_saved_models", read_batch),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            response = await self.app.chat(body)
        self.assertIn("已检查", response["text"])

    async def test_read_only_solidworks_batch_reads_a_saved_task_once_and_reports_partial_results(self):
        self.mock_route('solidworks_batch_read')
        front, back, missing = (self.root / name for name in ("front.sldprt", "back.sldprt", "missing.sldprt"))
        for path in (front, back):
            path.write_bytes(path.name.encode())
        task = self.store.create(self.owner, "A", "sw-saved", "solidworks_mcp", {
            "outputTitle": "手柄", "outputFolder": str(self.root), "operations": [],
        })
        self.store.state(task, "completed", result={"files": [str(front), str(back), str(missing)]})
        read_batch = AsyncMock(return_value=[
            {"model_path": str(front), "geometry": {"bounding_box_mm": [20, 30, 5]}},
            {"model_path": str(back), "errors": [{"section": "geometry", "error": "模型几何读取失败"}]},
        ])

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual(task["id"], json.loads(query)["solidworks_saved_tasks"][0]["task_id"])
            self.assertIn("只提交一次 inspect_solidworks_stages", instructions)
            self.assertEqual(["search_workspace_files", "inspect_solidworks_stages"], [tool.__name__ for tool in tools])
            batch = tools[1]
            await batch(task_id=task["id"], sections=["geometry"])
            receipt = kwargs["completed"]()
            self.assertIn("包围盒 20 × 30 × 5 mm", receipt)
            duplicate = await batch(task_id=task["id"], sections=["features"])
            self.assertEqual("skipped", duplicate["status"])
            return receipt

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-inventory",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "请批量读取已保存模型的包围盒"}])
        with (patch.object(self.app, "inspect_saved_models", read_batch),
              patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model)):
            response = await self.app.chat(body)
        read_batch.assert_awaited_once()
        targets = list(read_batch.await_args.args[0])
        self.assertEqual([str(front), str(back)], [target["reference"]["path"] for target in targets])
        self.assertEqual([["geometry"], ["geometry"]], [target["sections"] for target in targets])
        self.assertIn("back.sldprt：几何未取得（模型几何读取失败）", response["text"])
        self.assertIn("missing.sldprt：找不到该 SolidWorks 零件或装配体", response["text"])

    async def test_solidworks_batch_with_explicit_assembly_keeps_planning_tools(self):
        self.mock_route('solidworks_assembly')
        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="sw-with-assembly",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "批量读取现有模型，然后继续总装"}])

        async def model(_query, _instructions, *tools, **_kwargs):
            names = {tool.__name__ for tool in tools}
            self.assertIn(authoring("assembly"), _instructions)
            self.assertNotIn(authoring("motion"), _instructions)
            self.assertIn("inspect_solidworks_stages", names)
            self.assertIn("plan_solidworks_operations", names)
            return "需要装配基准。"

        with (patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model),
              patch.object(self.app, "catalog_for", AsyncMock(return_value={}))):
            response = await self.app.chat(body)
        self.assertIn("需要装配基准", response["text"])

    async def test_chat_can_find_unselected_native_model_in_project(self):
        self.mock_route('chat')
        models = self.root / "models"
        models.mkdir()
        (models / "bracket.SLDPRT").write_bytes(b"part")
        (models / "notes.txt").write_text("notes")

        async def model(query, instructions, *tools, **kwargs):
            search = next(tool for tool in tools if tool.__name__ == "search_workspace_files")
            found = await search(extensions=[".sldprt"])
            self.assertEqual(["models/bracket.SLDPRT"], [item["path"] for item in found["files"]])
            return found["files"][0]["path"]

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", project_path=str(self.root),
            messages=[{"role": "user", "content": "找一下项目里的模型文件"}])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            result = await self.app.chat(body)
        self.assertEqual("models/bracket.SLDPRT", result["text"])

    async def test_solidworks_reads_office_search_hits_and_referenced_documents(self):
        self.mock_route('solidworks_part')
        from docx import Document
        from openpyxl import Workbook
        from solidworks_requirement_plan import REFERENCE_MARKER

        folder = self.root / "输入"
        folder.mkdir()
        word, excel = "输入/要求.docx", "输入/尺寸.xlsx"
        doc = Document()
        doc.add_heading("安装接口", 1)
        doc.add_paragraph("安装孔共 4 个")
        doc.save(self.root / word)
        book = Workbook()
        book.active.title = "底板"
        book.active["B4"], book.active["E4"], book.active["F4"] = "孔径", 16, "mm"
        book.save(self.root / excel)

        async def model(query, instructions, *tools, **kwargs):
            available = {tool.__name__: tool for tool in tools}
            self.assertNotIn("create_wps_document", available)
            self.assertIn("plan_solidworks_operations", available)
            self.assertIn("action=read", instructions)
            pages = json.loads(query)["solidworks_workspace_documents"]
            self.assertIn("安装孔共 4 个", str(pages))
            self.assertIn("B4=孔径 | E4=16 | F4=mm", str(pages))
            found = await available["search_workspace_files"](extensions=["docx", "xlsx"])
            self.assertEqual({word, excel}, {row["path"] for row in found["files"]})
            for page in pages:
                read = await available["manage_workspace_files"]("read", page["path"])
                self.assertEqual(page["content"], read["content"])
            return "已核对"

        chips = REFERENCE_MARKER + json.dumps([{"path": word}, {"path": excel}], ensure_ascii=False)
        for text, filenames in (
            ("请根据工作区的要求.docx 和尺寸.xlsx 用 SolidWorks 建模", [word, excel]),
            ("请用 SolidWorks 创建底板，参考要求.docx 和尺寸.xlsx", [word, excel]),
            ("请用 SolidWorks 创建底板" + chips, []),
            ("根据工作区里的 Word 和 Excel 用 SolidWorks 建模", []),
        ):
            body = self.app.ChatRequest(user_id=self.owner, thread_id="office", workspace_path=str(self.root), solidworks_requirement_review=True,
                workspace={"filenames": filenames}, messages=[{"role": "user", "content": text}])
            with (patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model),
                  patch.object(self.app, "catalog_for", AsyncMock(return_value={}))):
                result = await self.app.chat(body)
            self.assertFalse(result["workspaceChanged"])

    async def test_chat_reads_referenced_images_and_discovers_more_sources(self):
        self.mock_route('chat')
        from PIL import Image
        from document_sources import jpeg_data

        picture = Image.new("RGB", (48, 48), "blue")
        picture.save(self.root / "overview.png")
        folder = self.root / "diagrams"
        folder.mkdir()
        picture.save(folder / "layout.png")
        url = "https://example.org/manual"
        hit = {"url": url, "title": "Manual", "host": "example.org", "date": None, "summary": "Layout", "official": False}
        lookup = AsyncMock(return_value={"hits": [hit]})
        web_image = {"path": url, "image_url": url + "/figure.png", "image": jpeg_data(picture), "location": "布局图"}
        web_lookup = AsyncMock(return_value=([web_image], []))
        seen = []

        async def recognize(images, focus):
            seen.extend(image["path"] for image in images)
            return [{"path": image["path"], "location": image["location"], "detail": "布局",
                     "evidence": "外轮廓", "status": "observed"} for image in images]

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual("overview.png", json.loads(query)["visual_observations"][0]["path"])
            available = {tool.__name__: tool for tool in tools}
            found = await available["search_workspace_files"](query="layout", extensions=["png"])
            result = await available["inspect_workspace_images"]([found["files"][0]["path"]], "看外形")
            self.assertEqual(1, result["imagesRead"])
            await available["search_online"]("public manual")
            found_online = await available["inspect_web_images"](url, "看布局")
            self.assertEqual(1, found_online["imagesRead"])
            self.assertNotIn("savedImages", found_online)
            self.assertFalse((self.root / "外部引用").exists())
            return "已核对图片"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="reference-images", web_search=True,
                                    workspace_path=str(self.root), visual_paths=["overview.png"],
                                    messages=[{"role": "user", "content": "比较参考图和公开手册里的设备外形"}])
        with (patch.object(self.app, "ability", lambda fn, *_: fn),
              patch.object(self.app, "run_react", model), patch.object(self.app, "search_web", lookup),
              patch.object(self.app, "web_visuals", web_lookup), patch.object(self.app, "read_visual_sources", recognize)):
            result = await self.app.chat(body)
        self.assertFalse(result["workspaceChanged"])
        self.assertEqual(["overview.png", "diagrams/layout.png", url], seen)

    async def test_each_chat_stream_reports_live_activity_before_its_answer(self):
        from agent_activity import activity
        from agent_react import TEXT_STREAM

        for index in range(2):
            body = self.app.ChatRequest(user_id=self.owner, thread_id="same-thread",
                request_id=f"turn-{index}", activity_id=uuid4(), messages=[{"role": "user", "content": "继续"}])
            allow_finish = asyncio.Event()

            async def workflow(_):
                with activity("mcp", f"tool-{index}"):
                    await TEXT_STREAM.get()({"delta": f"reply-{index}"})
                    await allow_finish.wait()
                return {"text": "done"}

            stream = self.app.stream_reply(body, workflow)
            try:
                progress = json.loads(await asyncio.wait_for(anext(stream), timeout=2))
                self.assertEqual([(f"tool-{index}", "running")],
                                 [(event["name"], event["status"]) for event in progress["activity"]])
                delta = json.loads(await asyncio.wait_for(anext(stream), timeout=2))
                self.assertEqual({"delta": f"reply-{index}"}, delta)
                allow_finish.set()
                remaining = [json.loads(chunk) async for chunk in stream]
                self.assertEqual("done", remaining[-1]["final"]["text"])
                self.assertEqual("done", remaining[-2]["activity"][0]["status"])
            finally:
                await stream.aclose()

    async def test_template_stream_keeps_the_connection_open_while_the_model_is_silent(self):
        from agent_react import TEXT_STREAM

        body = self.app.WordRequest(task_id=uuid4(), instruction="整理报告", user_id=self.owner)
        allow_finish = asyncio.Event()

        async def workflow(_):
            self.assertIsNone(TEXT_STREAM.get())
            await allow_finish.wait()
            return {"verified": True}

        with patch.object(self.app, "CHAT_HEARTBEAT_SECONDS", 0.01):
            stream = self.app.stream_reply(body, workflow)
            try:
                self.assertEqual({"heartbeat": True}, json.loads(await asyncio.wait_for(anext(stream), timeout=2)))
                allow_finish.set()
                result = json.loads(await asyncio.wait_for(anext(stream), timeout=2))
                self.assertEqual({"final": {"verified": True}}, result)
            finally:
                await stream.aclose()

    async def test_solidworks_planner_rejects_legacy_resume_request(self):
        self.mock_route('solidworks_edit')
        from engineering_tasks import digest
        from solidworks_tools import prefix_digest

        base = {"id": "base", "tool": "create_extrusion", "arguments": {}, "description": "底座"}
        bad = {"id": "bad", "tool": "create_extrusion", "arguments": {}, "description": "旧轮廓"}
        failed = self.store.create(self.owner, "A", "failed-stage", "solidworks_mcp", {
            "outputTitle": "底座", "operations": [base, bad],
            "modelingStage": {"milestones": ["底座", "开孔"], "index": 0},
        })
        self.store.state(failed, "failed", error="拉伸失败", progressCheckpoint={"completed": 1, "lastStep": "base"})
        directory = self.root / "solidworks" / (failed["id"] + ".resume")
        directory.mkdir(parents=True)
        model_path = directory / "saved.sldprt"
        model_path.write_bytes(b"saved base")
        record = directory / "saved.json"
        record.write_text(json.dumps({"completed": 1, "lastStep": "base", "prefix": prefix_digest([base]),
                                     "results": {"base": {"status": "success"}},
                                     "model": {"path": str(model_path), "digest": digest(model_path)}}))
        reference = {"record": str(record), "digest": digest(record)}
        (directory / "latest.json").write_text(json.dumps(reference))
        names = ("create_extrusion", "save_file")
        catalog = {name: {"name": name, "description": "", "schema": {"type": "object"}} for name in names}

        async def model(query, instructions, *tools, **kwargs):
            submit = next(tool for tool in tools if tool.__name__ == "plan_solidworks_operations")
            result = await submit("修订底座", [
                {"id": "corrected", "tool": "create_extrusion", "description": "修剪后拉伸"},
                {"id": "save", "tool": "save_file", "arguments": {"input_data": {"file_path": {"$output": "fixed.sldprt"}}}},
            ], checkpoint_file="fixed.sldprt", resume_task_id=failed["id"])
            self.assertIn("已取消从失败任务的保存点继续执行", result["error"])
            return result["error"]

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="repair-suffix",
            workspace_path=str(self.root), messages=[{"role": "user", "content": "从保存点继续并修复拉伸"}])
        with (
            patch.object(self.app, "catalog_for", AsyncMock(return_value=catalog)),
            patch.object(self.app, "ability", lambda fn, *_: fn),
            patch.object(self.app, "run_react", model),
        ):
            response = await self.app.chat(body)
        self.assertIsNone(response.get("engineeringTask"))


    async def test_solidworks_failure_publishes_and_serves_only_the_verified_partial_model(self):
        from types import SimpleNamespace
        from engineering_tasks import digest
        from solidworks_tools import prefix_digest

        base = {"id": "base", "tool": "create_loft", "arguments": {}}
        task = self.store.create(self.owner, "A", "partial", "solidworks_mcp", {
            "outputTitle": "放样体", "outputFolder": str(self.root), "outputNames": ["final.sldprt"],
            "operations": [base, {"id": "mirror", "tool": "mirror_feature", "arguments": {}}],
        })
        artifact = self.runtime.task_artifact(task, self.root)
        folder = artifact.with_suffix(".resume")
        folder.mkdir(parents=True)
        model = folder / "saved.sldprt"
        model.write_bytes(b"verified partial model")
        record = folder / "saved.json"
        record.write_text(json.dumps({"completed": 1, "lastStep": "base", "prefix": prefix_digest([base]),
                                      "results": {"base": {"loft": {"name": "Loft1"}}},
                                      "model": {"path": str(model), "digest": digest(model)}}))
        (folder / "latest.json").write_text(json.dumps({"record": str(record), "digest": digest(record)}))

        await self.runtime.handle_failure(task, HTTPException(422, "镜像失败"), artifact, started=True)
        failed = self.store.get(self.owner, task["id"])
        self.assertEqual("failed", failed["status"])
        self.assertFalse(failed["retryable"])
        self.assertIn("镜像失败", failed["error"])
        self.assertEqual("放样体_部分成果_前1步.sldprt", failed["partialResult"]["filename"])
        self.app.publish_output.assert_awaited_once_with(model, str(self.root / "90_中间文件"), failed["partialResult"]["filename"])
        self.assertFalse(artifact.exists())
        request = SimpleNamespace(headers={}, json=AsyncMock(return_value={
            "user_id": str(self.owner), "thread_id": "A", "task_id": task["id"], "action": "partial",
        }))
        with patch.object(self.app, "authorize"):
            response = await self.runtime.file_request(request)
            self.assertEqual(model, response.path)
            model.write_bytes(b"changed")
            with self.assertRaisesRegex(HTTPException, "保存点不可用或已变化"):
                await self.runtime.file_request(request)

    async def test_saved_model_snapshot_serves_only_the_recorded_file_version(self):
        from PIL import Image

        from solidworks_snapshot import model_snapshot_path

        task = self.store.create(self.owner, "A", "saved-snapshot", "solidworks_mcp", {}, status="queued")
        artifact = self.runtime.task_artifact(task, self.root)
        artifact.parent.mkdir()
        artifact.write_text("{}")
        model = self.root / "part.sldprt"
        model.write_bytes(b"saved part")
        checksum = digest(model)
        image = model_snapshot_path(artifact, checksum)
        image.parent.mkdir()
        Image.new("RGB", (32, 24)).save(image)
        result = {"files": [str(model)], "modelSnapshots": {str(model): checksum}}
        self.store.checkpoint(task, result, artifact)
        self.store.state(task, "completed", result=result)
        request = SimpleNamespace(headers={}, json=AsyncMock(return_value={
            "user_id": str(self.owner), "thread_id": "A", "task_id": task["id"], "action": "model_snapshot",
            "preview_model": 0,
        }))
        with (patch.object(self.app, "authorize"), patch.object(self.app, "service") as service):
            response = await self.runtime.file_request(request)
            self.assertEqual(image, response.path)
            self.assertEqual("image/png", response.media_type)
            model.write_bytes(b"modified part")
            with self.assertRaises(HTTPException) as error:
                await self.runtime.file_request(request)
            self.assertEqual(404, error.exception.status_code)
            service.assert_not_called()

    async def test_batch_delivers_and_starts_continuation_before_background_check(self):
        plan = {"outputTitle": "plate", "modelCheckRequest": {"sources": [["用户", "20 mm"]]},
                "deliveryProgress": {"titles": ["plate", "rod"], "current": 1}, "outputNames": ["plate.sldprt"]}
        task = self.store.create(self.owner, "batch", "part", "solidworks_mcp", plan, status="queued")
        self.assertNotIn("modelCheckRequest", task["plan"])
        started = asyncio.Event()
        order = []

        async def check(*args, **kwargs):
            order.append("check")
            started.set()
            await asyncio.Event().wait()

        async def deliver(row):
            self.store.claim(row)
            await self.runtime.deliver(row, {"files": []})
            order.append("delivered")

        with (patch("solidworks_model_check.run_model_check", check),
              patch.object(self.runtime, "spawn_solidworks_continuation", lambda row: order.append("next")),
              patch.object(self.runtime, "execute_task", deliver)):
            await asyncio.wait_for(self.runtime.run(task), timeout=3)
            await asyncio.wait_for(started.wait(), timeout=3)
            job = self.runtime.CHECK_JOBS[task["id"]]
            self.assertEqual(["delivered", "next", "check"], order)
            self.runtime.stop_thread(self.owner, "batch")
            await asyncio.gather(job, return_exceptions=True)
            saved = self.store.get(self.owner, task["id"])
            self.assertEqual("completed", saved["status"])
            self.assertEqual("stopped", saved["modelCheck"]["status"])

    async def test_background_part_review_updates_only_delivered_batch_without_model_check(self):
        plan = {"outputTitle": "rod", "outputNames": ["rod.sldprt"], "outputFolder": str(self.root),
                "deliveryProgress": {"titles": ["plate", "rod"], "current": 2}}
        task = self.store.create(self.owner, "batch", "rod", "solidworks_mcp", plan, status="queued")
        model = self.root / "rod.sldprt"
        model.write_bytes(b"rod")
        versions = {str(model): digest(model)}

        async def build(_plan, artifact, *args, **kwargs):
            artifact.parent.mkdir(exist_ok=True)
            artifact.write_text("{}", encoding="utf-8")
            return {"files": [str(model)], "modelVersions": versions, "deferredPartReview": [{"path": str(model)}]}

        async def review(result, *args):
            self.assertEqual(str(model), result["deferredPartReview"][0]["path"])
            saved = self.store.get(self.owner, task["id"])
            self.assertEqual("completed", saved["status"])
            self.assertNotIn("deferredPartReview", saved["result"])
            self.assertEqual("running", saved["backgroundReview"])
            return {"modelSnapshots": versions}

        with (patch.object(self.runtime, "execute_sequence", build),
              patch("solidworks_tools.review_saved_parts", review)):
            await self.runtime.run(task)
            await self.runtime.CHECK_JOBS[task["id"]]
        saved = self.store.get(self.owner, task["id"])
        self.assertEqual(versions, saved["result"]["modelSnapshots"])
        self.assertNotIn("verifying", [event["status"] for event in saved["events"]])
        self.assertNotIn("modelCheck", saved)
        self.assertNotIn("backgroundReview", saved)

    async def test_batch_review_waits_for_single_worker_and_reserves_first_when_multiple(self):
        from contextlib import asynccontextmanager
        from solidworks_background import SolidWorksWorkers

        plan = {"outputTitle": "plate", "outputNames": ["plate.sldprt"],
                "deliveryProgress": {"titles": ["plate", "rod"], "current": 1}}
        task = self.store.create(self.owner, "batch", "plate", "solidworks_mcp", plan, "queued")
        workers = SolidWorksWorkers(1)

        @asynccontextmanager
        async def service(name, *, solidworks_worker):
            yield solidworks_worker

        async def finish_modeling(seconds):
            self.assertFalse(workers.active)
            self.store.state(task, "completed")

        with (patch.object(self.runtime, "WORKERS", workers), patch.object(self.app, "service", service),
              patch("engineering_runtime.asyncio.sleep", AsyncMock(side_effect=finish_modeling)) as wait):
            async with self.runtime.inspection_service(task, "solidworks") as worker:
                self.assertEqual(1, worker)
            wait.assert_awaited_once()
            await workers.set_limit(2)
            async with self.runtime.inspection_service(task, "solidworks") as worker:
                self.assertEqual(2, worker)
                self.assertNotIn(1, workers.active)

    async def test_stopping_model_check_preserves_delivery(self):
        plan = {"outputTitle": "plate", "modelCheckRequest": {"sources": [["用户", "20 mm"]]}}
        task = self.store.create(self.owner, "check", "part", "solidworks", plan, status="queued")
        started = asyncio.Event()

        async def extract(*args):
            started.set()
            await asyncio.Event().wait()

        async def deliver(row):
            self.store.claim(row)
            await started.wait()
            await self.runtime.deliver(row, {"verified": True})

        with (patch("solidworks_model_check.extract_features", extract),
              patch.object(self.runtime, "execute_task", deliver)):
            await asyncio.wait_for(self.runtime.run(task), timeout=3)
            job = self.runtime.CHECK_JOBS[task["id"]]
            saved = self.store.get(self.owner, task["id"])
            self.assertEqual("completed", saved["status"])
            self.assertEqual("running", saved["modelCheck"]["status"])
            self.runtime.stop_thread(self.owner, "check")
            await asyncio.gather(job, return_exceptions=True)
            stopped = self.store.get(self.owner, task["id"])
            self.assertEqual("stopped", stopped["modelCheck"]["status"])
            self.assertEqual(saved["result"], stopped["result"])
            self.assertEqual("completed", stopped["status"])
            self.assertNotIn("stopRequestedAt", stopped)

    async def test_stop_thread_cancels_only_its_chat_and_engineering_jobs(self):
        thread = "stop-chat"
        scope = (str(self.owner), thread)
        queued = self.store.create(self.owner, thread, "queued", "wps", {}, status="queued")
        failed = self.store.create(self.owner, thread, "failed", "solidworks_mcp", {}, status="failed")
        note_id = f"{failed['id']}:1:failure"
        self.store.change(self.owner, failed["id"], lambda row: row.update(
            continuation={"status": "planning"}, failureNotes={note_id: {"status": "pending"}}))

        chat, worker, continuation, note, other = [
            asyncio.create_task(asyncio.Event().wait()) for _ in range(5)
        ]
        try:
            with (patch.dict(self.runtime.CHAT_JOBS, {scope: {chat}, (str(self.owner), "other"): {other}}),
                  patch.dict(self.runtime.JOBS, {queued["id"]: worker}),
                  patch.dict(self.runtime.CONTINUATION_JOBS, {failed["id"]: continuation}),
                  patch.dict(self.runtime.FAILURE_NOTE_JOBS, {note_id: note})):
                body = self.runtime.TaskRequest(user_id=str(self.owner), thread_id=thread, action="stop_thread")
                self.assertCountEqual([queued["id"], failed["id"]], (await self.runtime.request(body))["stopped"])
                await asyncio.gather(chat, worker, continuation, note, return_exceptions=True)
                self.assertTrue(all(job.cancelled() for job in (chat, worker, continuation, note)))
                self.assertFalse(other.done())
                self.assertEqual("interrupted", self.store.get(self.owner, queued["id"])["status"])
                stopped = self.store.get(self.owner, failed["id"])
                self.assertEqual("stopped", stopped["continuation"]["status"])
                self.assertEqual("stopped", stopped["failureNotes"][note_id]["status"])
                self.assertEqual([], (await self.runtime.request(body))["stopped"])
        finally:
            for job in (chat, worker, continuation, note, other):
                job.cancel()
            await asyncio.gather(chat, worker, continuation, note, other, return_exceptions=True)

    async def test_terminal_solidworks_failure_generates_one_model_note_in_its_chat(self):
        from agent_activity import activity

        task = self.store.create(self.owner, "original-chat", "failure-note", "solidworks_mcp", {
            "outputTitle": "手柄", "repairProfile": "gpt-6.2-sol",
        })
        task = self.store.state(task, "queued", attempt=1)
        release = asyncio.Event()

        async def execute(task):
            with activity("step", "_repair_operation") as event:
                event["status"] = "failed"
                event["detail"] = "候选引用未通过核对"
            self.store.state(task, "failed", error="步骤 mirrorBridge 引用无效", retryable=True,
                             progressCheckpoint={"completed": 11, "lastStep": "loftBridgeHalf"})

        async def explain(facts, profile):
            await release.wait()
            self.assertEqual("gpt-6.2-sol", profile)
            self.assertEqual(1, facts["repairCount"])
            self.assertEqual("候选引用未通过核对", facts["repairs"][0]["detail"])
            self.assertTrue(facts["hasPartialModel"])
            return {"text": "镜像引用失败，已经保留前 11 步。", "model": profile}

        with (patch.object(self.runtime, "execute_task", execute),
              patch.object(self.app, "explain_solidworks_failure", explain)):
            await self.runtime.run(task)
            request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id=task["thread"])
            pending = await self.runtime.request(request)
            self.assertEqual("pending", pending["conversationNotes"][0]["status"])
            self.assertTrue(pending["tasks"][0]["failureNoteInChat"])
            job = self.runtime.FAILURE_NOTE_JOBS[pending["conversationNotes"][0]["id"]]
            release.set()
            await job
            ready = await self.runtime.request(request)
        note, = ready["conversationNotes"]
        self.assertEqual("镜像引用失败，已经保留前 11 步。", note["text"])
        self.assertEqual("failed", ready["tasks"][0]["status"])
        self.assertIsNone(self.runtime.remember_failure_note(self.store.get(self.owner, task["id"])))
        other = await self.runtime.request(self.runtime.TaskRequest(user_id=str(self.owner), thread_id="other"))
        self.assertEqual([], other["conversationNotes"])

    async def test_multi_workflow_fills_a_missing_cad_plan_and_allows_independent_confirmation(self):
        self.mock_route("cad_create", "solidworks_part")
        from workflow_intent import workflow_intent

        self.assertEqual(((), False), workflow_intent("请给我对比 AutoCAD 二维图纸和 SolidWorks 三维模型", False))
        self.assertEqual(((), False), workflow_intent("根据已有 SolidWorks 三维模型生成二维图纸", False))
        self.assertEqual(((), False), workflow_intent("参考已有DWG图纸，用SolidWorks建模", False))
        self.assertEqual((("solidworks", "cad"), True), workflow_intent(
            "需要 AutoCAD 二维图纸和 SolidWorks 三维模型，先做 3D 再做 2D。", False))
        template = self.root / "part.prtdot"
        template.write_bytes(b"part template")
        invocations = []
        started = set()
        both_started = asyncio.Event()

        async def model(query, instructions, *tools, **_):
            context = json.loads(query)
            family = context["plan_only_workflow"]
            invocations.append(family)
            tools = {tool.__name__: tool for tool in tools}
            if family not in started:
                self.assertEqual([], context["already_planned"])
                started.add(family)
                if len(started) == 2:
                    both_started.set()
                await asyncio.wait_for(both_started.wait(), 2)
                if family == "AutoCAD 二维图纸":
                    self.assertNotIn("create_solidworks_part", tools)
                    return "first pass did not submit a drawing"
            if family == "SolidWorks 三维模型":
                self.assertNotIn("create_drawing", tools)
                rejected = await tools["plan_solidworks_operations"](
                    "普通工程图", [{"id": "drawing", "tool": "create_drawing", "arguments": {}}])
                self.assertIn("AutoCAD", rejected["error"])
                await tools["create_solidworks_part"](output_title="法兰模型", outer_diameter=150, thickness=20)
            else:
                self.assertEqual("法兰模型", context["already_planned"][0]["title"])
                self.assertNotIn("create_solidworks_part", tools)
                await tools["create_drawing"](
                    entities=[{"kind": "circle", "points": [[0, 0]], "radius": 75}], output_title="法兰正视图")
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="multi-independent",
            workspace_path=str(self.root),
            messages=[{"role": "user", "content": "请同时生成二维DWG图纸和三维模型"}])
        with patch.object(self.app, "server_config", return_value=(template, [])), \
             patch.object(self.app, "part_template", return_value=template), \
             patch.object(self.app, "catalog_for", AsyncMock(return_value={})), \
             patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        drawing, part = response["engineeringTasks"]
        self.assertEqual(["create", "solidworks"], [drawing["kind"], part["kind"]])
        self.assertCountEqual(["AutoCAD 二维图纸", "SolidWorks 三维模型"], invocations[:2])
        self.assertEqual(["AutoCAD 二维图纸"], invocations[2:])
        self.assertNotIn("dependsOn", drawing["plan"])
        self.assertNotIn("dependsOn", part["plan"])
        self.assertEqual("queued", self.store.confirm(self.owner, drawing["id"], drawing["revision"])["status"])
        self.assertEqual("queued", self.store.confirm(self.owner, part["id"], part["revision"])["status"])

    async def test_multi_workflow_waits_for_the_user_specified_predecessor(self):
        self.mock_route("solidworks_part", {"action": "cad_create", "after": 0})
        template = self.root / "part.prtdot"
        template.write_bytes(b"part template")
        async def model(query, instructions, *tools, **_):
            tools = {tool.__name__: tool for tool in tools}
            if "create_drawing" in tools:
                kwargs = {"entities": [{"kind": "circle", "points": [[0, 0]], "radius": 75}], "output_title": "法兰二维图"}
                self.assertEqual("planned", (await tools["create_drawing"](**kwargs))["status"])
            else:
                await tools["create_solidworks_part"](output_title="三维法兰", outer_diameter=150, thickness=20)
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="multi-sequential",
            workspace_path=str(self.root),
            messages=[{"role": "user", "content": "先生成 SolidWorks 三维模型，完成后再生成 AutoCAD 二维图纸。"}])
        with patch.object(self.app, "server_config", return_value=(template, [])), \
             patch.object(self.app, "part_template", return_value=template), \
             patch.object(self.app, "catalog_for", AsyncMock(return_value={})), \
             patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            response = await self.app.chat(body)
        part, drawing = response["engineeringTasks"]
        self.assertEqual(["solidworks", "create"], [part["kind"], drawing["kind"]])
        self.assertEqual(part["id"], drawing["plan"]["dependsOn"])
        self.assertEqual("awaiting_confirmation", part["status"])
        self.assertEqual("awaiting_confirmation", drawing["status"])
        self.assertTrue(self.store.is_dependency_pending(drawing))
        self.store.state(part, "completed")
        self.assertFalse(self.store.is_dependency_pending(drawing))

    async def test_three_workflows_wait_for_necessary_answers_and_publish_once(self):
        self.mock_route("cad_create", {"action": "solidworks_part", "after": 0},
                        {"action": "wps_document", "after": 1})
        template = self.root / "part.prtdot"
        template.write_bytes(b"part template")
        initial = {"role": "user", "request_id": "original-request",
                   "content": "先生成 AutoCAD 二维图纸，再生成 SolidWorks 三维模型，最后编写 WPS 文档。"}
        cad_question = {"label": "外径", "prompt": "图纸外径是多少毫米？"}
        wps_question = {"label": "名称", "prompt": "设计说明书使用哪个项目名称？"}

        async def model(query, instructions, *tools, **_):
            context = json.loads(query)
            self.assertEqual(["AutoCAD 二维图纸", "SolidWorks 三维模型", "WPS 文档"], context["requested_workflows"])
            self.assertEqual("sequential", context["workflow_order"])
            tools = {tool.__name__: tool for tool in tools}
            last = context["messages"][-1]["content"]
            if "create_solidworks_part" in tools:
                await tools["create_solidworks_part"](output_title="三维法兰", outer_diameter=150, thickness=20)
            elif "create_wps_document" in tools:
                if "项目甲" in last:
                    await tools["create_wps_document"](
                        output_title="法兰说明书", sections=[{"heading": "范围", "paragraphs": ["核对外径和板厚。"]}],
                    )
                else:
                    await tools["clarify_workflows"](groups=[{"family": "wps", "questions": [wps_question, wps_question]}])
            elif "150 毫米" in last or "项目甲" in last:
                await tools["create_drawing"](
                    entities=[{"kind": "circle", "points": [[0, 0]], "radius": 75}], output_title="法兰正视图",
                )
            else:
                await tools["clarify_cad"](workflow="create", questions=[cad_question])
            return "planned"

        def body(request_id, *messages):
            return self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id=request_id,
                                        workspace_path=str(self.root), messages=[initial, *messages])

        with patch.object(self.app, "server_config", return_value=(template, [])), \
             patch.object(self.app, "part_template", return_value=template), \
             patch.object(self.app, "catalog_for", AsyncMock(return_value={})), \
             patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            first = await self.app.chat(body("original-request"))
            groups = first["workflowClarification"]["groups"]
            self.assertEqual(["cad", "solidworks", "wps"], [group["family"] for group in groups])
            self.assertEqual([1, 0, 1], [len(group["questions"]) for group in groups])
            self.assertTrue(groups[1]["ready"])
            self.assertNotIn("engineeringTasks", first)
            self.assertEqual([], self.store.list(self.owner, "A"))

            history = [{"role": "assistant", "content": first["text"]},
                       {"role": "user", "content": "外径 150 毫米"}]
            partial = await self.app.chat(body("partial", *history))
            self.assertEqual([0, 0, 1], [len(group["questions"]) for group in partial["workflowClarification"]["groups"]])
            self.assertNotIn("engineeringTasks", partial)
            self.assertEqual([], self.store.list(self.owner, "A"))

            history.extend([{"role": "assistant", "content": partial["text"]},
                            {"role": "user", "content": "工程确认单答复\n项目甲"}])
            result = await self.app.chat(body("confirmed", *history))
            retry = await self.app.chat(body("confirmed-retry", *history))

        tasks = result["engineeringTasks"]
        self.assertEqual(["create", "solidworks", "wps"], [task["kind"] for task in tasks])
        self.assertEqual([task["id"] for task in tasks], [task["id"] for task in retry["engineeringTasks"]])
        self.assertEqual(3, len(self.store.list(self.owner, "A")))
        self.assertEqual(tasks[0]["id"], tasks[1]["plan"]["dependsOn"])
        self.assertEqual(tasks[1]["id"], tasks[2]["plan"]["dependsOn"])
        self.assertEqual({"awaiting_confirmation"}, {task["status"] for task in tasks})

    async def test_existing_catalog_blocks_wait_for_confirmation_even_without_cad_keywords(self):
        self.mock_route('cad_create')
        component_id = "a" * 24
        async def catalog(body, sink, **kwargs):
            sink[component_id] = {"component_id": component_id, "name": "图例"}
            return {"total": 1, "components": [sink[component_id]]}

        async def model(query, instructions, *tools, **kwargs):
            tool = {fn.__name__: fn for fn in tools}
            await tool["search_components"]("图例")
            result = await tool["create_drawing"](output_title="库图例", entities=[
                {"kind": "block", "points": [[0, 0]], "component_id": component_id}])
            self.assertEqual("planned", result["status"], result)
            return "已准备图例。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="library-review",
            messages=[{"role": "user", "content": "在库里随便用一个组件，画一幅图"}])
        with patch.object(self.app, "components", catalog), patch.object(self.app, "ability", lambda fn, *_: fn), \
                patch.object(self.app, "run_react", model):
            result = await self.app.chat(body)
        task = result["engineeringTask"]
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertNotIn("confirmedAt", task)
        self.assertNotIn("自动执行", result["text"])
        self.app.spawn.assert_not_called()

    async def test_component_drafts_and_assembly_publish_one_reviewable_task(self):
        self.mock_route('cad_create')
        async def model(query, instructions, *tools, **_):
            tools = {tool.__name__: tool for tool in tools}
            draft = await tools["define_project_component"](
                name="测试阀体", unit="mm", ports={"out": [20, 0]}, use_in_drawing=True,
                entities=[{"kind": "circle", "points": [[0, 0]], "radius": 20}],
            )
            self.assertNotIn("error", draft)
            self.assertFalse((self.root / "compenent").exists())
            result = await tools["create_drawing"](output_title="组件装配", entities=[
                {"kind": "block", "points": [[0, 0]], "component_id": draft["component_id"]},
                {"kind": "block", "points": [[80, 0]], "component_id": draft["component_id"], "scale": 2, "angle": 1.57},
            ])
            self.assertEqual("planned", result["status"])
            return "planned"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", request_id="project-assembly",
            workspace_path=str(self.root), project_path=str(self.root),
            messages=[{"role": "user", "content": "用 AutoCAD 创建阀体组件并搭建总图"}])
        with patch.object(self.app, "ability", lambda fn, *_: fn), patch.object(self.app, "run_react", model):
            result = await self.app.chat(body)
        tasks = result["engineeringTasks"]
        self.assertEqual(1, len(tasks))
        plan = tasks[0]["plan"]
        self.assertEqual("create", tasks[0]["kind"])
        self.assertEqual(str(self.root), plan["projectRoot"])
        component, = plan["projectComponents"]
        self.assertEqual("测试阀体.dwg", component["file"])
        self.assertEqual([20, 0], list(component["ports"]["out"]))
        calls = [arguments for name, arguments in plan["calls"] if name == "component_insert"]
        self.assertEqual([component["component_id"]] * 2, [call["component_id"] for call in calls])
        self.assertEqual((2, 1.57), (calls[1]["scale"], calls[1]["angle"]))
        self.assertFalse((self.root / "compenent").exists())

    async def test_word_design_request_uses_the_active_dwg_as_read_only_source(self):
        self.mock_route("wps_document", use_active_dwg=True)
        drawing = self.root / "双筋支架.dwg"
        drawing.write_bytes(b"test drawing")
        observed = {"sourceName": drawing.name, "unitCode": 4, "layers": [],
                    "entities": [{"handle": "A1", "type": "AcDbCircle", "radius": 8}],
                    "entityCount": 1, "matchedCount": 1, "truncated": False}

        async def model(query, instructions, *tools, **kwargs):
            context = json.loads(query)
            self.assertEqual(observed, context["design_dwg"])
            self.assertNotIn("create_drawing", {tool.__name__ for tool in tools})
            await next(tool for tool in tools if tool.__name__ == "create_wps_document")(
                output_title="支架设计文档", sections=[{"heading": "图纸依据", "paragraphs": ["双筋支架.dwg，圆孔半径 8 mm。"]}],
            )
            return "planned"

        reader = AsyncMock(return_value=observed)
        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", workspace_path=str(self.root),
            active_dwg=drawing.name, messages=[{"role": "user", "content": "请你帮我撰写一份设计文档，要求给出word文档"}])
        with patch.object(self.app, "WPS_ROOT", self.root), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "inspect_cad_workflow", reader), patch.object(self.app, "ability", lambda fn, *_: fn):
            result = await self.app.chat(body)
        reader.assert_awaited_once_with(self.app.service, self.app.tool, self.app.DATA, drawing, max_entities=160)
        self.assertEqual("wps", result["engineeringTask"]["kind"])
        self.assertEqual("支架设计文档", result["engineeringTask"]["plan"]["outputTitle"])
        self.assertEqual(b"test drawing", drawing.read_bytes())

    async def test_document_request_streams_status_instead_of_document_body(self):
        self.mock_route('wps_document')
        from agent_react import TEXT_STREAM
        from wps_document_workflow import requests_document

        self.assertTrue(requests_document("请编制一份设备点检技术方案"))
        self.assertFalse(requests_document("请问如何生成 WPS 报告？"))
        self.assertFalse(requests_document("用代码生成 DOCX 文件"))
        self.assertFalse(requests_document("请写一份说明，只在对话框里显示，不用生成文件"))

        async def model(query, instructions, *tools, **kwargs):
            self.assertIsNone(TEXT_STREAM.get())
            self.assertNotIn("create_drawing", {tool.__name__ for tool in tools})
            result = await next(tool for tool in tools if tool.__name__ == "create_wps_document")(
                output_title="点检说明", sections=[{"heading": "范围", "paragraphs": ["正文放在文件内。"]}],
            )
            self.assertEqual("planned", result["status"])
            return "正文放在文件内。"

        body = self.app.ChatRequest(user_id=self.owner, thread_id="A", workspace_path=str(self.root), stream=True,
            messages=[{"role": "user", "content": "请生成一份点检说明书并导出 WPS 文档。"}])
        with patch.object(self.app, "WPS_ROOT", self.root), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "ability", lambda fn, *_: fn):
            frames = [json.loads(chunk) async for chunk in self.app.stream_reply(body, self.app.chat)]

        self.assertEqual(1, len(frames))
        final = frames[0]["final"]
        self.assertNotIn("正文放在文件内", final["text"])
        task = final["engineeringTask"]
        self.assertEqual("wps", task["kind"])
        self.assertEqual("正文放在文件内。", task["plan"]["documentSections"][0]["paragraphs"][0])
        self.assertFalse(Path(task["plan"]["documentPath"]).exists())

    async def test_document_report_uses_the_attachment_source_and_saves_only_after_confirmation(self):
        self.mock_route('wps_report')
        from docx import Document

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual([{"id": 1, "path": "上传/规格.xlsx", "location": "孔表"}],
                             json.loads(query)["document_sources"])
            await next(tool for tool in tools if tool.__name__ == "create_document_report")(
                output_title="安装孔核对表",
                rows=[{"item": "孔径", "finding": "Ø16 mm", "source_id": 1, "status": "明确"}],
            )
            return "planned"

        body = self.app.ChatRequest(
            user_id=self.owner, thread_id="A", workspace_path=str(self.root),
            messages=[{"role": "user", "content": "把规格附件做成 Word 核对表"}],
            workspace={"files": [{"path": "上传/规格.xlsx", "content": "[孔表]\n孔径 | Ø16 mm"}]},
        )
        with patch.object(self.app, "WPS_ROOT", self.root), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "ability", lambda fn, *_: fn):
            task = (await self.app.chat(body))["engineeringTask"]
        path = Path(task["plan"]["documentPath"])
        self.assertEqual("queued", task["status"])
        self.assertFalse(path.exists())

        @asynccontextmanager
        async def service(name):
            self.assertEqual("wps", name)
            yield object()

        document = Document()

        async def tool(client, tool_name, *, params):
            match params["operation"]:
                case "create":
                    return {"full_name": "Untitled"}
                case "insert":
                    document.add_paragraph(params["text"].rstrip("\r"))
                case "add":
                    table = document.add_table(rows=0, cols=4)
                    for values in params["data"]:
                        for cell, value in zip(table.add_row().cells, values):
                            cell.text = value
                case "save":
                    document.save(params["file_path"])
                    return {"full_name": params["file_path"]}
                case "export_pdf":
                    raise HTTPException(502, "No preview")
                case "close":
                    return {}
                case other:
                    self.fail(f"Unexpected WPS operation {other}")

        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id="A", task_id=task["id"], action="confirm")
        with patch.object(self.app, "service", service), patch.object(self.app, "tool", tool):
            await self.runtime.request(request)
            await self.runtime.JOBS[task["id"]]
        completed = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", completed["status"])
        self.assertTrue(completed["result"]["verified"])
        self.assertEqual("上传/规格.xlsx · 孔表", Document(path).tables[0].cell(1, 2).text)


if __name__ == '__main__':
    unittest.main()
