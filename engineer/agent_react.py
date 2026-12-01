"""Create request-scoped ReAct agents with explicit engineering abilities."""

import asyncio
import logging
from uuid import uuid4

from starlette.exceptions import HTTPException

from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig

from agent_models import DEFAULT_MODEL, model_configs

logger = logging.getLogger(__name__)


def ability(function, description, parameters):
    return LocalFunction(
        card=ToolCard(
            id=uuid4().hex, name=function.__name__, description=description,
            input_params=parameters.model_json_schema(), parallel_safe=False,
        ),
        func=function,
    )


async def run_react(query, instructions, *tools):
    try:
        client, request = model_configs(DEFAULT_MODEL)
    except (KeyError, ValueError) as exc:
        raise HTTPException(503, f"请检查本地智能体模型配置（{DEFAULT_MODEL}）。") from exc
    agent = ReActAgent(card=AgentCard(
        id=uuid4().hex, name="engineering_assistant", description="工程工作台助手",
    )).configure(ReActAgentConfig(
        model_client_config=client, model_config_obj=request,
        prompt_template=[{"role": "system", "content": instructions}],
        max_iterations=4, parallel_tool_calls=False,
    ))
    registered = []
    try:
        for item in tools:
            registration = Runner.resource_mgr.add_tool(item)
            if registration.is_err():
                raise RuntimeError("Engineering tool registration failed")
            registered.append(item.card.id)
            agent.ability_manager.add(item.card)
        async with asyncio.timeout(220):
            result = await Runner.run_agent(agent, {"query": query, "conversation_id": uuid4().hex})
        output = result.get("output")
        if not isinstance(output, str) or not output.strip():
            raise RuntimeError("ReActAgent returned no text")
        return output.strip()
    except TimeoutError as exc:
        raise HTTPException(504, "智能体响应超时，请先检查成果再重试。") from exc
    except Exception as exc:
        logger.error("ReAct request failed for %s (%s)", DEFAULT_MODEL, type(exc).__name__)
        raise HTTPException(502, f"模型 {DEFAULT_MODEL} 未能完成请求，请检查服务端日志。") from exc
    finally:
        for tool_id in registered:
            Runner.resource_mgr.remove_tool(tool_id)
