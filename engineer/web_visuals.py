"""Extract visuals from public search sources with bounded, public-only downloads."""

import asyncio
import io
import ipaddress
import re
import socket
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

import httpx
from PIL import Image
from starlette.exceptions import HTTPException

from document_sources import IMAGE_FORMATS, VISUAL_FILE_LIMIT, VISUAL_LIMIT, document_images, jpeg_data


class PageImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "img":
            src = values.get("data-src") or values.get("src")
            label = values.get("alt") or values.get("title") or ""
            if src:
                self.links.append((src, label))
        elif tag == "meta" and values.get("property") == "og:image" and values.get("content"):
            self.links.append((values["content"], "网页封面"))


async def public_target(url):
    address = httpx.URL(url)
    if (address.scheme != "https" or not address.host or address.userinfo
            or address.port not in (None, 443) or len(str(address)) > 2048):
        raise ValueError("仅支持公开 HTTPS 来源。")
    host = address.raw_host.decode("ascii")
    loop = asyncio.get_running_loop()
    records = await asyncio.wait_for(loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM), timeout=4)
    ip = next((ip for row in records if (ip := ipaddress.ip_address(row[4][0])).is_global
               and not ip.is_multicast and not ip.is_reserved and "%" not in str(ip)), None)
    if ip is None:
        raise ValueError("该来源没有公开的网络地址。")
    # Connect to the checked IP instead of resolving the hostname a second time.
    return address.copy_with(host=str(ip)), host


async def download_source(client, url, byte_limit=VISUAL_FILE_LIMIT):
    for _ in range(4):
        target, host = await public_target(url)
        async with client.stream("GET", target, headers={"Host": host, "Accept": "text/html,image/*,application/pdf,*/*"},
                                 extensions={"sni_hostname": host}) as response:
            if response.is_redirect and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            mime = response.headers.get("content-type", "").split(";", 1)[0].lower()
            limit = min(2_000_000, byte_limit) if mime in {"text/html", "application/xhtml+xml"} else byte_limit
            length = response.headers.get("content-length", "")
            if length.isdigit() and int(length) > limit:
                raise ValueError("公开来源超过读取上限。")
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65_536):
                if len(data) + len(chunk) > limit:
                    raise ValueError("公开来源超过读取上限。")
                data.extend(chunk)
            return url, mime, data
    raise ValueError("公开来源重定向次数过多。")


def web_media(data, media_type, url, start=1):
    suffix = Path(httpx.URL(url).path).suffix.lower()
    if media_type.startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif"}:
        with Image.open(io.BytesIO(data), formats=IMAGE_FORMATS) as image:
            return [{"image": jpeg_data(image), "location": "图片"}], 1
    if media_type == "application/pdf" or suffix == ".pdf":
        suffix = ".pdf"
    elif media_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or suffix == ".docx":
        suffix = ".docx"
    else:
        return [], 0
    with TemporaryDirectory(prefix="web-visual-") as folder:
        path = Path(folder) / ("source" + suffix)
        path.write_bytes(data)
        return document_images(path, start=start)


async def web_visuals(url, markdown="", start=1):
    """Return relevant image candidates with the original page as provenance."""
    notices = []
    links = re.findall(r"!\[([^\]\r\n]*)\]\((https://[^\s)]+)", markdown[:100_000])
    candidates = {source: label for label, source in links[:30]}
    async with httpx.AsyncClient(timeout=httpx.Timeout(8), trust_env=False, follow_redirects=False,
                                 limits=httpx.Limits(max_keepalive_connections=0)) as client:
        try:
            resolved, mime, data = await asyncio.wait_for(download_source(client, url), timeout=12)
            if mime in {"text/html", "application/xhtml+xml"}:
                parser = PageImages()
                parser.feed(data.decode("utf-8", errors="replace"))
                candidates.update({urljoin(resolved, src): label for src, label in parser.links[:80]})
            else:
                images, total = await asyncio.to_thread(web_media, data, mime, resolved, start)
                if total > len(images):
                    notices.append(f"本次从第 {start} 项起读取 {len(images)} 页或张，共 {total} 项。")
                if images:
                    return [{"path": url, "image_url": resolved, **image} for image in images], notices
        except (httpx.HTTPError, HTTPException, OSError, ValueError, TimeoutError):
            notices.append("来源无法直接读取，可能需要登录、禁止下载或超出读取上限。")
        ranked = sorted(candidates, key=lambda src: bool(re.search(r"(?:logo|icon|avatar|sprite|tracking)", src, re.I)))
        async def read_image(src):
            try:
                resolved, mime, data = await asyncio.wait_for(download_source(client, src, byte_limit=6_000_000), timeout=12)
                if mime.startswith("image/"):
                    images, _ = await asyncio.to_thread(web_media, data, mime, resolved)
                    if images:
                        label = " ".join(candidates[src].split())[:120] or "网页插图"
                        return {"path": url, "image_url": resolved, **images[0], "location": label}
            except (httpx.HTTPError, OSError, ValueError, TimeoutError):
                return None
            return None
        images = await asyncio.gather(*(read_image(src) for src in ranked[start - 1:start + 5]))
    found = [image for image in images if image][:VISUAL_LIMIT]
    return found, notices
