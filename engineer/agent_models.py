"""Model profiles for the local ReAct service."""

import os
from contextvars import ContextVar
from pathlib import Path
from typing import Literal, get_args
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from openjiuwen.core.foundation.llm import LLMApiMode, ModelClientConfig, ModelRequestConfig

load_dotenv(os.getenv("ENGINEER_AGENT_ENV_FILE") or Path(__file__).with_name(".env.agent.local"))

REQUEST_MODEL = ContextVar("request_model", default=None)
REQUEST_REASONING_EFFORT = ContextVar("request_reasoning_effort", default=None)
ReasoningEffort = Literal["low", "medium", "high", "xhigh"]

DEFAULT_MODEL = os.getenv("ENGINEER_AGENT_MODEL", "gpt-6.1-sol")
MODEL_TIMEOUT = 15 * 60
AGENT_TIMEOUT = MODEL_TIMEOUT
GPT_GATEWAY_URL = "https://synai996.space/v1"
GPT_GATEWAY_MODELS = {"gpt-6.1-sol", "gpt-6.2-sol"}
DASHSCOPE_PROFILE = (
    "DashScope",
    os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "DASHSCOPE_API_KEY",
)
CLAUDE_GATEWAY_PROFILE = ("OpenAI", "https://synai996.space/v1", "ENGINEER_CLAUDE_GATEWAY_API_KEY")
OPENKUN_PROFILE = ("OpenAI", os.getenv("QWEN4_MAX_BASE_URL", "https://api.openkun.xyz/v1"), "QWEN4_MAX_API_KEY")
PROFILES = {
    "gpt-6.1-sol": ("OpenAI", "https://synai996.space/v1", "ENGINEER_GATEWAY_API_KEY"),
    "gpt-6.2-sol": ("OpenAI", "https://synai996.space/v1", "ENGINEER_GATEWAY_API_KEY"),
    "claude-opus-5-5": CLAUDE_GATEWAY_PROFILE,
    "claude-sonnet-5-5": CLAUDE_GATEWAY_PROFILE,
    "deepseek-flash": ("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "qwen3.8-flash": DASHSCOPE_PROFILE,
    "qwen4-max": OPENKUN_PROFILE,
    "kimi-k3": OPENKUN_PROFILE,
    "kimi-k3.1-pro": OPENKUN_PROFILE,
}


class RequestModel(BaseModel):
    url: str = Field(max_length=2048)
    name: str = Field(max_length=250)
    key: str = Field(max_length=4096, repr=False)


def available_models():
    return [name for name, (_, _, key) in PROFILES.items() if os.getenv(key)]


def reasoning_efforts(profile):
    return get_args(ReasoningEffort) if profile in GPT_GATEWAY_MODELS else ()


def channel_unavailable_message(name, base_url):
    host = urlsplit(base_url).hostname
    configured = available_models()
    same_gateway = [other for other in configured
                    if other != name and urlsplit(PROFILES[other][1]).hostname == host]
    alternatives = [other for other in configured
                    if other != name and urlsplit(PROFILES[other][1]).hostname != host]
    message = f"{name} 所用的模型网关（{host or '当前配置'}）返回无可用通道。"
    if same_gateway:
        message += f"{'、'.join(same_gateway)} 使用同一网关。"
    if "qwen3.8-flash" in alternatives:
        message += "可在工作台左下角选择已配置的 qwen3.8-flash（百炼独立通道）后重发。"
    elif alternatives:
        message += f"可在工作台选择已配置的独立通道 {'、'.join(alternatives)} 后重发。"
    else:
        message += "请在接入设置中连接另一条模型通道，或等待当前网关恢复。"
    return message


def model_configs(name: str):
    custom = REQUEST_MODEL.get()
    if isinstance(custom, dict):
        provider, url, key, name = "OpenAI", custom["url"], custom["key"], custom["name"]
    else:
        provider, url, key_name = PROFILES[name]
        key = os.getenv(key_name)
        if not key:
            raise ValueError(f"{name} 尚未配置服务端密钥（{key_name}）。")
    api_mode = LLMApiMode.Responses if url.rstrip("/") == GPT_GATEWAY_URL and name in GPT_GATEWAY_MODELS else None
    effort = REQUEST_REASONING_EFFORT.get() if not isinstance(custom, dict) and api_mode == LLMApiMode.Responses else None
    request = ModelRequestConfig(
        model=name,
        reasoning={"effort": effort} if effort else {"mode": "disabled"} if provider in {"DeepSeek", "DashScope"} else None,
    )
    client = ModelClientConfig(client_provider=provider, api_base=url, api_key=key, timeout=MODEL_TIMEOUT,
                               verify_ssl=True, api_mode=api_mode)
    return client, request
