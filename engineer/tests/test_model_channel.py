import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from starlette.exceptions import HTTPException

from agent_backend import ChatRequest, health, http_error, replan_solidworks_task, stream_reply
from agent_models import GPT_GATEWAY_URL, REQUEST_MODEL, REQUEST_REASONING_EFFORT, available_models, model_configs
from agent_react import (PLANNING_DEADLINE, ModelChannelUnavailable, ModelTemporarilyUnavailable, NoInputs, PlanningTimeout,
                         RepeatedToolArgumentsRail, Runner, ability, run_react)
from openjiuwen.core.foundation.llm import AssistantMessage, AssistantMessageChunk, Model, ToolCall
from agent_activity import activity_unit, capture
from openjiuwen.core.foundation.llm.utils.responses_transport import OpenAIAccountResponsesTransport
from openjiuwen.core.foundation.llm.utils.responses_utils import OpenAIAccountResponsesError


class ModelChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_cad_draft_uses_model_stream_even_without_chat_deltas(self):
        async def create_drawing():
            return {"status": "planned"}

        async def stream(*_):
            yield SimpleNamespace(type="llm_output", payload={"content": "草稿中间文本"})
            yield SimpleNamespace(type="answer", payload={"output": "已规划"})

        token = REQUEST_MODEL.set("qwen4-max")
        try:
            with patch.dict("os.environ", {"QWEN4_MAX_API_KEY": "test"}), \
                 patch.object(Runner, "run_agent", AsyncMock(side_effect=AssertionError("non-stream call"))), \
                 patch.object(Runner, "run_agent_streaming", stream):
                result = await run_react("绘图", "绘图", ability(create_drawing, "规划", NoInputs))
            self.assertEqual("已规划", result)
        finally:
            REQUEST_MODEL.reset(token)

    async def test_terminal_tool_requires_owner_completion(self):
        outputs = []
        ctx = SimpleNamespace(request_force_finish=outputs.append)
        pending = {"cad","wps"}
        rail = RepeatedToolArgumentsRail(lambda: not pending)
        await rail.after_tool_call(ctx)
        pending.remove("cad")
        await rail.after_tool_call(ctx)
        self.assertEqual([], outputs)
        pending.clear()
        await rail.after_tool_call(ctx)
        self.assertEqual(1,len(outputs))
        await RepeatedToolArgumentsRail(lambda: "批量检查完成。").after_tool_call(ctx)
        self.assertEqual({"output": "批量检查完成。"}, outputs[-1])

    async def test_expired_planning_budget_is_not_a_transport_retry(self):
        async def late(_):
            token = PLANNING_DEADLINE.set(asyncio.get_running_loop().time() - 1)
            try:
                await run_react("继续规划", "")
            finally:
                PLANNING_DEADLINE.reset(token)

        request = ChatRequest(user_id=uuid4(), messages=[{"role": "user", "content": "画一张二维 CAD 工程图"}])
        frames = [json.loads(frame) async for frame in stream_reply(request, late)]
        self.assertEqual([{"final": {"error": PlanningTimeout().detail, "retryable": False}}], frames)

    async def test_quiet_planning_stream_sends_heartbeat_before_the_result(self):
        complete = asyncio.Event()

        async def plan(_):
            await complete.wait()
            return {"text": "任务单已生成"}

        request = ChatRequest(user_id=uuid4(), messages=[{"role": "user", "content": "画一张二维 CAD 工程图"}])
        stream = stream_reply(request, plan)
        with patch("agent_backend.CHAT_HEARTBEAT_SECONDS", 0.01):
            try:
                self.assertEqual({"heartbeat": True}, json.loads(await asyncio.wait_for(anext(stream), 1)))
                complete.set()
                frames = [json.loads(frame) async for frame in stream]
                self.assertEqual({"final": {"text": "任务单已生成"}}, frames[-1])
            finally:
                await stream.aclose()

    async def test_repeated_complete_tool_arguments_are_used_once(self):
        same = SimpleNamespace(arguments='{"query":"门"}{"query":"门"}')
        different = SimpleNamespace(arguments='{"query":"门"}{"query":"窗"}')
        valid = SimpleNamespace(arguments='{"query":"门"}')
        ctx = SimpleNamespace(inputs=SimpleNamespace(response=SimpleNamespace(tool_calls=[same, different, valid])))
        await RepeatedToolArgumentsRail().after_model_call(ctx)
        self.assertEqual('{"query":"门"}', same.arguments)
        self.assertEqual('{"query":"门"}{"query":"窗"}', different.arguments)
        self.assertEqual('{"query":"门"}', valid.arguments)

    def test_qwen4_max_uses_an_independent_connection(self):
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": "flash", "QWEN4_MAX_API_KEY": "max"}):
            flash, _ = model_configs("qwen3.8-flash")
            flagship, request = model_configs("qwen4-max")
            self.assertIn("qwen4-max", available_models())
        self.assertEqual("DashScope", flash.client_provider)
        self.assertEqual("OpenAI", flagship.client_provider)
        self.assertNotEqual(flash.api_base, flagship.api_base)
        self.assertNotEqual(flash.api_key, flagship.api_key)
        self.assertEqual("qwen4-max", request.model_name)

    def test_kimi_models_share_qwen4_max_gateway(self):
        with patch.dict("os.environ", {"QWEN4_MAX_API_KEY": "shared"}, clear=True):
            flagship, _ = model_configs("qwen4-max")
            for name in ("kimi-k3", "kimi-k3.1-pro"):
                with self.subTest(model=name):
                    self.assertIn(name, available_models())
                    client, request = model_configs(name)
                    self.assertEqual(flagship.client_provider, client.client_provider)
                    self.assertEqual(flagship.api_base, client.api_base)
                    self.assertEqual(flagship.api_key, client.api_key)
                    self.assertEqual(name, request.model_name)

    def test_responses_mode_applies_to_the_affected_gateway_only(self):
        with patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test", "DASHSCOPE_API_KEY": "test"}):
            gpt, _ = model_configs("gpt-6.2-sol")
            qwen, _ = model_configs("qwen3.8-flash")
        self.assertEqual("responses", gpt.api_mode)
        self.assertNotEqual("responses", qwen.api_mode)
        for url, mode in ((GPT_GATEWAY_URL + "/", "responses"), ("https://custom.example/v1", None)):
            token = REQUEST_MODEL.set({"url": url, "name": "gpt-6.1-sol", "key": "test"})
            try:
                config, _ = model_configs("gpt-6.1-sol")
                self.assertEqual(mode, config.api_mode)
            finally:
                REQUEST_MODEL.reset(token)

    async def test_chat_reasoning_choices_reach_the_responses_gateway(self):
        sent = []

        async def receive(request):
            self.assertEqual(GPT_GATEWAY_URL + "/responses", str(request.url))
            sent.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
                'event: response.output_text.delta\ndata: {"delta":"ok"}\n\n'
                'event: response.completed\ndata: {"response":{"status":"completed"}}\n\n'
            ).encode())

        async def answer(body):
            model = Model(*model_configs(body.model_profile))
            with patch.object(OpenAIAccountResponsesTransport, "_make_client", return_value=httpx.AsyncClient(
                transport=httpx.MockTransport(receive),
            )):
                return {"text": (await model.invoke("测试")).content}

        with patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test", "QWEN4_MAX_API_KEY": "test"}):
            caps = json.loads((await health(None)).body)["reasoningEfforts"]
            self.assertEqual(["low", "medium", "high", "xhigh"], caps["gpt-6.2-sol"])
            self.assertNotIn("qwen4-max", caps)
            for effort in [*caps["gpt-6.2-sol"], None]:
                body = ChatRequest(user_id=uuid4(), model_profile="gpt-6.2-sol", reasoning_effort=effort,
                                   messages=[{"role": "user", "content": "测试"}])
                frames = [json.loads(frame) async for frame in stream_reply(body, answer)]
                self.assertEqual({"final": {"text": "ok"}}, frames[-1])
                self.assertEqual({"effort": effort} if effort else None, sent[-1].get("reasoning"))
            unsupported = body.model_copy(update={"model_profile": "qwen4-max", "reasoning_effort": "high"})
            frames = [json.loads(frame) async for frame in stream_reply(unsupported, answer)]
            self.assertEqual("所选模型不支持此推理强度。", frames[-1]["final"]["error"])
            self.assertEqual(5, len(sent))

    async def test_solidworks_continuation_restores_saved_reasoning_effort(self):
        task = {"owner": uuid4(), "thread": "initial", "status": "completed", "plan": {
            "outputTitle": "第一阶段", "outputFolder": "test", "outputNames": [],
            "operations": [{"id": "last", "tool": "save"}],
            "deliveryProgress": {"current": 1, "titles": ["第一阶段", "第二阶段"]},
            "repairProfile": "gpt-6.2-sol", "reasoningEffort": "xhigh",
        }}

        async def plan(*args, **kwargs):
            return REQUEST_MODEL.get(), REQUEST_REASONING_EFFORT.get()

        with (patch("agent_backend.task_artifact", return_value=Path("test.sldprt")),
              patch("agent_backend.SolidWorksTrace") as trace,
              patch("agent_backend.chat", side_effect=plan),
              patch("agent_backend.available_models", return_value=["gpt-6.2-sol"]) as configured):
            trace.return_value.modeling_evidence.return_value = []
            self.assertEqual(("gpt-6.2-sol", "xhigh"), await replan_solidworks_task(task, []))
            configured.return_value = ["qwen4-max"]
            self.assertEqual((None, None), await replan_solidworks_task(task, []))
        self.assertIsNone(REQUEST_REASONING_EFFORT.get())

    async def test_gateway_failure_names_an_independent_profile_and_does_not_retry(self):
        with patch("agent_models.available_models", return_value=["gpt-6.2-sol", "gpt-6.1-sol", "qwen3.8-flash"]):
            error = ModelChannelUnavailable("gpt-6.2-sol", "https://synai996.space/v1")
        self.assertIn("gpt-6.1-sol 使用同一网关", error.detail)
        self.assertIn("qwen3.8-flash（百炼独立通道）", error.detail)

        async def fail(_):
            raise error from ConnectionError()

        request = ChatRequest(user_id=uuid4(), messages=[{"role": "user", "content": "画一个汽车模型"}])
        frames = [json.loads(frame) async for frame in stream_reply(request, fail)]
        self.assertEqual([{"final": {"error": error.detail, "retryable": False}}], frames)
        response = await http_error(None, error)
        self.assertEqual(503, response.status_code)
        self.assertFalse(json.loads(response.body)["retryable"])

    async def test_gateway_failure_does_not_request_a_second_chat(self):
        async def plan(body):
            return {"text": await run_react("测试", "仅测试通道")}

        request = ChatRequest(user_id=uuid4(), activity_id=uuid4(), model_profile="gpt-6.2-sol",
                              messages=[{"role": "user", "content": "画一张二维 CAD 工程图"}])
        for cause in (
            OpenAIAccountResponsesError("Service temporarily unavailable", status_code=503),
            OpenAIAccountResponsesError("Gateway timeout", status_code=524),
            OpenAIAccountResponsesError("no_available_channel"),
        ):
            with self.subTest(cause=str(cause)):
                error = RuntimeError("Model request failed")
                error.__cause__ = cause
                async def fail_stream(_model, **kwargs):
                    raise error
                    yield

                with patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test"}), \
                     patch("model_retry.DELAYS", (0, 0, 0, 0)), patch.object(Model, "stream", fail_stream):
                    frames = [json.loads(frame) async for frame in stream_reply(request, plan)]
                detail = ModelTemporarilyUnavailable("gpt-6.2-sol").detail
                model = frames[-2]["activity"][0]
                self.assertEqual(("failed", detail), (model["status"], model["detail"]))
                self.assertEqual({"error": detail, "retryable": False, "retryReason": "model"}, frames[-1]["final"])

    async def test_model_retry_retains_tool_result_and_unit(self):
        calls = []

        async def read_part():
            calls.append(1)
            return {"size": 8}

        first = AssistantMessage(content="", tool_calls=[ToolCall(id="read", type="function",
                                                                  name="read_part", arguments="{}")])
        invoke = AsyncMock(side_effect=[first, ConnectionError(), AssistantMessage(content=""),
                                        AssistantMessage(content="完成")])
        events = []
        with (patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test"}),
              patch.object(Model, "invoke", invoke), patch("model_retry.DELAYS", (0, 0, 0, 0)),
              capture(events), activity_unit("pin")):
            result = await run_react("检查", "按结果回答", ability(read_part, "读取零件", NoInputs), max_iterations=2)
        self.assertEqual("完成", result)
        self.assertEqual([1], calls)
        self.assertEqual(4, invoke.await_count)
        self.assertEqual("read", invoke.await_args.kwargs["messages"][-1].tool_call_id)
        retries = [e for e in events if e["name"] == "retry_model"]
        self.assertEqual(["pin", "pin"], [e["unit"] for e in retries])
        self.assertIn("3/5", retries[-1]["detail"])

    async def test_stream_retry_only_before_output(self):
        attempts = []

        async def stream(_model, **kwargs):
            attempts.append(1)
            if len(attempts) > 1:
                yield AssistantMessageChunk(content="已输出")
            raise ConnectionError("disconnected")

        sink = AsyncMock()
        from agent_react import TEXT_STREAM
        token = TEXT_STREAM.set(sink)
        try:
            with (patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test"}),
                  patch.object(Model, "stream", stream), patch("model_retry.DELAYS", (0, 0, 0, 0)),
                  self.assertRaises(ModelTemporarilyUnavailable)):
                await run_react("检查", "回答")
            self.assertEqual(2, len(attempts))
            sink.assert_awaited_once_with({"delta": "已输出"})
        finally:
            TEXT_STREAM.reset(token)

    async def test_model_attempt_limit_and_permanent_failure(self):
        for status, total in [(503, 5), (401, 1)]:
            invoke = AsyncMock(side_effect=OpenAIAccountResponsesError("failure", status_code=status))
            with (patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test"}),
                  patch.object(Model, "invoke", invoke), patch("model_retry.DELAYS", (0, 0, 0, 0)),
                  self.assertRaises(HTTPException) as failed):
                await run_react("检查", "回答", max_iterations=1)
            self.assertEqual(total, invoke.await_count)
            self.assertEqual(503 if status == 503 else 502, failed.exception.status_code)

    async def test_cancel_during_backoff_stops_the_request(self):
        from model_retry import request_model_text

        waiting = asyncio.Event()
        events = []
        request = AsyncMock(side_effect=ConnectionError())
        with capture(events, waiting.set):
            task = asyncio.create_task(request_model_text(request, 60))
            await asyncio.wait_for(waiting.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        request.assert_awaited_once()
        self.assertEqual("stopped", events[-1]["status"])

    async def test_retry_after_must_fit_deadline(self):
        from model_retry import request_model_text

        response = httpx.Response(429, headers={"Retry-After": "120"}, request=httpx.Request("POST", "https://example.test"))
        with self.assertRaises(httpx.HTTPStatusError) as error:
            response.raise_for_status()
        request = AsyncMock(side_effect=error.exception)
        with self.assertRaises(httpx.HTTPStatusError):
            await request_model_text(request, 60)
        request.assert_awaited_once()
