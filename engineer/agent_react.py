"""Create request-scoped ReAct agents with explicit engineering abilities."""

import asyncio
import json
import logging
from functools import wraps
from contextvars import ContextVar
from uuid import uuid4

from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException

from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig
from openjiuwen.core.single_agent.rail.base import AgentRail, MODEL_VISIBLE_OUTPUT_EMITTED_KEY

from agent_models import AGENT_TIMEOUT, DEFAULT_MODEL, REQUEST_MODEL, channel_unavailable_message, model_configs
from agent_activity import activity
from model_retry import EmptyModelResponse, PLANNING_DEADLINE, temporary_model_failure, wait_for_model_retry
from context_budget import CONTEXT_LIMIT, CONTEXT_LIMIT_ERROR, ContextBudget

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


class ModelRetryRail(AgentRail):
    """Retry the current LLM step only. The runner retains completed tool results."""

    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline
        self.failure = None

    async def on_model_exception(self, ctx):
        # Streaming agents may wrap exceptions in an answer with result_type=error.
        self.failure = ctx.exception
        # The runner caps finalization at one call and discards uncommitted tool chunks.
        if ctx.extra.get("_finalizing_max_iterations") or ctx.extra.get(MODEL_VISIBLE_OUTPUT_EMITTED_KEY):
            return
        if await wait_for_model_retry(ctx.exception, ctx.retry_attempt, self.deadline):
            self.failure = None
            ctx.request_retry()


class EngineeringAgent(ReActAgent):
    @staticmethod
    def _raise_for_model_response_error(message, **kwargs):
        # Enter the same retry loop before ReAct can append a synthetic user
        # message and consume another tool iteration for an empty answer.
        ReActAgent._raise_for_model_response_error(message, **kwargs)
        content = message.content.strip() if isinstance(message.content, str) else message.content
        if not message.tool_calls and not content:
            if message.finish_reason in {"content_filter", "refusal", "safety"}:
                raise ValueError("Model declined the request")
            raise EmptyModelResponse()


class PlanningTimeout(HTTPException):
    def __init__(self, model=None):
        self.model = model
        detail = (f"模型 {model} 在单次调用时限内未返回完整结果。" if model
                  else "本轮规划已达到时间上限，请查看已生成的任务单或最近一次校验结果。")
        super().__init__(504, detail)


class ModelChannelUnavailable(HTTPException):
    def __init__(self, name, base_url, upstream_status=None):
        if upstream_status is None:
            detail = channel_unavailable_message(name, base_url)
        else:
            detail = f"模型 {name} 的上游服务暂不可用（HTTP {upstream_status}）。"
        super().__init__(503, detail)


class RepeatedToolArgumentsRail(AgentRail):
    def __init__(self, completed=None):
        super().__init__()
        self.completed = completed

    async def after_tool_call(self, ctx):
        completion = self.completed() if self.completed is not None else None
        if completion:
            output = completion if isinstance(completion, str) else "任务草稿已提交，等待确认。"
            ctx.request_force_finish({"output": output})

    async def after_model_call(self, ctx):
        # Some providers repeat the complete argument object at the tail of a stream.
        for call in getattr(ctx.inputs.response, "tool_calls", None) or ():
            if not isinstance(call.arguments, str):
                continue
            arguments = call.arguments.strip()
            try:
                value, end = json.JSONDecoder().raw_decode(arguments)
            except ValueError:
                continue
            if isinstance(value, dict) and arguments[end:].strip() == arguments[:end]:
                call.arguments = arguments[:end]


class StrictInputFunction(LocalFunction):
    def __init__(self, *, card, func, input_model):
        super().__init__(card=card, func=func)
        self.input_model = input_model

    async def invoke(self, inputs, **kwargs):
        try:
            # Validate raw arguments before the SDK's coercive schema formatter.
            json.dumps(inputs, allow_nan=False)
            validated = self.input_model.model_validate(inputs)
        except ValidationError as exc:
            field = exc.errors(include_input=False, include_url=False)[0]
            location = ".".join(map(str, field["loc"]))
            message = f"工作单 JSON 校验未通过（{location or '根对象'}）。{field['msg']}"
        except (TypeError, ValueError):
            message = "工作单参数必须是合法 JSON，数值必须有限。"
        else:
            # JSON Schema loses Pydantic default_factory. Supply only missing
            # top-level defaults before the SDK can materialize them as null.
            defaults = validated.model_dump(mode="json", by_alias=True, exclude_none=True)
            return await super().invoke({**defaults, **inputs}, **kwargs)
        with activity("tool", self.name) as event:
            event.update(status="failed", detail=message[:600])
        return {"error": message}


def ability(function, description, parameters, *, strict_input=False):
    @wraps(function)
    async def observed(*args, **kwargs):
        with activity("tool", function.__name__) as event:
            result = await function(*args, **kwargs)
            if isinstance(result, dict) and result.get("error"):
                event["status"] = "failed"
                if function.__name__ in {"plan_solidworks_parallel", "plan_solidworks_operations", "revise_solidworks_operations",
                                         "submit_solidworks_unit"}:
                    event["detail"] = str(result["error"])[:600]
                if function.__name__ in {"create_drawing", "revise_drawing_plan", "patch_drawing_draft",
                                         "revise_obround_slots", "resize_hosted_opening", "revise_linked_holes"}:
                    if result.get("status") == "invalid_draft":
                        event["status"] = "rejected"
                    detail = str(result["error"])
                    event["detail"] = detail if len(detail) <= 900 else detail[:899] + "…"
            elif isinstance(result, dict) and result.get("status") == "skipped":
                event["status"] = "skipped"
                event["detail"] = result.get("message")
            return result

    card = ToolCard(
        id=uuid4().hex, name=function.__name__, description=description,
        input_params=parameters.model_json_schema(), parallel_safe=False,
    )
    if strict_input:
        return StrictInputFunction(card=card, func=observed, input_model=parameters)
    return LocalFunction(card=card, func=observed)


def _response_format(output_schema):
    if output_schema is None:
        return None
    return {"type": "json_schema", "json_schema": {
        "name": output_schema.get("title") or "structured_output", "schema": output_schema, "strict": True,
    }}


async def run_react(query, instructions, *tools, max_iterations=DEFAULT_REACT_ITERATIONS, completed=None,
                    output_schema=None):
    now = asyncio.get_running_loop().time()
    deadline = min(PLANNING_DEADLINE.get() or now + AGENT_TIMEOUT, now + AGENT_TIMEOUT)
    if deadline <= now:
        raise PlanningTimeout()
    selected = REQUEST_MODEL.get()
    model_name = selected if isinstance(selected, str) else DEFAULT_MODEL
    try:
        client, request = model_configs(model_name)
        response_format = _response_format(output_schema)
        if response_format:
            request = request.model_copy(update={"response_format": response_format})
    except (KeyError, ValueError) as exc:
        raise HTTPException(503, f"请检查本地模型配置（{model_name}）。") from exc
    agent = EngineeringAgent(card=AgentCard(
        id=uuid4().hex, name="engineering_assistant", description="工程工作台助手",
    )).configure(ReActAgentConfig(
        model_client_config=client, model_config_obj=request,
        prompt_template=[{"role": "system", "content": instructions}],
        max_iterations=max_iterations, parallel_tool_calls=False,
    ))
    budget = ContextBudget(request.model_name)
    context_usage = {}
    CONTEXT_USAGE.set(context_usage)
    context_limit_reached = False

    async def check_context(ctx):
        nonlocal context_limit_reached
        window = ctx.extra["_final_request_context_window"]
        messages, measured = budget.fit(ctx.inputs.messages, ctx.inputs.tools)
        compacted = context_usage.get("compacted", False) or measured.get("compacted", False)
        context_usage.clear()
        context_usage.update(measured, limit=CONTEXT_LIMIT, compacted=compacted)
        if measured.get("compacted"):
            logger.info("Compacted %s model context: %d -> %d input tokens (estimated)",
                        request.model_name, measured["tokensBefore"], measured["tokens"])
        if measured["tokens"] > CONTEXT_LIMIT:
            context_limit_reached = True
            logger.warning("Blocked %s model request with an estimated %d input tokens",
                           request.model_name, measured["tokens"])
            return {"output": CONTEXT_LIMIT_ERROR}
        # Project the compacted content onto this provider window. The full
        # conversation and tool results remain in the request's backing context.
        ctx.inputs.messages = messages
        window.context_messages = messages[len(window.system_messages):]
        return None

    agent.set_final_request_check(check_context)
    registered = []
    retry_rail = ModelRetryRail(deadline)
    argument_rail = RepeatedToolArgumentsRail(completed)
    timeout = asyncio.timeout_at(deadline)
    event = {}
    try:
        await agent.register_rail(retry_rail)
        await agent.register_rail(argument_rail)
        for item in tools:
            registration = Runner.resource_mgr.add_tool(item)
            if registration.is_err():
                raise RuntimeError("Engineering tool registration failed")
            registered.append(item.card.id)
            agent.ability_manager.add(item.card)
        async with timeout:
            with activity("model", request.model_name) as event:
                inputs = {"query": query, "conversation_id": uuid4().hex}
                sink = TEXT_STREAM.get()
                answer = {}
                stream_draft = any(tool.name == "create_drawing" for tool in tools)
                if sink is None and not stream_draft:
                    answer = await Runner.run_agent(agent, inputs)
                else:
                    async for chunk in Runner.run_agent_streaming(agent, inputs):
                        if sink is not None and chunk.type == "llm_output" and chunk.payload.get("content"):
                            await sink({"delta": chunk.payload["content"]})
                        elif chunk.type == "answer":
                            answer = chunk.payload
                if context_limit_reached:
                    raise HTTPException(413, CONTEXT_LIMIT_ERROR)
                output = answer.get("output")
                if answer.get("truncated_by_max_iterations") or output == "Max iterations reached without completion":
                    raise ReActIterationLimit(max_iterations)
                if answer.get("result_type") == "error":
                    if retry_rail.failure is not None:
                        raise retry_rail.failure
                    raise RuntimeError("Model stream returned an error")
                if not isinstance(output, str) or not output.strip():
                    raise ModelTemporarilyUnavailable(request.model_name)
        return output.strip()
    except HTTPException:
        raise
    except Exception as exc:
        if isinstance(exc, TimeoutError) and (timeout.expired() or retry_rail.failure is None):
            raise PlanningTimeout() from exc
        logger.error("ReAct request failed for %s (%s)", request.model_name, type(exc).__name__)
        if temporary_model_failure(exc):
            error = ModelTemporarilyUnavailable(request.model_name)
            event["detail"] = error.detail
            raise error from exc
        raise HTTPException(502, f"模型 {request.model_name} 未能完成请求，请检查服务端日志。") from exc
    finally:
        for tool_id in registered:
            Runner.resource_mgr.remove_tool(tool_id)
        await agent.unregister_rail(argument_rail)
        await agent.unregister_rail(retry_rail)
