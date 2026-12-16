import argparse
from ipaddress import IPv4Address
from math import isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from typing import Literal

from . import activex as cad
from . import component_geometry, components, events, geometry, workflows  # 导入各模块以注册 MCP 工具。
from .protocol import CadError, Point, mcp


@mcp.tool()
@cad.on_sta
def acad_start(launch: bool = True, probe: bool = False) -> dict:
    """连接 AutoCAD 2026。probe 只检查当前状态，launch 控制是否自动启动。"""
    return cad.start(launch=launch, probe=probe)


@mcp.tool()
@cad.on_sta(retry_busy=True)
def drawing_list() -> dict:
    """列出已打开的图档及当前活动图档。"""
    app = cad.application()
    drawings = [cad.document_info(doc) for doc in cad.open_documents(app)]
    active = app.ActiveDocument if drawings else None
    return {"active": cad.document_info(active) if active is not None else None,
            "drawings": drawings}


@mcp.tool()
@cad.on_sta
def drawing_new(template_path: str | None = None) -> dict:
    """使用默认模板或指定的 DWT 绝对路径新建图档。"""
    template = str(cad.file_path(template_path, ".dwt", True)) if template_path else ""
    app = cad.ready_application()
    documents = cad.retry_busy(lambda: app.Documents)
    previous = cad.retry_busy(lambda: {str(doc.Name).casefold() for doc in cad.open_documents(app)})
    # Add is not idempotent. Only retry reads, including reads of its transitional proxy.
    drawing = documents.Add(template)
    deadline = time.monotonic() + 55
    reason = "AutoCAD 正忙"
    while time.monotonic() < deadline:
        try:
            if cad.is_quiescent(app):
                docs = cad.open_documents(app)
                new = [doc for doc in docs if str(doc.Name).casefold() not in previous]
                if len(new) > 1:
                    raise CadError("同时出现多份新图档，无法确认归属，已停止写入。")
                reason = "未找到可确认的新图档"
                if len(new) == 1:
                    info = cad.document_info(new[0])
                    name = info["name"].casefold()
                    # Some versions return no proxy. Require a unique addition
                    # with all prior documents still present in that case.
                    matches_add = (len(docs) == len(previous) + 1 if drawing is None
                                   else str(drawing.Name).casefold() == name)
                    if not matches_add or not name or info["path"]:
                        reason = "新增图档与本次新建请求不匹配"
                    elif info["read_only"]:
                        reason = "新图档只读，不可写"
                    elif str(app.ActiveDocument.Name).casefold() != name:
                        reason = "新图档尚未激活"
                    elif int(new[0].GetVariable("CMDACTIVE")):
                        reason = "新图档仍有活动命令"
                    else:
                        return info
            else:
                reason = "AutoCAD 正忙"
        except (AttributeError, cad.pywintypes.com_error):
            reason = "图档自动化接口尚未就绪"
        cad.pythoncom.PumpWaitingMessages()
        time.sleep(0.2)
    raise CadError(f"已请求新建图档，55 秒内未确认成功（{reason}）。请检查 AutoCAD 的启动提示、模板与当前命令。")


@mcp.tool()
@cad.on_sta(retry_busy=True)
def drawing_open(path: str, read_only: bool = True) -> dict:
    """打开指定绝对路径的 DWG 文件，默认以只读方式打开。"""
    source = cad.file_path(path, ".dwg", True)
    app = cad.ready_application()
    for doc in cad.retry_busy(cad.open_documents, app):
        if doc.Path and cad.Path(doc.FullName) == source:
            if bool(doc.ReadOnly) != read_only:
                raise CadError("该图档已使用不同的访问模式打开。")
            doc.Activate()
            return cad.document_info(doc)
    # Open may return a transitional proxy while the drawing is still opening.
    app.Documents.Open(str(source), read_only)
    _, doc = cad.ready_document(str(source))
    if bool(doc.ReadOnly) != read_only:
        raise CadError("打开后的图档访问模式与请求不一致。")
    return cad.document_info(doc)


@mcp.tool()
@cad.on_sta
def drawing_activate(drawing: str) -> dict:
    """按图名或绝对路径激活已打开的图档。"""
    doc = cad.document(cad.application(), drawing)
    doc.Activate()
    return cad.document_info(doc)


@mcp.tool()
@cad.on_sta
def drawing_save(drawing: str | None = None, new_path: str | None = None) -> dict:
    """保存图档，或提供新的 DWG 绝对路径另存。"""
    app, doc = cad.ready_document(drawing)
    if new_path is not None:
        destination = cad.file_path(new_path, ".dwg")
        if not destination.parent.is_dir():
            raise CadError("目标目录必须存在。")
        if destination.exists():
            raise CadError("另存需要一个尚未使用的目标路径。")
        save_error = None
        try:
            doc.SaveAs(str(destination))
        except (cad.pywintypes.com_error, AttributeError) as error:
            # SaveAs may write the file before COM finishes updating the document collection.
            save_error = error
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if destination.is_file():
                try:
                    with destination.open("rb") as stream:
                        header = stream.read(6)
                    if len(header) == 6 and header.startswith(b"AC10") and header[4:].isdigit():
                        info = cad.document_info(cad.document(app, str(destination)))
                        if info["saved"] and info["path"] and cad.Path(info["path"]).resolve() == destination:
                            return info
                except (cad.pywintypes.com_error, CadError, AttributeError, PermissionError):
                    pass
            cad.pythoncom.PumpWaitingMessages()
            time.sleep(0.2)
        if save_error is not None:
            raise save_error
        raise CadError("无法确认另存后的 DWG 和 AutoCAD 图档状态，请检查桌面程序是否正在处理命令。")
    if not cad.document_info(doc)["path"] or doc.ReadOnly:
        raise CadError("未命名或只读图档需要提供另存路径 new_path。")
    doc.Save()
    return cad.document_info(doc)


@mcp.tool()
@cad.on_sta
def drawing_close(drawing: str | None = None, discard_changes: bool = False,
                  save_if_dirty: bool = False) -> dict:
    """关闭图档。save_if_dirty 仅接受可写 DWG 的完整路径，不能同时丢弃更改。"""
    if save_if_dirty and (discard_changes or not drawing or not Path(drawing).is_absolute()):
        raise CadError("保存后关闭需要完整的 DWG 路径，不能同时丢弃更改。")
    _, doc = cad.ready_document(drawing)
    info = cad.retry_busy(cad.document_info, doc)
    saved_on_close = False
    if save_if_dirty:
        target = cad.file_path(drawing, ".dwg", True)
        if info["read_only"] or not info["path"] or Path(info["path"]).resolve() != target:
            raise CadError("关闭前的图档路径或写入权限与请求不符。")
        if not info["saved"]:
            doc.Save()
            info = cad.retry_busy(cad.document_info, doc)
            if not info["saved"] or not info["path"] or Path(info["path"]).resolve() != target:
                raise CadError("无法确认关闭前的图档已保存到指定路径。")
            saved_on_close = True
    if not info["saved"] and not discard_changes:
        raise CadError("图档有未保存更改。请先保存或明确传入 discard_changes=true。")
    doc.Close(False)
    return {"closed": info["name"], **({"saved_on_close": saved_on_close} if save_if_dirty else {})}


@mcp.tool()
@cad.on_sta(retry_busy=True)
def layer_list(drawing: str | None = None) -> dict:
    """列出图层及其可见、锁定、冻结和颜色状态。"""
    _, doc = cad.ready_document(drawing)
    return {
        "active": str(doc.ActiveLayer.Name),
        "layers": [{"name": str(layer.Name), "color_index": int(layer.TrueColor.ColorIndex),
                    "visible": bool(layer.LayerOn), "locked": bool(layer.Lock),
                    "frozen": bool(layer.Freeze)} for layer in doc.Layers],
    }


@mcp.tool()
@cad.on_sta
def layer_create(name: str, color_index: int = 7, drawing: str | None = None) -> dict:
    """创建命名图层，颜色索引范围为 1 至 255。"""
    if not name.strip() or not 1 <= color_index <= 255:
        raise CadError("需要输入图层名称及 1 至 255 的颜色索引。")
    _, doc = cad.ready_document(drawing)
    layers = cad.retry_busy(lambda: doc.Layers)
    if cad.retry_busy(lambda: any(str(layer.Name).casefold() == name.casefold() for layer in layers)):
        raise CadError(f"图层已存在：{name}")
    layer = cad.retry_busy(lambda: layers.Add(name))
    try:
        color = cad.retry_busy(lambda: layer.TrueColor)
        cad.retry_busy(cad.set_property, color, "ColorIndex", color_index)
        cad.retry_busy(cad.set_property, layer, "TrueColor", color)
        return cad.retry_busy(lambda: {"name": str(layer.Name), "color_index": int(layer.TrueColor.ColorIndex)})
    except (AttributeError, cad.pywintypes.com_error):
        cad.retry_busy(lambda: layer.Delete())
        raise


_DRAWING_LINETYPES = {"CENTER": (3, -0.75, 1, -0.75), "HIDDEN": (1.5, -0.75)}
_DRAWING_LINEWEIGHTS = frozenset({
    0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100, 106, 120, 140, 158, 200, 211,
})


@mcp.tool()
@cad.on_sta(retry_busy=True)
def drawing_lineweights_apply(layers: dict[str, int], drawing: str | None = None) -> dict:
    """Assign native layer lineweights in hundredths of a millimetre."""
    if not layers or any(weight not in _DRAWING_LINEWEIGHTS for weight in layers.values()):
        raise CadError("图层线宽须使用 AutoCAD 支持的物理线宽。")
    _, doc = cad.ready_document(drawing)
    targets = [(doc.Layers.Item(name), weight) for name, weight in layers.items()]
    for layer, weight in targets:
        cad.set_property(layer, "Lineweight", weight)
    doc.SetVariable("LWDISPLAY", 1)
    return {"layers": {str(layer.Name).upper(): int(layer.Lineweight) for layer, _ in targets}}


@mcp.tool()
@cad.on_sta
def layer_apply_drawing_linetype(name: str, role: Literal["CENTER", "HIDDEN"], drawing: str | None = None) -> dict:
    """Assign an engineering linetype to a center or hidden line layer."""
    _, doc = cad.ready_document(drawing)
    layer = doc.Layers.Item(name)
    linetype = f"EA_{role}"
    pattern = _DRAWING_LINETYPES[role]
    linetypes = doc.Linetypes
    if not any(str(item.Name).casefold() == linetype.casefold() for item in linetypes):
        with TemporaryDirectory(prefix="ea-linetype-") as folder:
            definition = Path(folder) / "engineer.lin"
            values = ",".join(str(length) for length in pattern)
            definition.write_text(f"*{linetype},{role} line\nA,{values}\n", encoding="ascii")
            cad.retry_busy(linetypes.Load, linetype, str(definition))
    cad.retry_busy(cad.set_property, layer, "Linetype", linetype)
    return {"linetype": linetype, "pattern": list(pattern), "global_scale": float(doc.GetVariable("LTSCALE"))}


@mcp.tool()
@cad.on_sta
def layer_activate(name: str, drawing: str | None = None) -> dict:
    """设定图档的当前图层。"""
    doc = cad.document(cad.application(), drawing)
    doc.ActiveLayer = doc.Layers.Item(name)
    return {"active": str(doc.ActiveLayer.Name)}


@mcp.tool()
@cad.on_sta
def draw_line(start: Point, end: Point, layer: str | None = None,
              drawing: str | None = None, linetype_scale: float | None = None) -> dict:
    """根据两个二维或三维世界坐标点绘制直线。"""
    start_point, end_point = cad.point(start), cad.point(end)
    _, doc = cad.ready_document(drawing)
    properties = None
    if linetype_scale is not None:
        if not isfinite(linetype_scale) or linetype_scale <= 0:
            raise CadError("线型比例必须为有限正数。")
        properties = {"Linetype": "ByLayer", "LinetypeScale": linetype_scale}
    return cad.add_entity(doc, layer, "AddLine", start_point, end_point, properties=properties)


@mcp.tool()
@cad.on_sta
def draw_circle(center: Point, radius: float, layer: str | None = None,
                drawing: str | None = None) -> dict:
    """根据圆心的世界坐标和正半径绘制圆。"""
    if not isfinite(radius) or radius <= 0:
        raise CadError("半径必须为有限正数。")
    center_point = cad.point(center)
    _, doc = cad.ready_document(drawing)
    return cad.add_entity(doc, layer, "AddCircle", center_point, radius)


@mcp.tool()
@cad.on_sta
def view_zoom_extents(drawing: str | None = None) -> dict:
    """激活指定图档并缩放到全图。"""
    app = cad.application()
    doc = cad.document(app, drawing)
    doc.Activate()
    app.ZoomExtents()
    return {"drawing": str(doc.Name)}


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "启动参数无效。请使用 --help 查看传输方式和端口选项。\n")


def _serve_http(port: int) -> None:
    """按 Streamable HTTP 启动，并放大 HTTP keep-alive 超时。

    SDK 自己启动 uvicorn 时没有设 timeout_keep_alive，用的是 uvicorn 默认的 5 秒。
    大模型客户端两次工具调用之间经常停顿 5 秒以上，连接会被服务端先关掉，
    客户端还拿着旧连接发请求，就会一直等到自己超时（表现为 CancelledError）。
    这里放宽到 75 秒，可用 AUTOCAD_MCP_KEEPALIVE 调整。
    """
    import uvicorn

    keep_alive = int(os.environ.get("AUTOCAD_MCP_KEEPALIVE", "75"))
    config = uvicorn.Config(
        mcp.streamable_http_app(),
        host=mcp.settings.host,
        port=port,
        log_level=mcp.settings.log_level.lower(),
        timeout_keep_alive=keep_alive,
    )
    uvicorn.Server(config).run()


def main():
    parser = _ArgumentParser(description="启动 AutoCADMCP 服务。")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio",
                        help="传输方式，默认为 stdio。")
    parser.add_argument("--port", type=int, help="HTTP 监听端口，默认为 8765。")
    parser.add_argument("--host", default=None, help="HTTP 监听的具体 IPv4 地址，默认为 127.0.0.1。")
    args = parser.parse_args()
    if args.host is not None and args.transport != "streamable-http":
        parser.exit(2, "仅 Streamable HTTP 模式可以指定监听地址。\n")
    if args.port is not None and (args.transport != "streamable-http" or not 1 <= args.port <= 65535):
        parser.exit(2, "仅 Streamable HTTP 模式可以指定端口，范围为 1 至 65535。\n")
    if args.transport == "streamable-http":
        try:
            address = IPv4Address(args.host or "127.0.0.1")
        except ValueError:
            parser.exit(2, "请输入有效的 IPv4 监听地址。\n")
        if address.is_unspecified or address.is_multicast:
            parser.exit(2, "请输入具体的本机 IPv4 地址。\n")
        mcp.settings.host = str(address)
        mcp.settings.port = args.port if args.port is not None else 8765
        mcp.settings.streamable_http_path = "/mcp"
        security = mcp.settings.transport_security
        if security is not None:
            security.allowed_hosts = [*security.allowed_hosts, f"{address}:{mcp.settings.port}"]
    try:
        if args.transport == "streamable-http":
            _serve_http(int(mcp.settings.port))
        else:
            mcp.run(transport=args.transport)
    finally:
        cad.shutdown()


if __name__ == "__main__":
    main()
