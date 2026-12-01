"""Exercise the published tool catalog over a real loopback connection."""

import os
import re
import socket
import subprocess
import sys
import time

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from wps_mcp.protocol.definitions import DEFINITIONS
from wps_mcp.protocol.server import build_server


def test_streamable_http_catalog_and_calls() -> None:
    build_server()
    expected = {(item.name, item.operation) for item in DEFINITIONS.values()}
    host = os.environ.get("WPS_TEST_HTTP_HOST", "127.0.0.1")
    with socket.socket() as listener:
        listener.bind((host, 0))
        port = listener.getsockname()[1]
    url = f"http://{host}:{port}/mcp"
    host_args = [] if host == "127.0.0.1" else ["--host", host]
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "wps_mcp.protocol.server",
            "--transport",
            "streamable-http",
            "--port",
            str(port),
            *host_args,
        ]
    ) as process:
        try:
            deadline = time.monotonic() + 20
            with httpx2.Client(trust_env=False) as http:
                while True:
                    try:
                        response = http.get(
                            url, headers={"Origin": "https://example.invalid"}
                        )
                        assert response.status_code == 403
                        rejected = http.get(
                            url, headers={"Host": "example.invalid"}
                        )
                        assert rejected.status_code == 421
                        break
                    except httpx2.ConnectError:
                        assert process.poll() is None
                        assert time.monotonic() < deadline
                        time.sleep(0.1)

            async def check() -> None:
                async with (
                    httpx2.AsyncClient(trust_env=False) as http,
                    streamable_http_client(url, http_client=http) as streams,
                    ClientSession(*streams) as client,
                ):
                    initialized = await client.initialize()
                    assert initialized.capabilities.tools is not None
                    catalog = await client.list_tools()
                    assert len(catalog.tools) == 45
                    operations = set()
                    for tool in catalog.tools:
                        assert tool.description is not None
                        assert len(tool.description) < 512
                        assert re.search(r"[\u4e00-\u9fff]", tool.description)
                        schema = tool.input_schema["properties"]["params"]
                        assert schema["type"] == "object"
                        documented = [
                            line.split(": ", 1)[0]
                            for line in tool.description.splitlines()
                        ]
                        variants = schema.get("oneOf", [schema])
                        assert documented == [
                            variant["properties"]["operation"]["const"]
                            for variant in variants
                        ]
                        for variant in variants:
                            operation = variant["properties"]["operation"]
                            operations.add((tool.name, operation["const"]))
                    assert operations == expected
                    assert len(operations) == 252
                    detected = await client.call_tool(
                        "wps_components", {"params": {"operation": "detect"}}
                    )
                    assert not detected.is_error
                    assert detected.structured_content is not None
                    assert "components" in detected.structured_content
                    for name, operation in sorted(operations):
                        result = await client.call_tool(
                            name,
                            {
                                "params": {
                                    "operation": operation,
                                    "_unexpected_field_": True,
                                }
                            },
                        )
                        assert result.is_error, (name, operation, result)

            anyio.run(check)
        finally:
            process.terminate()
            process.wait(timeout=10)
