"""Build and run the MCP service without starting WPS during registration."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import IPv4Address
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, InputRequiredResult

from wps_mcp import __version__
from wps_mcp.models import JsonObject
from wps_mcp.native.context import CURRENT_RUNTIME
from wps_mcp.native.runtime import Runtime
from wps_mcp.protocol.catalog import register_tools


class WpsServer(MCPServer[Any]):
    """Validate outer arguments and isolate each service runtime."""

    runtime: Runtime | None = None

    async def call_tool(
        self,
        name: str,
        arguments: JsonObject,
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        """Validate outer arguments and bind this server's isolated runtime."""
        if (
            not isinstance(arguments, dict)
            or set(arguments) != {"params"}
            or not isinstance(arguments["params"], dict)
        ):
            raise ToolError("Arguments must contain exactly one params object")
        if self.runtime is None:
            raise ToolError("The WPS server lifespan is not running")
        token = CURRENT_RUNTIME.set(self.runtime)
        try:
            return await super().call_tool(name, arguments, context)
        finally:
            CURRENT_RUNTIME.reset(token)


@asynccontextmanager
async def lifespan(server: MCPServer[Any]) -> AsyncIterator[JsonObject]:
    """Create and release one runtime for each active server lifespan."""
    if not isinstance(server, WpsServer):
        raise TypeError("WPS lifespan requires WpsServer")
    if server.runtime is not None:
        raise RuntimeError("Server lifespan is already running")
    with Runtime() as runtime:
        server.runtime = runtime
        try:
            yield {}
        finally:
            server.runtime = None


def build_server() -> WpsServer:
    """Build a complete tool catalog without connecting to native WPS."""
    server = WpsServer(
        "wps-mcp",
        version=__version__,
        lifespan=lifespan,
        instructions=(
            "Control WPS Writer, ET and Presentation on Windows, Linux "
            "and macOS. macOS uses WPS's built-in local driver and shares "
            "the running desktop application without installing add-ins. "
            "Linux uses MCP-managed WPS instances and requires CPython 3.11. "
            "Existing Linux desktop windows are not adopted. "
            "Start with wps_components using operation=detect. "
            "All tools take a params object with a required "
            "operation discriminator. "
            "Each operation has its own strict schema. "
            "All components default to visible=true. Do not attempt to hide "
            "WPP: visible=false is unsupported. In wps_documents/open "
            "with component=wpp, "
            "with_window=true shows the application and document window; "
            "with_window=false opens without a document window and leaves "
            "application visibility unchanged. "
            "Use full_name returned by create/open as params.document "
            "on every subsequent call. "
            "For shared presentations, use slide_id from wps_ppt_slides/list "
            "where offered. If a slide index is stale, list slides again "
            "and locate the intended ID before editing. "
            "Indices start at 1; Writer text positions are UTF-16 offsets "
            "starting at 0. "
            "Geometry uses points. Save new documents early. "
            "Inspect previews after editing. Native failures may leave "
            "partial changes; inspect before repeating writes. "
            "Advanced interfaces depend on the WPS build."
        ),
    )
    register_tools(server)
    return server


def main() -> None:
    """Run stdio by default, with Streamable HTTP available explicitly."""
    parser = argparse.ArgumentParser(description="Run the WPS MCP server.")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport (default: stdio)",
    )
    parser.add_argument("--port", type=int, help="HTTP port (default: 8000)")
    parser.add_argument(
        "--host",
        type=IPv4Address,
        help="Local IPv4 address to bind (default: 127.0.0.1)",
    )
    args = parser.parse_args()
    if args.transport == "stdio" and (
        args.host is not None or args.port is not None
    ):
        parser.error("--host and --port require Streamable HTTP")
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.host is not None and (
        args.host.is_unspecified or args.host.is_multicast
    ):
        parser.error("--host must be a specific local IPv4 address")

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    server = build_server()
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        host = str(args.host) if args.host is not None else "127.0.0.1"
        port = args.port if args.port is not None else 8000
        security = None
        if host != "127.0.0.1":
            authority = f"{host}:{port}"
            security = TransportSecuritySettings(
                allowed_hosts=[host, authority] if port == 80 else [authority],
                allowed_origins=[
                    f"http://{host if port == 80 else authority}"
                ],
            )
        server.run(
            transport="streamable-http",
            host=host,
            port=port,
            transport_security=security,
        )


if __name__ == "__main__":
    main()
