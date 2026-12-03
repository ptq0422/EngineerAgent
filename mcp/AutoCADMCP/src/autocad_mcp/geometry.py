from math import isfinite
from typing import Literal

from . import activex as cad
from .protocol import CadError, DimensionPoints, Point, PolylineVertices, mcp


def _doc(drawing):
    return cad.ready_document(drawing)[1]


def _positive(*values):
    if any(not isfinite(value) or value <= 0 for value in values):
        raise CadError("尺寸必须为有限正数。")


def _array(kind, values):
    return cad.VARIANT(cad.pythoncom.VT_ARRAY | kind, tuple(values))


def _entity(doc, handle):
    entity = doc.HandleToObject(handle)
    if not hasattr(entity, "Layer"):
        raise CadError("该句柄未指向可绘制实体。")
    return entity


def _info(entity):
    return {"handle": str(entity.Handle), "type": str(entity.ObjectName), "layer": str(entity.Layer)}


def _color(obj, index):
    if not 1 <= index <= 255:
        raise CadError("ACI 颜色索引必须在 1 至 255 之间。")
    color = obj.TrueColor
    color.ColorIndex = index
    obj.TrueColor = color


@mcp.tool()
@cad.on_sta
def acad_connect() -> dict:
    """连接已运行的 AutoCAD，返回版本、窗口句柄和可用状态。"""
    app = cad.application()
    return {"version": str(app.Version), "hwnd": int(app.HWND),
            "quiescent": bool(app.GetAcadState().IsQuiescent)}


@mcp.tool()
@cad.on_sta
def acad_quit() -> dict:
    """关闭 AutoCAD。所有已打开的图档都必须处于已保存状态。"""
    app = cad.application()
    dirty = [str(doc.Name) for doc in cad.open_documents(app) if not doc.Saved]
    if dirty:
        raise CadError("请先保存或关闭含未保存更改的图档：" + "、".join(dirty))
    app.Quit()
    return {"closed": True}


@mcp.tool()
@cad.on_sta
def draw_arc(center: Point, radius: float, start_angle: float, end_angle: float,
             layer: str | None = None, drawing: str | None = None) -> dict:
    """在模型空间绘制圆弧，起止角用弧度。"""
    _positive(radius)
    if not all(map(isfinite, (start_angle, end_angle))):
        raise CadError("圆弧角度必须为有限数。")
    return cad.add_entity(_doc(drawing), layer, "AddArc", cad.point(center), radius, start_angle, end_angle)


@mcp.tool()
@cad.on_sta
def draw_polyline(vertices: PolylineVertices, closed: bool = False,
                  layer: str | None = None, drawing: str | None = None) -> dict:
    """绘制轻量二维多段线。各顶点为 [x, y]，闭合线至少需要三个顶点。"""
    if len(vertices) < (3 if closed else 2) or any(
        len(v) != 2 or not all(map(isfinite, v)) for v in vertices
    ):
        raise CadError("请提供足够的二维有限坐标顶点。")
    points = _array(cad.pythoncom.VT_R8, (value for vertex in vertices for value in vertex))
    return cad.add_entity(_doc(drawing), layer, "AddLightWeightPolyline", points, properties={"Closed": closed})


@mcp.tool()
@cad.on_sta
def draw_solid(shape: Literal["box", "cylinder", "sphere"], center: Point,
               dimensions: list[float], layer: str | None = None,
               drawing: str | None = None) -> dict:
    """创建三维实体。尺寸依次为长宽高、半径和高度、或半径。"""
    method, count = {"box": ("AddBox", 3), "cylinder": ("AddCylinder", 2),
                     "sphere": ("AddSphere", 1)}[shape]
    if len(dimensions) != count:
        raise CadError(f"该实体需要 {count} 个尺寸参数。")
    _positive(*dimensions)
    return cad.add_entity(_doc(drawing), layer, method, cad.point(center), *dimensions)


@mcp.tool()
@cad.on_sta
def entity_find(drawing: str | None = None, layer: str | None = None,
                object_type: str | None = None, offset: int = 0, limit: int = 50) -> dict:
    """按图层名和 ActiveX 类型名筛选模型空间实体，结果按匹配项分页。"""
    if offset < 0 or not 1 <= limit <= 200:
        raise CadError("偏移量必须非负，每页数量必须在 1 至 200 之间。")
    results = []
    matched = 0
    for entity in _doc(drawing).ModelSpace:
        if layer is not None and str(entity.Layer).casefold() != layer.casefold():
            continue
        if object_type is not None and str(entity.ObjectName).casefold() != object_type.casefold():
            continue
        if matched >= offset:
            if len(results) == limit:
                return {"entities": results, "next_offset": offset + limit}
            results.append(_info(entity))
        matched += 1
    return {"entities": results, "next_offset": None}


@mcp.tool()
@cad.on_sta
def entity_inspect(handle: str, drawing: str | None = None) -> dict:
    """查询实体属性及该类型支持的坐标、长度、面积、半径和体积。"""
    doc = _doc(drawing)
    entity = _entity(doc, handle)
    result = _info(entity)
    result["editable_model_space"] = int(entity.OwnerID) == int(doc.ModelSpace.ObjectID)
    try:
        lower, upper = entity.GetBoundingBox()
        result["bounds"] = [list(lower), list(upper)]
    except (AttributeError, cad.pywintypes.com_error):
        pass
    if result["type"] == "AcDbBlockReference":
        result["block_name"] = str(entity.Name)
        result["reference_count"] = sum(1 for item in doc.ModelSpace
                                        if str(item.ObjectName) == "AcDbBlockReference" and str(item.Name) == str(entity.Name))
    properties = {"color_index": "ColorIndex", "linetype": "Linetype", "lineweight": "Lineweight",
                  "transparency": "EntityTransparency", "coordinates": "Coordinates",
                  "start": "StartPoint", "end": "EndPoint", "center": "Center",
                  "insertion_point": "InsertionPoint", "length": "Length", "area": "Area",
                  "radius": "Radius", "volume": "Volume", "text": "TextString"}
    for key, member in properties.items():
        try:
            value = entity.TrueColor.ColorIndex if key == "color_index" else getattr(entity, member)
        except (AttributeError, cad.pywintypes.com_error):
            continue
        result[key] = list(value) if isinstance(value, tuple) else value
    return result


@mcp.tool()
@cad.on_sta
def circle_set_radius(handle: str, radius: float, drawing: str | None = None) -> dict:
    """按句柄修改圆的半径，保留原圆心及实体句柄。"""
    _positive(radius)
    entity = _entity(_doc(drawing), handle)
    if str(entity.ObjectName) != "AcDbCircle":
        raise CadError("此句柄未指向圆实体。")
    cad.set_property(entity, "Radius", radius)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def entity_transform(handle: str, operation: Literal["move", "rotate", "scale", "mirror", "offset"],
                     base: Point | None = None, second: Point | None = None,
                     value: float | None = None, drawing: str | None = None) -> dict:
    """移动或镜像需两个点。旋转和缩放需基点及弧度或比例。偏移只需有符号距离。"""
    entity = _entity(_doc(drawing), handle)
    if operation in ("move", "mirror"):
        if base is None or second is None:
            raise CadError("移动与镜像需要两个坐标点。")
        args = cad.point(base), cad.point(second)
        if operation == "mirror":
            return {"entities": [_info(entity.Mirror(*args))]}
        entity.Move(*args)
    else:
        if value is None or not isfinite(value):
            raise CadError("此操作需要有限数值。")
        if operation == "offset":
            if value == 0:
                raise CadError("偏移距离不能为零。")
            return {"entities": [_info(item) for item in entity.Offset(value)]}
        if base is None:
            raise CadError("旋转与缩放需要基点。")
        if operation == "scale":
            _positive(value)
            entity.ScaleEntity(cad.point(base), value)
        else:
            entity.Rotate(cad.point(base), value)
    return {"entities": [_info(entity)]}


@mcp.tool()
@cad.on_sta
def entity_style(handle: str, property_name: Literal["color_index", "lineweight", "linetype",
                 "transparency", "layer"], value: int | str, drawing: str | None = None) -> dict:
    """修改实体的一项属性。线宽为 AutoCAD 枚举，透明度为 0 至 90 的字符串或 ByLayer、ByBlock。"""
    entity = _entity(_doc(drawing), handle)
    if property_name in ("color_index", "lineweight"):
        if type(value) is not int:
            raise CadError("颜色索引和线宽必须为整数。")
        if property_name == "color_index":
            _color(entity, value)
        else:
            entity.Lineweight = value
    else:
        if not isinstance(value, str):
            raise CadError("线型、图层和透明度必须为字符串。")
        setattr(entity, {"linetype": "Linetype", "layer": "Layer",
                         "transparency": "EntityTransparency"}[property_name], value)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def layer_update(name: str, property_name: Literal["visible", "frozen", "locked", "color_index"],
                 value: bool | int, drawing: str | None = None) -> dict:
    """修改图层的一项状态。可见、冻结和锁定使用布尔值，颜色使用 ACI 索引。"""
    layer = _doc(drawing).Layers.Item(name)
    if property_name == "color_index":
        if type(value) is not int:
            raise CadError("颜色索引必须为整数。")
        _color(layer, value)
    else:
        if type(value) is not bool:
            raise CadError("图层状态必须为布尔值。")
        cad.set_property(layer, {"visible": "LayerOn", "frozen": "Freeze", "locked": "Lock"}[property_name], value)
    return {"name": name, property_name: value}


@mcp.tool()
@cad.on_sta
def layer_delete(name: str, drawing: str | None = None) -> dict:
    """删除可删除的空图层。AutoCAD 会拒绝当前、保留或仍被引用的图层。"""
    _doc(drawing).Layers.Item(name).Delete()
    return {"deleted": name}


@mcp.tool()
@cad.on_sta
def text_create(content: str, insertion_point: Point, height: float,
                layer: str | None = None, drawing: str | None = None) -> dict:
    """在模型空间创建单行文字。"""
    _positive(height)
    return cad.add_entity(_doc(drawing), layer, "AddText", content, cad.point(insertion_point), height)


@mcp.tool()
@cad.on_sta
def text_update(handle: str, content: str | None = None, style: str | None = None,
                drawing: str | None = None) -> dict:
    """修改文字内容，或应用图档中现有的文字样式。"""
    doc = _doc(drawing)
    entity = _entity(doc, handle)
    if content is None and style is None:
        raise CadError("请提供文字内容或样式。")
    if style is not None:
        entity.StyleName = doc.TextStyles.Item(style).Name
    if content is not None:
        entity.TextString = content
    return _info(entity)


@mcp.tool()
@cad.on_sta
def text_style_create(name: str, font_file: str, drawing: str | None = None) -> dict:
    """创建文字样式，字体为 AutoCAD 可解析的 SHX 或 TTF 文件名或路径。"""
    doc = _doc(drawing)
    if any(str(style.Name).casefold() == name.casefold() for style in doc.TextStyles):
        raise CadError("同名文字样式已存在。")
    style = doc.TextStyles.Add(name)
    try:
        style.fontFile = font_file
    except Exception:
        style.Delete()
        raise
    return {"name": str(style.Name), "font_file": str(style.fontFile)}


@mcp.tool()
@cad.on_sta
def dimension_create(kind: Literal["aligned", "angular", "radial", "diametric"],
                     points: DimensionPoints, leader_length: float = 0,
                     layer: str | None = None, drawing: str | None = None) -> dict:
    """创建尺寸。points 中每个点为 [x, y] 或 [x, y, z]。aligned 依次传两个端点和文字位置，angular 传顶点、两边点和文字位置，radial 传圆心和圆周点，diametric 传直径两个端点。"""
    method, count = {"aligned": ("AddDimAligned", 3), "angular": ("AddDimAngular", 4),
                     "radial": ("AddDimRadial", 2), "diametric": ("AddDimDiametric", 2)}[kind]
    if len(points) != count:
        raise CadError(f"该标注需要 {count} 个坐标点。")
    args = [cad.point(point) for point in points]
    if count == 2:
        if not isfinite(leader_length) or leader_length < 0:
            raise CadError("引线长度必须是非负有限数。")
        args.append(leader_length)
    return cad.add_entity(_doc(drawing), layer, method, *args)

