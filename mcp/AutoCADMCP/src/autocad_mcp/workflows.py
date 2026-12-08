import os
from math import acos, degrees, dist, hypot
from typing import Literal

from win32com.client import gencache

from . import activex as cad
from .geometry import _array, _doc, _entity, _info, _positive
from .protocol import CadError, Point, mcp


def _output(path, extension):
    destination = cad.file_path(path, extension)
    if not destination.parent.is_dir() or destination.exists():
        raise CadError("输出目录必须存在，且目标文件名必须尚未使用。")
    return destination


@mcp.tool()
@cad.on_sta
def block_create(name: str, base: Point, handles: list[str], drawing: str | None = None,
                 unit_code: int | None = None) -> dict:
    """将指定实体复制到新块定义中，原实体保留。"""
    doc = _doc(drawing)
    origin = cad.point(base)
    if not handles or any(str(block.Name).casefold() == name.casefold() for block in doc.Blocks):
        raise CadError("请提供至少一个实体句柄及一个未使用的块名称。")
    entities = [_entity(doc, handle) for handle in handles]
    block = doc.Blocks.Add(origin, name)
    try:
        if unit_code is not None:
            block.Units = unit_code
        doc.CopyObjects(_array(cad.pythoncom.VT_DISPATCH, [obj._oleobj_ for obj in entities]), block)
    except Exception:
        block.Delete()
        raise
    return {"name": str(block.Name), "count": int(block.Count)}


@mcp.tool()
@cad.on_sta
def block_insert(name: str, position: Point, scale: float = 1, angle: float = 0,
                 drawing: str | None = None) -> dict:
    """插入图档中的块定义，旋转角为弧度。"""
    _positive(scale)
    doc = _doc(drawing)
    block = doc.Blocks.Item(name)
    return cad.add_entity(doc, None, "InsertBlock", cad.point(position), block.Name, scale, scale, scale, angle)


@mcp.tool()
@cad.on_sta
def block_edit(operation: Literal["rename", "explode"], target: str, new_name: str | None = None,
               drawing: str | None = None) -> dict:
    """重命名块定义，或按句柄分解块参照并返回新实体。分解会保留原参照。"""
    doc = _doc(drawing)
    if operation == "rename":
        if not new_name:
            raise CadError("请输入新块名。")
        block = doc.Blocks.Item(target)
        block.Name = new_name
        return {"name": str(block.Name)}
    entity = _entity(doc, target)
    if str(entity.ObjectName) not in ("AcDbBlockReference", "AcDbMInsertBlock"):
        raise CadError("该句柄未指向块参照。")
    return {"entities": [_info(item) for item in entity.Explode()]}


@mcp.tool()
@cad.on_sta
def boundary_create(kind: Literal["hatch", "region"], handles: list[str], pattern: str = "ANSI31",
                    drawing: str | None = None, pattern_file: str | None = None) -> dict:
    """由共面的闭合曲线创建图案填充或面域。填充句柄按外环顺序给出。"""
    if not handles:
        raise CadError("请提供闭合边界的实体句柄。")
    doc = _doc(drawing)
    objects = _array(cad.pythoncom.VT_DISPATCH, [_entity(doc, h)._oleobj_ for h in handles])
    if kind == "region":
        return {"entities": [_info(item) for item in doc.ModelSpace.AddRegion(objects)]}
    files = None
    support_path = None
    hatch = None
    try:
        if pattern_file:
            source = cad.file_path(pattern_file, ".pat")
            if not source.is_file() or source.stem.casefold() != pattern.casefold() or ";" in str(source.parent):
                raise CadError("自定义 PAT 必须存在且文件名与填充图案同名。")
            files = cad.application().Preferences.Files
            support_path = files.SupportPath
            files.SupportPath = str(source.parent) + ";" + support_path
        hatch = doc.ModelSpace.AddHatch(2 if files is not None else 0, pattern, True)
        hatch.AppendOuterLoop(objects)
        hatch.Evaluate()
        return {"entities": [_info(hatch)]}
    except Exception:
        if hatch is not None:
            hatch.Delete()
        raise
    finally:
        if files is not None:
            files.SupportPath = support_path


@mcp.tool()
@cad.on_sta
def library_linetype_apply(handle: str, name: str, file_path: str, drawing: str | None = None) -> dict:
    """从选定的 LIN 文件加载线型并应用到指定图元。"""
    path = cad.file_path(file_path, ".lin")
    if not path.is_file():
        raise CadError("线型文件不存在。")
    doc = _doc(drawing)
    linetypes = cad.retry_busy(lambda: doc.Linetypes)
    # Some AutoCAD COM proxies reject _NewEnum while supporting indexed access.
    count = cad.retry_busy(lambda: int(linetypes.Count))
    loaded = any(cad.retry_busy(lambda: str(linetypes.Item(index).Name)).casefold() == name.casefold()
                 for index in range(count))
    if not loaded:
        cad.retry_busy(lambda: linetypes.Load(name, str(path)))
    entity = _entity(doc, handle)
    cad.retry_busy(cad.set_property, entity, "Linetype", name)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def selection_get(drawing: str | None = None, limit: int = 50) -> dict:
    """读取用户在 AutoCAD 中选中的实体，最多返回 200 个句柄。"""
    if not 1 <= limit <= 200:
        raise CadError("数量必须在 1 至 200 之间。")
    selection = _doc(drawing).PickfirstSelectionSet
    total = int(selection.Count)
    return {"total": total, "entities": [_info(selection.Item(i)) for i in range(min(total, limit))]}


@mcp.tool()
@cad.on_sta
def view_zoom_window(first: Point, second: Point, drawing: str | None = None) -> dict:
    """将视图缩放到两个世界坐标点确定的窗口。"""
    app = cad.application()
    doc = cad.document(app, drawing)
    points = cad.point(first), cad.point(second)
    doc.Activate()
    app.ZoomWindow(*points)
    return {"drawing": str(doc.Name)}


@mcp.tool()
@cad.on_sta
def view_direction(direction: Point, drawing: str | None = None) -> dict:
    """设置活动视口的观察方向，例如 [1, 1, 1] 为等轴测方向之一。"""
    vector = cad.point(direction)
    if not any(direction):
        raise CadError("观察方向不能为零向量。")
    doc = _doc(drawing)
    doc.Activate()
    viewport = doc.ActiveViewport
    viewport.Direction = vector
    doc.ActiveViewport = viewport
    return {"direction": list(viewport.Direction)}


@mcp.tool()
@cad.on_sta
def layout_manage(operation: Literal["list", "create", "activate"], name: str | None = None,
                  drawing: str | None = None) -> dict:
    """列出、创建或激活布局。激活图纸布局后切换至图纸空间。"""
    doc = _doc(drawing)
    if operation == "list":
        return {"active": str(doc.ActiveLayout.Name),
                "layouts": [{"name": str(item.Name), "model": bool(item.ModelType)} for item in doc.Layouts]}
    if not name:
        raise CadError("请输入布局名称。")
    if operation == "create":
        if any(str(item.Name).casefold() == name.casefold() for item in doc.Layouts):
            raise CadError("同名布局已存在。")
        return {"name": str(doc.Layouts.Add(name).Name)}
    layout = doc.Layouts.Item(name)
    doc.Activate()
    doc.ActiveLayout = layout
    if not layout.ModelType:
        doc.MSpace = False
    return {"active": str(doc.ActiveLayout.Name)}


@mcp.tool()
@cad.on_sta
def viewport_create(layout: str, center: Point, width: float, height: float,
                    drawing: str | None = None) -> dict:
    """在指定图纸布局上创建并开启浮动视口。"""
    _positive(width, height)
    doc = _doc(drawing)
    target = doc.Layouts.Item(layout)
    if target.ModelType:
        raise CadError("浮动视口需要图纸布局。")
    point = cad.point(center)
    doc.Activate()
    doc.ActiveLayout = target
    doc.MSpace = False
    viewport = doc.PaperSpace.AddPViewport(point, width, height)
    try:
        viewport.Display(True)
        return _info(viewport)
    except Exception:
        viewport.Delete()
        raise


@mcp.tool()
@cad.on_sta
def drawing_export(path: str, format: Literal["pdf", "dxf", "dwg"],
                   drawing: str | None = None, pdf_device: str = "DWG To PDF.pc3") -> dict:
    """输出新文件。PDF 使用当前布局和指定 PC3，DXF 和 DWG 通过另存并切换图档路径。"""
    destination = _output(path, "." + format)
    doc = _doc(drawing)
    if format == "dwg":
        doc.SaveAs(str(destination))
    elif format == "dxf":
        # ac2018_dxf 是 AutoCAD 2026 使用的 DXF 版本枚举。
        doc.SaveAs(str(destination), 65)
    else:
        doc.Activate()
        original = doc.GetVariable("BACKGROUNDPLOT")
        try:
            doc.SetVariable("BACKGROUNDPLOT", 0)
            if not doc.Plot.PlotToFile(str(destination), pdf_device):
                raise CadError("打印失败。请检查当前布局和 PDF 打印设备。")
        finally:
            doc.SetVariable("BACKGROUNDPLOT", original)
    return {"path": str(destination)}


@mcp.tool()
@cad.on_sta
def xref_attach(path: str, name: str, position: Point, overlay: bool = False,
                drawing: str | None = None) -> dict:
    """以单位比例附加外部 DWG，支持覆盖式参照。"""
    source = cad.file_path(path, ".dwg", True)
    doc = _doc(drawing)
    return cad.add_entity(doc, None, "AttachExternalReference", str(source), name,
                          cad.point(position), 1.0, 1.0, 1.0, 0.0, overlay)


@mcp.tool()
@cad.on_sta
def xref_manage(name: str, operation: Literal["reload", "unload", "bind", "detach"],
                drawing: str | None = None) -> dict:
    """按块名重载、卸载、绑定或拆离外部参照。"""
    block = _doc(drawing).Blocks.Item(name)
    if not block.IsXRef:
        raise CadError("指定块不是外部参照。")
    if operation == "bind":
        block.Bind(True)
    else:
        getattr(block, {"reload": "Reload", "unload": "Unload", "detach": "Detach"}[operation])()
    return {"name": name, "operation": operation}


@mcp.tool()
@cad.on_sta
def system_variable(name: str, value: int | float | str | None = None,
                    drawing: str | None = None) -> dict:
    """读取系统变量，或写入与当前变量类型匹配的标量值。"""
    doc = _doc(drawing)
    if value is not None:
        current = doc.GetVariable(name)
        kind = {int: cad.pythoncom.VT_I2, float: cad.pythoncom.VT_R8, str: cad.pythoncom.VT_BSTR}.get(type(current))
        if kind is None or type(current) is not type(value):
            raise CadError("新值的数据类型必须与标量系统变量一致。")
        if type(value) is int and not -32768 <= value <= 32767:
            kind = cad.pythoncom.VT_I4
        doc.SetVariable(name, cad.VARIANT(kind, value))
    result = doc.GetVariable(name)
    return {"name": name, "value": list(result) if isinstance(result, tuple) else result}


@mcp.tool()
@cad.on_sta
def command_send(command: str, drawing: str | None = None) -> dict:
    """向 AutoCAD 提交原生命令。需在服务环境中显式开启，返回仅表示已提交。"""
    if os.environ.get("AUTOCAD_MCP_ENABLE_COMMAND") != "1":
        raise CadError("原生命令功能未开启。请将 AUTOCAD_MCP_ENABLE_COMMAND 设为 1。")
    if not command.strip() or any(char in command for char in "\r\n\x00"):
        raise CadError("请提交一行非空命令，参数以空格分隔。")
    _doc(drawing).SendCommand(command.strip() + "\n")
    return {"submitted": True}


@mcp.tool()
@cad.on_sta
def drawing_undo(drawing: str | None = None) -> dict:
    """请求撤销指定图档中的上一步 AutoCAD 操作。"""
    app = cad.application()
    if not app.GetAcadState().IsQuiescent:
        raise CadError("AutoCAD 正在执行操作，请等待其空闲。")
    cad.document(app, drawing).SendCommand("_.U\n")
    return {"submitted": True}


@mcp.tool()
@cad.on_sta
def coordinate_translate(point: Point, source: Literal["wcs", "ucs", "dcs"],
                         target: Literal["wcs", "ucs", "dcs"], displacement: bool = False,
                         drawing: str | None = None) -> dict:
    """在世界、用户、显示坐标系之间转换点或位移向量。"""
    systems = {"wcs": 0, "ucs": 1, "dcs": 2}
    doc = _doc(drawing)
    return {"point": list(doc.Utility.TranslateCoordinates(cad.point(point), systems[source],
                                                            systems[target], displacement))}


@mcp.tool()
@cad.on_sta
def application_display(visible: bool | None = None, crosshair_size: int | None = None) -> dict:
    """读取或修改窗口可见性与十字光标大小，大小范围 1 至 100。"""
    app = cad.application()
    if crosshair_size is not None:
        if not 1 <= crosshair_size <= 100:
            raise CadError("十字光标大小必须在 1 至 100 之间。")
        app.Preferences.Display.CursorSize = crosshair_size
    if visible is not None:
        app.Visible = visible
    return {"visible": bool(app.Visible), "crosshair_size": int(app.Preferences.Display.CursorSize)}


@mcp.tool()
@cad.on_sta
def entity_xdata(handle: str, app_name: str, text: str | None = None,
                 drawing: str | None = None) -> dict:
    """读写实体的单条字符串 XData。写入将替换该应用名下已有数据。"""
    doc = _doc(drawing)
    obj = _entity(doc, handle)
    if not app_name or len(app_name) > 31:
        raise CadError("扩展数据应用名长度必须为 1 至 31 个字符。")
    if text is None:
        typed = gencache.EnsureDispatch(obj._oleobj_)
        types, values = typed.GetXData(app_name)
        return {"app_name": app_name, "codes": list(types or []), "values": list(values or [])}
    if len(text.encode("utf-8")) > 255:
        raise CadError("扩展数据字符串不能超过 255 个 UTF-8 字节。")
    if not any(str(item.Name).casefold() == app_name.casefold() for item in doc.RegisteredApplications):
        doc.RegisteredApplications.Add(app_name)
    obj.SetXData(_array(cad.pythoncom.VT_I2, (1001, 1000)),
                 _array(cad.pythoncom.VT_VARIANT, (app_name, text)))
    return {"app_name": app_name, "text": text}


@mcp.tool()
@cad.on_sta
def selection_manage(name: str, operation: Literal["set", "read", "delete"],
                     handles: list[str] | None = None, drawing: str | None = None) -> dict:
    """创建或替换命名选择集，按句柄读取选择集，或删除选择集本身。"""
    if not name.strip():
        raise CadError("请输入选择集名称。")
    doc = _doc(drawing)
    sets = doc.SelectionSets
    selection = next((item for item in sets if str(item.Name).casefold() == name.casefold()), None)
    if operation == "set":
        if handles is None or not 1 <= len(handles) <= 200 or len({h.upper() for h in handles}) != len(handles):
            raise CadError("请提供 1 至 200 个不重复的实体句柄。")
        entities = [_entity(doc, handle) for handle in handles]
        if selection is None:
            selection = sets.Add(name)
            try:
                selection.AddItems(_array(cad.pythoncom.VT_DISPATCH, [obj._oleobj_ for obj in entities]))
            except Exception:
                selection.Delete()
                raise
        else:
            previous = [selection.Item(i)._oleobj_ for i in range(selection.Count)]
            selection.Clear()
            try:
                selection.AddItems(_array(cad.pythoncom.VT_DISPATCH, [obj._oleobj_ for obj in entities]))
            except Exception:
                if previous:
                    selection.AddItems(_array(cad.pythoncom.VT_DISPATCH, previous))
                raise
    elif selection is None:
        raise CadError("未找到指定的命名选择集。")
    if operation == "delete":
        selection.Delete()
        return {"deleted": name}
    return {"name": str(selection.Name), "total": int(selection.Count),
            "entities": [_info(selection.Item(i)) for i in range(min(selection.Count, 200))]}


@mcp.tool()
def geometry_measure(first: Point, second: Point, third: Point | None = None) -> dict:
    """计算两点距离。传入第三点时，同时计算以第二点为顶点的夹角。"""
    a, b = cad.coordinates(first), cad.coordinates(second)
    result = {"distance": dist(a, b)}
    if third is not None:
        c = cad.coordinates(third)
        u = [x - y for x, y in zip(a, b)]
        v = [x - y for x, y in zip(c, b)]
        length_u, length_v = hypot(*u), hypot(*v)
        if not length_u or not length_v:
            raise CadError("夹角的两条边都必须具有非零长度。")
        cosine = sum((x / length_u) * (y / length_v) for x, y in zip(u, v))
        angle = acos(max(-1.0, min(1.0, cosine)))
        result.update(angle_radians=angle, angle_degrees=degrees(angle))
    return result
