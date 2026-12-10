"""Create request-scoped ReAct agents with explicit engineering abilities."""

import asyncio
import logging
from functools import wraps
from contextvars import ContextVar
from uuid import uuid4

from pydantic import BaseModel
from starlette.exceptions import HTTPException

from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig

from agent_models import AGENT_TIMEOUT, DEFAULT_MODEL, REQUEST_MODEL, channel_unavailable_message, model_configs
from agent_activity import activity

logger = logging.getLogger(__name__)
TEXT_STREAM = ContextVar("text_stream", default=None)


class NoInputs(BaseModel):
    pass


class ReActIterationLimit(HTTPException):
    def __init__(self):
        super().__init__(502, "模型在工具调用轮次上限内未完成请求。")


class ModelChannelUnavailable(HTTPException):
    def __init__(self, name, base_url, upstream_status=None):
        if upstream_status is None:
            detail = channel_unavailable_message(name, base_url)
        else:
            detail = f"模型 {name} 的上游服务暂不可用（HTTP {upstream_status}）。"
        super().__init__(503, detail)


def ability(function, description, parameters):
    @wraps(function)
    async def observed(*args, **kwargs):
        with activity("tool", function.__name__) as event:
            result = await function(*args, **kwargs)
            if isinstance(result, dict) and result.get("error"):
                event["status"] = "failed"
                if function.__name__ == "create_drawing":
                    if result.get("status") == "invalid_draft":
                        event["status"] = "rejected"
                    detail = str(result["error"])
                    event["detail"] = detail if len(detail) <= 900 else detail[:899] + "…"
            return result

    return LocalFunction(
        card=ToolCard(
            id=uuid4().hex, name=function.__name__, description=description,
            input_params=parameters.model_json_schema(), parallel_safe=False,
        ),
        func=observed,
    )


async def run_react(query, instructions, *tools, max_iterations=4):
    selected = REQUEST_MODEL.get()
    model_name = selected if isinstance(selected, str) else DEFAULT_MODEL
    try:
        client, request = model_configs(model_name)
    except (KeyError, ValueError) as exc:
        raise HTTPException(503, f"请检查本地模型配置（{model_name}）。") from exc
    agent = ReActAgent(card=AgentCard(
        id=uuid4().hex, name="engineering_assistant", description="工程工作台助手",
    )).configure(ReActAgentConfig(
        model_client_config=client, model_config_obj=request,
        prompt_template=[{"role": "system", "content": instructions}],
        max_iterations=max_iterations, parallel_tool_calls=False,
    ))
    registered = []
    event = {}
    try:
        for item in tools:
            registration = Runner.resource_mgr.add_tool(item)
            if registration.is_err():
                raise RuntimeError("Engineering tool registration failed")
            registered.append(item.card.id)
            agent.ability_manager.add(item.card)
        async with asyncio.timeout(AGENT_TIMEOUT):
            with activity("model", request.model_name) as event:
                inputs = {"query": query, "conversation_id": uuid4().hex}
                sink = TEXT_STREAM.get()
                answer = {}
                if sink is None:
                    answer = await Runner.run_agent(agent, inputs)
                else:
                    async for chunk in Runner.run_agent_streaming(agent, inputs):
                        if chunk.type == "llm_output" and chunk.payload.get("content"):
                            await sink({"delta": chunk.payload["content"]})
                        elif chunk.type == "answer":
                            answer = chunk.payload
                output = answer.get("output")
                if answer.get("truncated_by_max_iterations") or output == "Max iterations reached without completion":
                    raise ReActIterationLimit()
                if not isinstance(output, str) or not output.strip():
                    raise RuntimeError("ReActAgent returned no text")
        return output.strip()
    except TimeoutError as exc:
        raise HTTPException(504, "智能体响应超时，请先检查成果再重试。") from exc
    except ReActIterationLimit:
        raise
    except Exception as exc:
        logger.error("ReAct request failed for %s (%s)", request.model_name, type(exc).__name__)
        detail = str(exc).casefold()
        if any(marker in detail for marker in ("get_channel_failed", "no_available_channel", "no available channel")):
            raise ModelChannelUnavailable(request.model_name, client.api_base) from exc
        cause = exc
        for _ in range(5):
            if cause is None:
                break
            upstream_status = getattr(cause, "status_code", None)
            if upstream_status in {502, 503, 504}:
                error = ModelChannelUnavailable(request.model_name, client.api_base, upstream_status)
                event["detail"] = error.detail
                raise error from exc
            cause = cause.__cause__
        raise HTTPException(502, f"模型 {request.model_name} 未能完成请求，请检查服务端日志。") from exc
    finally:
        for tool_id in registered:
            Runner.resource_mgr.remove_tool(tool_id)
