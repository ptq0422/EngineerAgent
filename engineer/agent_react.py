"""Create request-scoped ReAct agents with explicit engineering abilities."""

import asyncio
import logging
import re
import ssl
from functools import wraps
from contextvars import ContextVar
from uuid import uuid4

from pydantic import BaseModel
from starlette.exceptions import HTTPException

from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig

from agent_models import AGENT_TIMEOUT, DEFAULT_MODEL, REQUEST_MODEL, model_configs
from agent_activity import activity
from context_budget import usage

logger = logging.getLogger(__name__)
TEXT_STREAM = ContextVar("text_stream", default=None)
CONTEXT_USAGE = ContextVar("context_usage", default=None)
DEFAULT_REACT_ITERATIONS = 20
EXTENDED_REACT_ITERATIONS = 30


class NoInputs(BaseModel):
    pass


class ReActIterationLimit(HTTPException):
    def __init__(self, max_iterations=DEFAULT_REACT_ITERATIONS):
        super().__init__(502, f"模型达到 {max_iterations} 轮工具调用上限，未完成请求。")


class ModelTemporarilyUnavailable(HTTPException):
    def __init__(self, model):
        super().__init__(503, f"模型 {model} 的上游服务暂时不可用。")


def temporary_model_failure(error):
    """Whether an upstream failure is worth retrying rather than reporting.

    Gateways fail in ways the SDK does not type as connection errors: a TLS
    record can break mid-stream, and Cloudflare answers 522/524 when the origin
    is slow. Those are transient too, so any 5xx counts, not just the handful
    of codes the SDK names.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if (isinstance(error, (ConnectionError, TimeoutError, ssl.SSLError))
                or type(error).__name__ in {"APIConnectionError", "APITimeoutError", "ConnectError",
                                           "ConnectTimeout", "ReadTimeout", "ReadError", "WriteError",
                                           "PoolTimeout", "RemoteProtocolError", "SSLError",
                                           "InternalServerError"}
                or re.search(r"\b(?:APIConnectionError|APITimeoutError|SSLError)\b|\bConnection error\."
                             r"|record layer failure|UNEXPECTED_EOF|SSLV3_ALERT", str(error), re.I)):
            return True
        status = getattr(error, "status_code", None)
        if isinstance(status, int) and (status in {408, 429} or 500 <= status <= 599):
            return True
        if re.search(r"(?:Error code:|API returned error)\s*(?:408|429|5\d{2})\b", str(error), re.I):
            return True
        # Some gateways wrap a transient upstream failure in a generic HTTP 400.
        if re.search(r"(?:Error code:|API returned error)\s*400\b", str(error), re.I) and re.search(
            r"""['"]message['"]\s*:\s*['"]Upstream request failed[.'"]""", str(error), re.I
        ):
            return True
        error = error.__cause__ or error.__context__ or getattr(error, "cause", None)
    return False


def ability(function, description, parameters):
    @wraps(function)
    async def observed(*args, **kwargs):
        with activity("tool", function.__name__) as event:
            result = await function(*args, **kwargs)
            if isinstance(result, dict) and result.get("error"):
                event["status"] = "failed"
                if function.__name__ in {"plan_solidworks_operations", "revise_solidworks_operations"}:
                    event["detail"] = str(result["error"])[:600]
            elif isinstance(result, dict) and result.get("status") == "skipped":
                event["status"] = "skipped"
                event["detail"] = result.get("message")
            return result

    return LocalFunction(
        card=ToolCard(
            id=uuid4().hex, name=function.__name__, description=description,
            input_params=parameters.model_json_schema(), parallel_safe=False,
        ),
        func=observed,
    )


async def run_react(query, instructions, *tools, max_iterations=DEFAULT_REACT_ITERATIONS):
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
    CONTEXT_USAGE.set(usage({"instructions": instructions, "query": query,
                             "tool_schemas": [{"name": item.card.name, "description": item.card.description,
                                               "parameters": item.card.input_params} for item in tools]}))
    try:
        for item in tools:
            registration = Runner.resource_mgr.add_tool(item)
            if registration.is_err():
                raise RuntimeError("Engineering tool registration failed")
            registered.append(item.card.id)
            agent.ability_manager.add(item.card)
        async with asyncio.timeout(AGENT_TIMEOUT):
            with activity("model", request.model_name):
                inputs = {"query": query, "conversation_id": uuid4().hex}
                sink = TEXT_STREAM.get()
                answer = {}
                if sink is None:
                    answer = await Runner.run_agent(agent, inputs)
                else:
                    async for chunk in Runner.run_agent_streaming(agent, inputs):
                        # Only forward public response text from the provider.
                        if chunk.type == "llm_output" and chunk.payload.get("content"):
                            await sink({"delta": chunk.payload["content"]})
                        elif chunk.type == "answer":
                            answer = chunk.payload
                output = answer.get("output")
                if answer.get("truncated_by_max_iterations") or output == "Max iterations reached without completion":
                    raise ReActIterationLimit(max_iterations)
                if not isinstance(output, str) or not output.strip():
                    raise ModelTemporarilyUnavailable(request.model_name)
        return output.strip()
    except TimeoutError as exc:
        raise HTTPException(504, "智能体响应超时，请先检查成果再重试。") from exc
    except (ReActIterationLimit, ModelTemporarilyUnavailable):
        raise
    except Exception as exc:
        logger.error("ReAct request failed for %s (%s)", request.model_name, type(exc).__name__)
        detail = str(exc)
        if "no_available_channel" in detail or "No available channel" in detail:
            raise ModelTemporarilyUnavailable(request.model_name) from exc
        if temporary_model_failure(exc):
            raise ModelTemporarilyUnavailable(request.model_name) from exc
        raise HTTPException(502, f"模型 {request.model_name} 未能完成请求，请检查服务端日志。") from exc
    finally:
        for tool_id in registered:
            Runner.resource_mgr.remove_tool(tool_id)
