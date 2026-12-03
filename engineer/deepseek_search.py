"""DeepSeek search and user-reviewed engineering references."""

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from starlette.exceptions import HTTPException

from agent_activity import activity
from agent_knowledge import ROOT

RECOMMENDATIONS = Path(__file__).resolve().parent / ".data" / "web-references"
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
    with activity("tool", {"search": "DeepSeek 联网搜索", "fetch": "DeepSeek 读取官方文档"}[operation]):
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
                except httpx.TransportError:
                    if attempt:
                        raise HTTPException(502, "连接 DeepSeek 联网工具失败，请检查网络。") from None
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


def record_path(owner, reference_id):
    return RECOMMENDATIONS / str(owner) / f"{reference_id}.json"


async def recommend_document(owner, hit, relevance):
    if not hit["official"]:
        return {"error": "该来源未通过官方域名核验。"}
    try:
        page = await deepseek_tool("fetch", {"url": hit["url"]})
    except HTTPException as exc:
        return {"error": exc.detail}
    content = str(page.get("content") or "").strip()
    if len(content) < 80:
        return {"error": "正文不足，无法提供可核对的官方文档预览。"}
    reference_id = uuid4().hex
    data = {"id": reference_id, "title": str(page.get("title") or hit["title"])[:180],
            "url": hit["url"], "host": hit["host"], "date": hit["date"], "relevance": relevance,
            "preview": content[:1800]}
    path = record_path(owner, reference_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False)
    return data


def reference_decided(owner, reference_id):
    return record_path(owner, reference_id).with_suffix(".decision").is_file()


def decide_reference(owner, reference_id, add):
    path = record_path(owner, reference_id)
    if not path.is_file():
        raise HTTPException(404, "官方文档推荐已不可用。")
    reference = json.loads(path.read_text(encoding="utf-8"))
    if not official_host(web_host(reference["url"])):
        raise HTTPException(409, "此来源未通过官方域名核验。")
    if not add:
        path.with_suffix(".decision").touch()
        return {"skipped": True}
    folder = ROOT / "cad"
    folder.mkdir(parents=True, exist_ok=True)
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", reference["title"]).strip(" .")[:65].rstrip(" .")
    url_id = hashlib.sha256(reference["url"].encode()).hexdigest()[:10]
    filename = f"官方参考-{title or reference['host']}-{url_id}.md"
    try:
        with (folder / filename).open("x", encoding="utf-8") as stream:
            stream.write(f"# {reference['title']}\n\n原文：{reference['url']}\n\n"
                         f"发布日期：{reference['date'] or '未知'}\n\n"
                         f"## 文档节选\n\n{reference['preview']}\n")
    except FileExistsError:
        pass
    path.with_suffix(".decision").touch()
    return {"filename": filename}
