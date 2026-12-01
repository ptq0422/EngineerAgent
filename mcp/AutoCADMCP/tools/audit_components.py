"""通过已运行的 MCP HTTP 服务执行组件几何审计。"""

import argparse
import asyncio
from datetime import timedelta
import json
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def audit(url, library, include_clean):
    async with streamable_http_client(url) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream,
                                 read_timeout_seconds=timedelta(seconds=300)) as session:
            await session.initialize()
            connected = await session.call_tool("acad_connect", {})
            if connected.isError:
                started = await session.call_tool("acad_start", {})
                if started.isError:
                    message = started.content[0].text if started.content else "无法连接 AutoCAD"
                    raise RuntimeError(message)
            result = await session.call_tool(
                "component_geometry_audit",
                {"library": library, "include_clean": include_clean},
            )
            if result.isError:
                message = result.content[0].text if result.content else "未知 MCP 错误"
                raise RuntimeError(message)
            return result.structuredContent or json.loads(result.content[0].text)


def main():
    parser = argparse.ArgumentParser(description="审计组件 DWG 几何与元数据。")
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp",
                        help="Streamable HTTP MCP 地址。")
    parser.add_argument("--library", default=None, help="组件库绝对路径，默认使用项目组件库。")
    parser.add_argument("--include-clean", action="store_true", help="同时输出没有问题的块。")
    parser.add_argument("--output", default=None, help="可选 JSON 报告路径。")
    args = parser.parse_args()
    try:
        report = asyncio.run(audit(args.url, args.library, args.include_clean))
    except Exception as error:
        print(f"组件几何审计失败：{error}", file=sys.stderr)
        raise SystemExit(1) from error
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(rendered + "\n")
    print(rendered)
    print("组件几何审计完成。")


if __name__ == "__main__":
    main()
