"""Model profiles for the local ReAct service."""

import os
from pathlib import Path

from dotenv import load_dotenv

from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

load_dotenv(Path(__file__).with_name(".env.agent.local"))

DEFAULT_MODEL = os.getenv("ENGINEER_AGENT_MODEL", "gpt-6.1-sol")
PROFILES = {
    "gpt-6.1-sol": ("OpenAI", "https://synai996.space/v1", "ENGINEER_GATEWAY_API_KEY"),
    "gpt-6.2-sol": ("OpenAI", "https://synai996.space/v1", "ENGINEER_GATEWAY_API_KEY"),
    "deepseek-flash": ("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "qwen3.8-flash": (
        "DashScope",
        os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        "DASHSCOPE_API_KEY",
    ),
}


def model_configs(name: str):
    provider, url, key_name = PROFILES[name]
    key = os.getenv(key_name)
    if not key:
        raise ValueError(f"{name} 尚未配置服务端密钥（{key_name}）。")
    request = ModelRequestConfig(
        model=name,
        reasoning={"mode": "disabled"} if provider in {"DeepSeek", "DashScope"} else None,
    )
    client = ModelClientConfig(client_provider=provider, api_base=url, api_key=key, timeout=40, verify_ssl=True)
    return client, request
