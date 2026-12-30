"""Adapt openJiuwen web tools to the workbench's source and excerpt contracts."""

import asyncio
import ipaddress
import logging
import os
import re
import socket
from functools import cache
from urllib.parse import urlsplit

import aiohttp
from openjiuwen.harness.tools.web import WebFetchWebpageTool, WebFreeSearchTool, create_web_tools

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
        if (parsed.scheme == "https" and parsed.hostname and parsed.port in (None, 443)
                and parsed.username is None and parsed.password is None):
            return parsed.hostname.lower().rstrip(".")
    except (TypeError, ValueError):
        pass
    return ""


def official_host(host):
    return any(host == domain or host.endswith("." + domain) for domain in OFFICIAL_DOMAINS)


@cache
def configured_tools():
    tools = create_web_tools()
    fetch = next(tool for tool in tools if isinstance(tool, WebFetchWebpageTool))
    searches = [tool for tool in tools if tool is not fetch]
    if not any(name in os.environ for name in ("FREE_SEARCH_BING_ENABLED", "FREE_SEARCH_DDG_ENABLED")):
        searches.append(WebFreeSearchTool(enabled_engines=("bing",)))
    return searches, fetch


def search_hits(rows):
    hits = {}
    for row in rows:
        url = row.get("url")
        if not isinstance(url, str) or len(url) > 2048 or url in hits:
            continue
        host = web_host(url)
        if not host:
            continue
        hits[url] = {
            "title": str(row.get("title") or host)[:180], "url": url, "host": host,
            "summary": str(row.get("summary") or row.get("snippet") or "")[:1200],
            "date": row.get("date") if isinstance(row.get("date"), str) else None,
            "official": official_host(host),
            "relevance": row.get("relevance", "uncertain"),
        }
        if len(hits) == 5:
            break
    return list(hits.values())


async def search_web(query):
    query = query.strip()
    if not query:
        return {"error": "请输入公开搜索关键词。"}
    if re.search(r"(?i)(?:\b[a-z]:[\\/]|\\\\|file://|sk-[a-z0-9_-]{12,})", query):
        return {"error": "请改用公开关键词，搜索词不能包含本地路径或密钥。"}
    searches, _ = configured_tools()
    if not searches:
        return {"error": "未启用搜索源。请启用 FREE_SEARCH_BING_ENABLED 或配置 openJiuwen 搜索服务。"}
    inputs = {"query": query, "max_results": 5, "timeout_seconds": 18}
    with activity("tool", "openJiuwen 联网搜索") as event:
        for tool in searches:
            try:
                async with asyncio.timeout(36):
                    result = await tool.invoke(inputs, structured=True)
            except (TimeoutError, aiohttp.ClientError, OSError) as exc:
                logger.warning("%s 搜索失败 (%s)", type(tool).__name__, type(exc).__name__)
                continue
            if isinstance(result, dict):
                hits = search_hits(result["results"])
                if hits:
                    event.update(detail=f"{result['provider']} · {len(hits)} 条来源")
                    return {"hits": hits, "provider": result["provider"]}
            else:
                logger.warning("%s 未返回可用来源", type(tool).__name__)
        event.update(status="failed")
    return {"error": "openJiuwen 搜索未取得可用的公开 HTTPS 来源，请检查搜索源和网络。"}


def public_socket(address_info):
    # Validate the actual connection address, including each redirect and DNS retry.
    family, kind, protocol, _, address = address_info
    ip = ipaddress.ip_address(address[0])
    if not ip.is_global or ip.is_multicast or ip.is_reserved or "%" in str(ip):
        raise ValueError("仅支持公开网络地址。")
    return socket.socket(family, kind, protocol)


async def public_request(request, handler):
    if request.proxy or not web_host(str(request.url)) or len(str(request.url)) > 2048:
        raise ValueError("仅支持直连公开 HTTPS 来源。")
    return await handler(request)


def public_session():
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(socket_factory=public_socket),
        middlewares=(public_request,), trust_env=False,
    )


async def fetch_document(url):
    if not web_host(url) or len(url) > 2048:
        return {"error": "仅支持公开 HTTPS 来源。"}
    _, fetch = configured_tools()
    with activity("tool", "openJiuwen 读取网页正文") as event:
        result = await fetch.invoke(
            {"url": url, "max_chars": 12000, "timeout_seconds": 18},
            structured=True, session_factory=public_session,
        )
        if isinstance(result, dict) and result.get("content", "").strip():
            return {"content": result["content"].strip()}
        event.update(status="failed")
    status = re.search(r"HTTP\s+([45]\d\d)\b", str(result))
    detail = f"HTTP {status[1]}" if status else "来源未返回可用正文"
    logger.warning("openJiuwen 正文读取失败 host=%s: %s", web_host(url), detail)
    return {"error": f"openJiuwen 正文读取失败，{detail}。"}
