"""DeepSeek web search and document text extraction."""

import asyncio
import logging
import os
import re
from urllib.parse import urlsplit

import httpx
from starlette.exceptions import HTTPException

from agent_activity import activity

logger = logging.getLogger(__name__)

OFFICIAL_DOMAINS = (
    "autodesk.com", "iso.org", "iec.ch", "asme.org", "astm.org", "din.de",
    "samr.gov.cn", "sac.gov.cn", "nist.gov", "skf.com", "boschrexroth.com",
    "siemens.com", "schneider-electric.com", "festo.com", "schaeffler.com",
    "misumi-ec.com", "wps.cn", "wps.com",
)


def web_host(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return parsed.hostname.lower().rstrip(".")
    except (TypeError, ValueError):
        pass
    return ""


def official_host(host):
    return any(host == domain or host.endswith("." + domain) for domain in OFFICIAL_DOMAINS)


async def deepseek_tool(operation, payload):
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        raise HTTPException(503, "联网搜索需要已配置的 DeepSeek API Key。")
    with activity("tool", {"search": "DeepSeek 联网搜索", "fetch": "DeepSeek 读取网页正文"}[operation]):
        async with httpx.AsyncClient(timeout=18, follow_redirects=False) as client:
            for attempt in range(2):
                try:
                    response = await client.post(
                        f"https://api.deepseek.com/v1/tools/{operation}",
                        headers={"Authorization": f"Bearer {key}"}, json=payload,
                    )
                    response.raise_for_status()
                    data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object")
                    return data
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    if attempt or (status not in (408, 429) and status < 500):
                        raise HTTPException(502, f"DeepSeek {operation} 接口返回 HTTP {status}。") from None
                except httpx.TransportError as exc:
                    if attempt:
                        raise HTTPException(502, "连接 DeepSeek 联网工具失败，请检查网络。") from exc
                except ValueError:
                    raise HTTPException(502, "DeepSeek 联网工具未返回有效 JSON。") from None
                await asyncio.sleep(1)


async def search_web(query):
    if not query:
        return {"error": "请输入公开搜索关键词。"}
    if re.search(r"(?i)(?:\b[a-z]:[\\/]|\\\\|file://|sk-[a-z0-9_-]{12,})", query):
        return {"error": "请改用公开关键词，搜索词不能包含本地路径或密钥。"}
    try:
        response = await deepseek_tool("search", {"query": query, "count": 5, "need_content": False})
    except HTTPException as exc:
        return {"error": exc.detail}
    hits = []
    results = response.get("results")
    if not isinstance(results, list):
        return {"error": "DeepSeek 搜索响应缺少结果列表。"}
    for row in results[:5]:
        if not isinstance(row, dict):
            continue
        url = row.get("url", "")
        host = web_host(url)
        if not host or len(url) > 2048:
            continue
        hits.append({"title": str(row.get("title") or host)[:180], "url": url, "host": host,
                     "summary": str(row.get("summary") or row.get("snippet") or "")[:1200],
                     "date": row["date"] if isinstance(row.get("date"), str) else None,
                     "official": official_host(host)})
    return {"hits": hits}


async def fetch_document(url):
    try:
        page = await deepseek_tool("fetch", {"url": url})
    except HTTPException as exc:
        cause = exc.__cause__
        logger.warning("DeepSeek 正文读取失败 url=%s: %s%s", url, exc.detail,
                       f" ({type(cause).__name__}: {cause})" if cause else "")
        return {"error": exc.detail}
    content = page.get("content")
    if not isinstance(content, str) or not content.strip():
        provider_error = page.get("error")
        if isinstance(provider_error, dict):
            provider_error = provider_error.get("message") or provider_error.get("code")
        logger.warning("DeepSeek 正文读取失败 url=%s: 响应缺少非空 content，提供方错误=%s，响应字段=%s",
                       url, str(provider_error)[:300] if provider_error else "未提供", sorted(page))
        return {"error": "来源未返回可保存的正文。"}
    return {"content": content.strip()}
