import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def verify(session, folder, list_only, phase):
    await session.initialize()
    names = {tool.name for tool in (await session.list_tools()).tools}
    expected = {"acad_start", "draw_solid", "drawing_export", "xref_attach", "event_subscribe",
                "selection_manage", "geometry_measure", "entity_xdata"}
    assert expected <= names, "缺少预期的 MCP 工具。"
    print(f"已注册 {len(names)} 个工具。", flush=True)

    async def call(name, /, **args):
        await asyncio.sleep(0.25)
        for _ in range(5):
            result = await session.call_tool(name, args)
            if not result.isError:
                break
            message = result.content[0].text
            busy = any(code in message for code in ("0x80010001", "0x8001010A"))
            repeatable = name in {"drawing_list", "drawing_activate", "acad_connect", "layer_update", "entity_find", "entity_inspect"}
            if not busy and not (repeatable and message.startswith("执行工具")):
                break
            await asyncio.sleep(0.6)
        assert not result.isError, f"{name} 调用失败：{result.content[0].text}"
        print(f"{name} 通过。", flush=True)
        return result.structuredContent or json.loads(result.content[0].text)

    async def rejects(name, expected_text, /, **args):
        result = await session.call_tool(name, args)
        assert result.isError and expected_text in result.content[0].text, f"缺少预期中文错误：{result}"
        print(f"{name} 的中文错误校验通过。", flush=True)

    await rejects("draw_circle", "半径", center=[0, 0], radius=0)
    await rejects("draw_circle", "参数", center=[0, 0])
    if list_only:
        return

    await call("acad_start")
    await call("acad_connect")
    # 桌面初始化期间 AutoCAD 可能已注册 COM，但尚未完成后台加载。
    await asyncio.sleep(2)
    if phase == "events":
        await verify_events(call, folder, session)
        return
    if phase == "lifecycle":
        state = await call("drawing_list")
        assert not state["drawings"], "应用生命周期验收需要先关闭所有图档。"
        await call("acad_quit")
        return
    drawing = (await call("drawing_new"))["name"]
    opened = {drawing}
    try:
        await call("drawing_list")
        layer = "MCP_TEST_" + uuid4().hex[:8]
        await call("layer_create", name=layer, color_index=1, drawing=drawing)
        await call("layer_update", name=layer, property_name="locked", value=True, drawing=drawing)
        await call("layer_update", name=layer, property_name="locked", value=False, drawing=drawing)
        await call("layer_update", name=layer, property_name="frozen", value=True, drawing=drawing)
        await call("layer_update", name=layer, property_name="frozen", value=False, drawing=drawing)
        await call("layer_delete", name=layer, drawing=drawing)
        await call("layer_create", name=layer, drawing=drawing)
        await call("layer_activate", name=layer, drawing=drawing)
        await call("layer_list", drawing=drawing)

        line = (await call("draw_line", start=[0, 0], end=[100, 0], drawing=drawing))["handle"]
        circle = (await call("draw_circle", center=[50, 30], radius=20, drawing=drawing))["handle"]
        arc = (await call("draw_arc", center=[150, 0], radius=8, start_angle=0, end_angle=1,
                          drawing=drawing))["handle"]
        poly = (await call("draw_polyline", vertices=[[0, 100], [20, 100], [20, 120], [0, 120]],
                           closed=True, drawing=drawing))["handle"]
        for shape, dims in (("box", [8, 9, 10]), ("cylinder", [6, 10]), ("sphere", [5])):
            solid = await call("draw_solid", shape=shape, center=[200, 30, 20], dimensions=dims, drawing=drawing)
            assert (await call("entity_inspect", handle=solid["handle"], drawing=drawing))["volume"] > 0
        assert (await call("entity_inspect", handle=line, drawing=drawing))["length"] == 100
        await call("entity_find", layer=layer, object_type="AcDbLine", drawing=drawing)
        for prop, value in (("color_index", 2), ("lineweight", 25), ("linetype", "Continuous"),
                            ("transparency", "20")):
            await call("entity_style", handle=line, property_name=prop, value=value, drawing=drawing)
        await call("entity_transform", handle=line, operation="move", base=[0, 0], second=[2, 0], drawing=drawing)
        await call("entity_transform", handle=line, operation="rotate", base=[0, 0], value=0.25, drawing=drawing)
        await call("entity_transform", handle=line, operation="scale", base=[0, 0], value=2, drawing=drawing)
        await call("entity_transform", handle=line, operation="mirror", base=[0, 0], second=[0, 1], drawing=drawing)
        await call("entity_transform", handle=circle, operation="offset", value=2, drawing=drawing)
        await call("selection_get", drawing=drawing)
        await call("selection_manage", name="MCP_TEST", operation="set", handles=[line, circle], drawing=drawing)
        await call("selection_manage", name="MCP_TEST", operation="read", drawing=drawing)
        await call("selection_manage", name="MCP_TEST", operation="delete", drawing=drawing)

        await call("block_create", name="MCP_BLOCK", base=[0, 0], handles=[arc], drawing=drawing)
        await call("block_edit", operation="rename", target="MCP_BLOCK", new_name="MCP_RENAMED", drawing=drawing)
        block = await call("block_insert", name="MCP_RENAMED", position=[20, 0], drawing=drawing)
        await call("block_edit", operation="explode", target=block["handle"], drawing=drawing)
        await call("text_style_create", name="MCP_STYLE", font_file="txt.shx", drawing=drawing)
        text = await call("text_create", content="MCP", insertion_point=[0, 50], height=5, drawing=drawing)
        await call("text_update", handle=text["handle"], content="MCP 2026", style="MCP_STYLE", drawing=drawing)
        for kind, points in (
            ("aligned", [[0, 0], [20, 0], [0, 20]]),
            ("angular", [[0, 0], [20, 0], [0, 20], [8, 8]]),
            ("radial", [[50, 30], [70, 30]]),
            ("diametric", [[70, 30], [30, 30]]),
        ):
            await call("dimension_create", kind=kind, points=points, leader_length=5, drawing=drawing)
        await call("boundary_create", kind="hatch", handles=[poly], drawing=drawing)
        await call("boundary_create", kind="region", handles=[poly], drawing=drawing)

        await call("view_zoom_extents", drawing=drawing)
        await call("view_zoom_window", first=[-10, -10], second=[250, 150], drawing=drawing)
        await call("view_direction", direction=[1, 1, 1], drawing=drawing)
        await call("layout_manage", operation="list", drawing=drawing)
        await call("layout_manage", operation="create", name="MCP_LAYOUT", drawing=drawing)
        await call("layout_manage", operation="activate", name="MCP_LAYOUT", drawing=drawing)
        await call("viewport_create", layout="MCP_LAYOUT", center=[75, 75], width=100, height=75, drawing=drawing)
        await call("drawing_export", path=str(folder / "测试.pdf"), format="pdf", drawing=drawing)
        assert (folder / "测试.pdf").is_file(), "未生成 PDF 文件。"

        value = (await call("system_variable", name="OSMODE", drawing=drawing))["value"]
        await call("system_variable", name="OSMODE", value=value, drawing=drawing)
        await call("application_display")
        await call("coordinate_translate", point=[1, 2, 3], source="wcs", target="ucs", drawing=drawing)
        assert (await call("geometry_measure", first=[3, 0], second=[0, 0], third=[0, 4]))["angle_degrees"] == 90
        await call("command_send", command="_.REGEN", drawing=drawing)
        await call("drawing_undo", drawing=drawing)
        await call("entity_xdata", handle=line, app_name="MCP_TEST", text="中文扩展数据", drawing=drawing)
        data = await call("entity_xdata", handle=line, app_name="MCP_TEST", drawing=drawing)
        assert "中文扩展数据" in data["values"], "未读回扩展数据。"

        await rejects("drawing_close", "未保存", drawing=drawing)
        path = str(folder / "测试.dwg")
        await call("drawing_save", drawing=drawing, new_path=path)
        opened.discard(drawing)
        opened.add(path)
        await call("drawing_close", drawing=path)
        opened.remove(path)
        await call("drawing_open", path=path)
        opened.add(path)
        await call("drawing_activate", drawing=path)
        data = await call("entity_xdata", handle=line, app_name="MCP_TEST", drawing=path)
        assert "中文扩展数据" in data["values"], "重开后未读回扩展数据。"
        await call("drawing_close", drawing=path)
        opened.remove(path)

        host = (await call("drawing_new"))["name"]
        opened.add(host)
        await call("xref_attach", path=path, name="MCP_XREF", position=[0, 0], drawing=host)
        await call("xref_manage", name="MCP_XREF", operation="unload", drawing=host)
        await call("xref_manage", name="MCP_XREF", operation="reload", drawing=host)
        await call("xref_manage", name="MCP_XREF", operation="bind", drawing=host)
        dwg = str(folder / "输出.dwg")
        await call("drawing_export", path=dwg, format="dwg", drawing=host)
        opened.discard(host)
        opened.add(dwg)
        dxf = str(folder / "输出.dxf")
        await call("drawing_export", path=dxf, format="dxf", drawing=dwg)
        opened.add(dxf)
        assert Path(dxf).is_file(), "未生成 DXF 文件。"
        final = await call("drawing_list")
        for doc in final["drawings"]:
            if doc["path"] and Path(doc["path"]).parent == folder:
                await call("drawing_close", drawing=doc["path"], discard_changes=True)
                opened.discard(doc["path"])
        if phase == "all":
            await verify_events(call, folder, session)
    finally:
        for name in opened:
            await session.call_tool("drawing_close", {"drawing": name, "discard_changes": True})


async def verify_events(call, folder, session):
    opened = set()
    sub = None
    try:
        event_drawing = (await call("drawing_new"))["name"]
        opened.add(event_drawing)
        sub = (await call("event_subscribe", drawing=event_drawing))["subscription_id"]
        await call("draw_line", start=[0, 0], end=[5, 0], drawing=event_drawing)
        await call("command_send", command="_.REGEN", drawing=event_drawing)
        await call("drawing_save", drawing=event_drawing, new_path=str(folder / "事件.dwg"))
        opened.discard(event_drawing)
        event_path = str(folder / "事件.dwg")
        opened.add(event_path)
        await call("drawing_close", drawing=event_path)
        opened.remove(event_path)
        events = await call("event_read", subscription_id=sub)
        kinds = {event["event"] for event in events["events"]}
        assert {"实体新增", "命令开始", "命令结束", "图档保存", "图档关闭"} <= kinds, f"缺少事件：{kinds}"
        await call("event_unsubscribe", subscription_id=sub)
        sub = None
    finally:
        if sub:
            await session.call_tool("event_unsubscribe", {"subscription_id": sub})
        for name in opened:
            await session.call_tool("drawing_close", {"drawing": name, "discard_changes": True})


async def main(list_only, phase):
    params = StdioServerParameters(command=sys.executable, args=["-m", "autocad_mcp.server"],
                                   env={"AUTOCAD_MCP_ENABLE_COMMAND": "1", "PYTHONUTF8": "1"})
    with TemporaryDirectory(prefix="AutoCADMCP-", dir=os.environ.get("AUTOCAD_MCP_TEST_DIR"),
                            ignore_cleanup_errors=True) as folder:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await verify(session, Path(folder).resolve(), list_only, phase)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AutoCADMCP 本地端到端验收")
    parser.add_argument("--list-only", action="store_true", help="仅校验工具发现和中文参数错误")
    parser.add_argument("--phase", choices=["all", "drawing", "events", "lifecycle"], default="all",
                        help="选择完整、图档、事件或应用启停验收。启停验收会关闭没有打开图档的 AutoCAD。")
    args = parser.parse_args()
    asyncio.run(main(args.list_only, args.phase))



