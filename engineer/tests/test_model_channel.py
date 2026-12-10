import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from agent_backend import ChatRequest, http_error, stream_reply
from agent_activity import track
from agent_models import GPT_GATEWAY_URL, REQUEST_MODEL, available_models, model_configs
from agent_react import ModelChannelUnavailable, Runner, run_react
from openjiuwen.core.foundation.llm.utils.responses_utils import OpenAIAccountResponsesError


class ModelChannelTests(unittest.IsolatedAsyncioTestCase):
    def test_qwen4_max_reuses_the_existing_dashscope_connection(self):
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": "test"}):
            flash, _ = model_configs("qwen3.8-flash")
            flagship, request = model_configs("qwen4-max")
            self.assertIn("qwen4-max", available_models())
        self.assertEqual(flash.client_provider, flagship.client_provider)
        self.assertEqual(flash.api_base, flagship.api_base)
        self.assertEqual(flash.api_key, flagship.api_key)
        self.assertEqual("qwen4-max", request.model_name)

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

    async def test_responses_gateway_503_is_visible_in_model_activity(self):
        error = RuntimeError("Model request failed")
        error.__cause__ = OpenAIAccountResponsesError("Service temporarily unavailable", status_code=503)
        token = REQUEST_MODEL.set("gpt-6.2-sol")
        try:
            with patch.dict("os.environ", {"ENGINEER_GATEWAY_API_KEY": "test"}), \
                 patch.object(Runner, "run_agent", AsyncMock(side_effect=error)), track(uuid4(), uuid4()) as events:
                with self.assertRaises(ModelChannelUnavailable) as result:
                    await run_react("测试", "仅测试通道")
            self.assertIn("HTTP 503", result.exception.detail)
            self.assertEqual("failed", events[0]["status"])
            self.assertEqual(result.exception.detail, events[0]["detail"])
        finally:
            REQUEST_MODEL.reset(token)
