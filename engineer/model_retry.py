"""Retry one model request at a time, within its owner's planning deadline."""

import asyncio
import json
import math
import random
import re
import ssl
import time
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from starlette.exceptions import HTTPException

from agent_activity import activity

PLANNING_DEADLINE = ContextVar("planning_deadline", default=None)
_POLICY = json.loads(Path(__file__).with_name("model-retry.json").read_text(encoding="utf-8"))
DELAYS = tuple(_POLICY["delaysSeconds"])


class EmptyModelResponse(Exception):
    """The provider returned neither text nor tool calls."""


def _causes(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = (getattr(error, "__cause__", None) or getattr(error, "cause", None)
                 or getattr(error, "__context__", None))


def temporary_model_failure(error):
    transient = False
    for exc in _causes(error):
        message = str(exc)
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.is_stream_consumed:
            # HTTPX omits the provider's error code from the exception string.
            message += " " + exc.response.text[:2048]
        if isinstance(exc, (HTTPException, asyncio.CancelledError, ssl.SSLCertVerificationError)) or re.search(
            r"certificate verify failed|certificate_verify_failed|insufficient_quota|invalid_api_key"
            r"|context_length_exceeded|billing_hard_limit_reached", message, re.I
        ):
            return False
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        if not isinstance(status, int):
            match = re.search(r"(?:Error code:|API returned error|HTTP |provider response error: code=)\s*([45]\d\d)\b",
                              message, re.I)
            status = int(match[1]) if match else None
        if status is not None and 400 <= status < 600:
            # Some gateways wrap a transient upstream failure in an HTTP 400.
            if status == 400 and re.search(
                r"""['"]message['"]\s*:\s*['"]Upstream request failed[.'"]|get_channel_failed|no_available_channel""",
                message, re.I,
            ):
                transient = True
            elif status in (408, 429) or status >= 500:
                transient = True
            else:
                return False
        if (isinstance(exc, (EmptyModelResponse, ConnectionError, TimeoutError, ssl.SSLError,
                             httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError))
                or type(exc).__name__ in {"APIConnectionError", "APITimeoutError", "InternalServerError", "RateLimitError"}
                or re.search(r"\b(?:APIConnectionError|APITimeoutError|SSLError)\b|\bConnection error\."
                             r"|get_channel_failed|no_available_channel|no available channel|request timed out"
                             r"|server_error|overloaded_error|rate_limit_exceeded|service temporarily unavailable|stream frame timeout"
                             r"|record layer failure|UNEXPECTED_EOF|SSLV3_ALERT", message, re.I)):
            transient = True
    return transient


def _retry_after(error):
    for exc in _causes(error):
        headers = getattr(getattr(exc, "response", None), "headers", {})
        value = headers.get("retry-after")
        if not value:
            continue
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(value).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                continue
        if math.isfinite(seconds):
            return max(0, seconds)
    return 0


async def wait_for_model_retry(error, attempt, deadline):
    """Attempt is zero-based. The caller owns the timeout and the actual replay."""
    if attempt >= len(DELAYS) or not temporary_model_failure(error):
        return False
    delay = max(_retry_after(error), DELAYS[attempt] * (1 + random.uniform(0, _POLICY["jitterFraction"])))
    loop = asyncio.get_running_loop()
    if loop.time() + delay >= deadline:
        return False
    detail = f"模型暂未响应，约 {delay:.0f} 秒后进行第 {attempt + 2}/{len(DELAYS) + 1} 次尝试。"
    with activity("step", "retry_model", detail=detail):
        await asyncio.sleep(delay)
    return loop.time() < deadline


async def request_model_text(request, timeout):
    """For direct HTTP model calls. Keep response validation outside the retry loop."""
    deadline = asyncio.get_running_loop().time() + timeout
    if PLANNING_DEADLINE.get() is not None:
        deadline = min(deadline, PLANNING_DEADLINE.get())
    async with asyncio.timeout_at(deadline):
        for attempt in range(len(DELAYS) + 1):
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            try:
                text = await request()
                if not text or not text.strip():
                    raise EmptyModelResponse()
                return text.strip()
            except Exception as exc:
                if not await wait_for_model_retry(exc, attempt, deadline):
                    raise
