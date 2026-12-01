"""通过 Streamable HTTP 或 stdio 验收组件检索和插入，不保存用户图档。"""

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


def _text(result):
    if result.isError:
        message = result.content[0].text if result.content else "未知 MCP 错误"
        raise RuntimeError(message)
    if result.structuredContent:
        return result.structuredContent
    return json.loads(result.content[0].text)


@asynccontextmanager
async def streams(url):
    if url is None:
        server = StdioServerParameters(command=sys.executable, args=["-m", "autocad_mcp.server"],
                                       cwd=Path(__file__).resolve().parents[1])
        async with stdio_client(server) as (reader, writer):
            yield reader, writer
    else:
        async with streamable_http_client(url) as (reader, writer, _):
            yield reader, writer


async def verify(url):
    async with streams(url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream,
                                 read_timeout_seconds=timedelta(seconds=120)) as session:
            await session.initialize()

            async def call(name, **arguments):
                result = await session.call_tool(name, arguments)
                return _text(result)

            validation = await call("component_validate")
            if not validation["valid"]:
                raise AssertionError(f"组件库结构校验失败：{validation['errors']}")

            await call("acad_start")
            if url is None:
                fixture = Path(__file__).resolve().parents[1] / "components" / "管件" / "Pipe Fittings.dwg"
                audit = await call("component_geometry_audit", library=str(fixture))
                if audit["summary"]["block_count"] < 1:
                    raise AssertionError("几何审计未读取到管件块定义")
            catalog = []
            offset = 0
            while True:
                page = await call("component_list", library="components", offset=offset, limit=100)
                catalog.extend(page["components"])
                if page["next_offset"] is None:
                    break
                offset = page["next_offset"]
            if len(catalog) != validation["component_count"]:
                raise AssertionError(
                    f"组件分页数量不符：校验器 {validation['component_count']}，列表 {len(catalog)}"
                )
            component_ids = [row["component_id"] for row in catalog]
            if len(set(component_ids)) != len(component_ids):
                raise AssertionError("组件分页结果包含重复 component_id")
            if any(not row["source"] or not row["block_name"] for row in catalog):
                raise AssertionError("组件分页结果缺少 source 或 block_name")

            duplicate_groups = {}
            for block_name in ("压力计", "保险丝", "电动机"):
                search = await call("component_search", query=block_name,
                                    library="components", limit=50)
                matches = [row for row in search["components"] if row["block_name"] == block_name]
                if len(matches) != 2:
                    raise AssertionError(
                        f"预期找到两个同名 {block_name}，实际找到 {len(matches)} 个"
                    )
                if len({row["component_id"] for row in matches}) != 2:
                    raise AssertionError(f"两个同名 {block_name} 的 component_id 不唯一")
                duplicate_groups[block_name] = matches

            drawing = (await call("drawing_new"))["name"]
            try:
                placements = []
                for row_index, matches in enumerate(duplicate_groups.values()):
                    y = row_index * 1000
                    placements.extend(((matches[0], [0, y]), (matches[1], [200, y]),
                                       (matches[0], [400, y])))
                inserted = []
                for row, position in placements:
                    inserted.append(await call(
                        "component_insert",
                        component_id=row["component_id"],
                        position=position,
                        drawing=drawing,
                    ))

                expected_imports = [True, True, False] * len(duplicate_groups)
                if [item["imported"] for item in inserted] != expected_imports:
                    raise AssertionError("块定义导入/复用状态不符合预期")
                names = [item["destination_block_name"] for item in inserted]
                for index in range(0, len(names), 3):
                    group_names = names[index:index + 3]
                    if group_names[0] != group_names[2] or group_names[0] == group_names[1]:
                        raise AssertionError(f"目标块定义名冲突或未复用：{group_names}")
                handles = {item["handle"] for item in inserted}
                if len(handles) != len(placements):
                    raise AssertionError(
                        f"插入没有为每次操作生成独立块参照：预期 {len(placements)}，实际 {len(handles)}"
                    )

                entities = await call(
                    "entity_find", drawing=drawing, object_type="AcDbBlockReference", limit=10,
                )
                found_handles = {item["handle"] for item in entities["entities"]}
                if found_handles != handles:
                    raise AssertionError(f"图档中的块参照数量不符：{found_handles}")

                for item, (_, position) in zip(inserted, placements):
                    inspected = await call("entity_inspect", handle=item["handle"], drawing=drawing)
                    expected = [*position, 0]
                    if inspected.get("insertion_point") != expected:
                        raise AssertionError(
                            f"块参照 {item['handle']} 插入点错误：{inspected.get('insertion_point')}"
                        )
            finally:
                await call("drawing_close", drawing=drawing, discard_changes=True)

            return {
                "valid": True,
                "component_count": validation["component_count"],
                "catalog_pages": (len(catalog) + 99) // 100,
                "matched_components": {
                    block_name: [
                        {"category": row["category"], "component_id": row["component_id"]}
                        for row in matches
                    ]
                    for block_name, matches in duplicate_groups.items()
                },
                "destination_block_names": names,
                "inserted_handles": sorted(handles),
            }


def main():
    parser = argparse.ArgumentParser(description="验收 AutoCADMCP 组件库插入流程。")
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp",
                        help="Streamable HTTP MCP 地址。")
    parser.add_argument("--stdio", action="store_true", help="通过本地 stdio 启动服务并验收。")
    args = parser.parse_args()
    try:
        result = asyncio.run(verify(None if args.stdio else args.url))
    except Exception as error:
        print(f"组件库真实验收失败：{error}", file=sys.stderr)
        raise SystemExit(1) from error
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("组件库真实验收通过。")


if __name__ == "__main__":
    main()
