import json
import unittest
from unittest.mock import AsyncMock, patch

from starlette.exceptions import HTTPException

from agent_models import REQUEST_MODEL
from agent_react import CONTEXT_USAGE, TEXT_STREAM, NoInputs, ability, run_react
from context_budget import COMPACTION_TARGET, COMPACTION_THRESHOLD, CONTEXT_LIMIT, ContextBudget
from openjiuwen.core.foundation.llm import AssistantMessage, Model, ToolCall, UserMessage


class ContextBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_tool_result_is_compacted_before_next_model_call(self):
        async def read_saved_model():
            return {"result": " measurement" * (COMPACTION_THRESHOLD + 5000), "diagnostic": "孔径实测 8 mm"}

        first = AssistantMessage(content="", tool_calls=[ToolCall(id="read-1", type="function",
                                                                  name="read_saved_model", arguments="{}")])
        invoke = AsyncMock(side_effect=[first, AssistantMessage(content="已读取")])
        token = REQUEST_MODEL.set({"url": "https://example.com/v1", "name": "gpt-4o", "key": "test"})
        try:
            with patch.object(Model, "invoke", invoke):
                output = await run_react("根据已保存模型规划下一阶段", "检查结果后回答", ability(read_saved_model, "读取", NoInputs))
            self.assertEqual("已读取", output)
            self.assertEqual(2, invoke.await_count)
            sent = invoke.await_args.kwargs["messages"]
            self.assertEqual("根据已保存模型规划下一阶段", sent[1].content)
            self.assertEqual("read-1", sent[-2].tool_calls[0].id)
            self.assertEqual("read-1", sent[-1].tool_call_id)
            self.assertIn("孔径实测 8 mm", sent[-1].content)
            self.assertIn("上下文已压缩", sent[-1].content)
            self.assertGreater(CONTEXT_USAGE.get()["tokensBefore"], COMPACTION_THRESHOLD)
            self.assertLessEqual(CONTEXT_USAGE.get()["tokens"], COMPACTION_TARGET)
        finally:
            REQUEST_MODEL.reset(token)

    async def test_rejects_over_limit_input_before_calling_provider(self):
        token = REQUEST_MODEL.set({"url": "https://example.com/v1", "name": "gpt-4o", "key": "test"})
        request = " measurement" * (CONTEXT_LIMIT + 1)
        try:
            for stream in (False, True):
                with self.subTest(stream=stream):
                    sink = AsyncMock() if stream else None
                    stream_token = TEXT_STREAM.set(sink)
                    try:
                        with (patch.object(Model, "invoke") as invoke,
                              patch.object(Model, "stream") as stream_model,
                              self.assertRaises(HTTPException) as failure):
                            await run_react(request, "检查结果后回答")
                        self.assertEqual(413, failure.exception.status_code)
                        invoke.assert_not_called()
                        stream_model.assert_not_called()
                        if sink is not None:
                            sink.assert_not_called()
                    finally:
                        TEXT_STREAM.reset(stream_token)
        finally:
            REQUEST_MODEL.reset(token)

    def test_continuation_context_keeps_parameters_checkpoint_and_current_request(self):
        budget = ContextBudget("gpt-4o")
        continuation = {"next_stage_title": "装配", "saved_progress": {"lastStep": "motor"},
                        "models": ["drive.sldasm"], "previous_stage_verification": {"passing": True},
                        "nearby_operations": [{"id": "motor", "tool": "open_model",
                                               "arguments": {"details": " measurement" * (COMPACTION_THRESHOLD + 5000)}}]}
        source = {"messages": [{"role": "user", "content": "保留原装配基准"}],
                  "engineering_parameters": {"rows": [{"id": "diameter", "value": 8}]},
                  "continuation": continuation}
        messages, measured = budget.fit([UserMessage(content=json.dumps(source, ensure_ascii=False))], [])
        compacted = json.loads(messages[0].content)
        self.assertLessEqual(measured["tokens"], COMPACTION_TARGET)
        self.assertEqual(source["messages"], compacted["messages"])
        self.assertEqual(source["engineering_parameters"], compacted["engineering_parameters"])
        for key in ("next_stage_title", "saved_progress", "models", "previous_stage_verification"):
            self.assertEqual(continuation[key], compacted["continuation"][key])
        self.assertIn("上下文已压缩", compacted["continuation"]["nearby_operations"][0]["arguments_excerpt"])

    def test_threshold_excludes_exactly_200k(self):
        self.assertEqual(COMPACTION_THRESHOLD, 200_000)
        self.assertEqual(COMPACTION_TARGET, 180_000)
        self.assertEqual(CONTEXT_LIMIT, 250_000)
        budget = ContextBudget("gpt-4o")
        empty = UserMessage(content="")
        overhead = budget.measure([empty], [])["tokens"]
        message = UserMessage(content=" measurement" * (COMPACTION_THRESHOLD - overhead))
        messages = [message]
        fitted, measured = budget.fit(messages, [])
        self.assertIs(messages, fitted)
        self.assertEqual(COMPACTION_THRESHOLD, measured["tokens"])
