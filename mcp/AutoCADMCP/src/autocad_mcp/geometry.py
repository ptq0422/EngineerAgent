from math import isfinite
from collections.abc import Sequence
import re
from typing import Literal

from win32com.client import gencache

from . import activex as cad
from .protocol import CadError, DimensionPoints, Point, PolylineVertices, mcp

_ENTITY_INTERFACE_IIDS = {
    "AcDbArc": ("{99E613C9-9B3B-43B2-99B7-76DA8877C37E}", "IAcadArc"),
    "AcDbBlockReference": ("{B1C3F89C-366A-41D0-9FFD-B49D47D0149B}", "IAcadBlockReference"),
    "AcDbCircle": ("{32A08AE9-632C-46F9-936A-7A0D6D02663B}", "IAcadCircle"),
    "AcDbLine": ("{0C3FF8D9-DF63-4B64-8291-B04431B64553}", "IAcadLine"),
    "AcDbMText": ("{40294D17-F10C-4A4C-B73A-53DF64E91750}", "IAcadMText"),
    "AcDbPolyline": ("{365FEF00-D730-41E7-BE17-C5767CB27E74}", "IAcadLWPolyline"),
    "AcDbText": ("{3FADAC5A-EEF7-4F9D-A3C9-43C788704232}", "IAcadText"),
}


def _typed_entity(entity):
    interface_info = _ENTITY_INTERFACE_IIDS.get(str(entity.ObjectName))
    if interface_info is None:
        return entity
    interface_iid, interface_name = interface_info
    try:
        interface = entity._oleobj_.QueryInterface(cad.pywintypes.IID(interface_iid))
        module = gencache.GetModuleForCLSID(cad.pywintypes.IID(interface_iid))
        return getattr(module, interface_name)(interface)
    except (AttributeError, TypeError, cad.pywintypes.com_error):
        return entity


def _block_name(entity):
    for candidate in (entity, _typed_entity(entity)):
        try:
            return str(candidate.Name)
        except (AttributeError, cad.pywintypes.com_error):
            continue
    return None


def _doc(drawing):
    return cad.ready_document(drawing)[1]


@mcp.tool()
@cad.on_sta
def sheet_title_attributes(handle: str, values: dict[str, str] | None = None, drawing: str | None = None) -> dict:
    """Read or update editable attributes on the title-block reference identified by its handle."""
    doc = _doc(drawing)
    block = cad.retry_busy(doc.HandleToObject, handle)
    if str(block.ObjectName) != "AcDbBlockReference" or not block.HasAttributes:
        raise CadError("标题栏句柄没有指向可填写的属性块。")
    items = {str(item.TagString).upper(): item for item in block.GetAttributes()}
    updates = {tag.upper(): text for tag, text in (values or {}).items()}
    unknown = updates.keys() - items.keys()
    if unknown:
        raise CadError("找不到标题栏属性：" + "、".join(sorted(unknown)))
    for tag, text in updates.items():
        cad.retry_busy(cad.set_property, items[tag], "TextString", text)
    return {"values": cad.retry_busy(lambda: {tag: str(item.TextString) for tag, item in items.items()})}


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


def _inspect_info(doc, entity, reference_counts=None):
    result = _info(entity)
    result["editable_model_space"] = int(entity.OwnerID) == int(doc.ModelSpace.ObjectID)
    try:
        lower, upper = cad.retry_busy(cad.lookup_member(entity, "GetBoundingBox"))
        result["bounds"] = [list(lower), list(upper)]
    except (AttributeError, cad.pywintypes.com_error):
        pass
    unavailable = []
    if result["type"] == "AcDbBlockReference":
        name = _block_name(entity)
        if name is None:
            unavailable.append("block_name")
        else:
            result["block_name"] = name
            if reference_counts is None:
                result["reference_count"] = sum(1 for item in doc.ModelSpace
                                                 if str(item.ObjectName) == "AcDbBlockReference"
                                                 and _block_name(item) == result["block_name"])
            else:
                result["reference_count"] = reference_counts.get(result["block_name"], 0)
    typed_entity = entity if result["type"] == "AcDbBlockReference" else _typed_entity(entity)
    properties = {
        "color_index": "ColorIndex", "linetype": "Linetype", "lineweight": "Lineweight",
        "transparency": "EntityTransparency", "coordinates": "Coordinates",
        "start": "StartPoint", "end": "EndPoint", "center": "Center",
        "insertion_point": "InsertionPoint", "length": "Length", "area": "Area",
        "radius": "Radius", "volume": "Volume", "text": "TextString",
        "measurement": "Measurement", "text_override": "TextOverride", "style_name": "StyleName",
        "closed": "Closed", "pattern_name": "PatternName",
        "text_height": "TextHeight", "rotation": "Rotation", "x_scale_factor": "XScaleFactor",
        "y_scale_factor": "YScaleFactor", "z_scale_factor": "ZScaleFactor",
    }
    if "Dimension" in result["type"]:
        properties["dimension_scale"] = "ScaleFactor"
    if result["type"] in {"AcDbAlignedDimension", "AcDbRotatedDimension", "AcDbDiametricDimension", "AcDbRadialDimension"}:
        properties["measurement_scale"] = "LinearScaleFactor"
    if result["type"] == "AcDbPolyline" or "Dimension" in result["type"]:
        properties["normal"] = "Normal"
    required = {
        "AcDbCircle": ("center", "radius"),
        "AcDbArc": ("center", "radius", "start", "end"),
        "AcDbLine": ("start", "end", "length"),
        "AcDbPolyline": ("coordinates", "length"),
        "AcDb2dPolyline": ("coordinates", "length"),
        "AcDb3dPolyline": ("coordinates", "length"),
        "AcDbText": ("insertion_point", "text", "text_height"),
        "AcDbMText": ("insertion_point", "text", "text_height"),
        "AcDbBlockReference": ("block_name", "insertion_point"),
    }
    for key, member in properties.items():
        try:
            value = typed_entity.TrueColor.ColorIndex if key == "color_index" else getattr(typed_entity, member)
        except (AttributeError, cad.pywintypes.com_error):
            if key in required.get(result["type"], ()):
                unavailable.append(key)
            continue
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            value = list(value)
        result[key] = value
    if result["type"] == "AcDbPolyline" and "coordinates" in result and "closed" in result:
        raw = result["coordinates"]
        result["vertices"] = [raw[i:i + 2] for i in range(0, len(raw), 2)]
        try:
            result["bulges"] = [float(typed_entity.GetBulge(i))
                               for i in range(len(result["vertices"]) - (not result["closed"]))]
        except (AttributeError, cad.pywintypes.com_error):
            unavailable.append("bulges")
    if result["type"] == "AcDbBlockReference":
        try:
            if bool(typed_entity.HasAttributes):
                result["block_attributes"] = [
                    {"handle": str(attribute.Handle), "tag": str(attribute.TagString),
                     "text": str(attribute.TextString),
                     "insertion_point": list(attribute.InsertionPoint)}
                    for attribute in typed_entity.GetAttributes()
                ]
            else:
                result["block_attributes"] = []
        except (AttributeError, cad.pywintypes.com_error):
            result["block_attributes"] = None
            unavailable.append("block_attributes")
    if result["type"] == "AcDbCircle" and ("center" not in result or "radius" not in result):
        bounds = result.get("bounds")
        if bounds and len(bounds) == 2 and all(len(point) >= 2 for point in bounds):
            lower, upper = bounds
            width, height = abs(upper[0] - lower[0]), abs(upper[1] - lower[1])
            depth = abs(upper[2] - lower[2]) if len(lower) > 2 and len(upper) > 2 else None
            if abs(width - height) <= max(width, height, 1) * 1e-9 and depth is not None and depth <= 1e-9:
                result.setdefault("center", [(lower[index] + upper[index]) / 2 for index in range(3)])
                result.setdefault("radius", width / 2)
                unavailable = [field for field in unavailable if field not in ("center", "radius")]
    result["missing_fields"] = [key for key in required.get(result["type"], ()) if key not in result]
    result["unavailable_fields"] = unavailable
    return result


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
                  layer: str | None = None, drawing: str | None = None, bulges: list[float] | None = None) -> dict:
    """绘制轻量二维多段线。bulges 是每段凸度，0 为直线，非零为真圆弧。"""
    if len(vertices) < (3 if closed else 2) or any(
        len(v) != 2 or not all(map(isfinite, v)) for v in vertices
    ):
        raise CadError("请提供足够的二维有限坐标顶点。")
    if bulges is not None:
        ends = vertices[1:] + (vertices[:1] if closed else [])
        if (len(bulges) != len(ends) or not all(map(isfinite, bulges))
                or any(bulge and start == end for start, end, bulge in zip(vertices, ends, bulges))):
            raise CadError("bulges 必须为每段提供有限凸度，非零凸度须连接不同顶点。")

    def set_bulges(entity):
        for index, bulge in enumerate(bulges):
            if bulge:
                cad.retry_busy(lambda index=index, bulge=bulge: entity.SetBulge(index, bulge))

    points = _array(cad.pythoncom.VT_R8, (value for vertex in vertices for value in vertex))
    return cad.add_entity(_doc(drawing), layer, "AddLightWeightPolyline", points, properties={"Closed": closed},
                          configure=set_bulges if bulges is not None else None)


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
    return _inspect_info(doc, entity)


@mcp.tool()
@cad.on_sta
def drawing_entity_catalog(drawing: str | None = None, layer: str | None = None,
                          object_type: str | None = None, limit: int = 5000) -> dict:
    """Read a bounded model-space entity catalog with properties and bounds."""
    if not 1 <= limit <= 10000:
        raise CadError("图元清单数量上限必须在 1 至 10000 之间。")
    doc = _doc(drawing)
    entities = []
    matched_count = 0
    reference_counts = {}
    model_entities = list(doc.ModelSpace)
    for entity in model_entities:
        if str(entity.ObjectName) == "AcDbBlockReference":
            name = _block_name(entity)
            if name is None:
                continue
            reference_counts[name] = reference_counts.get(name, 0) + 1
    for entity in model_entities:
        if layer is not None and str(entity.Layer).casefold() != layer.casefold():
            continue
        if object_type is not None and str(entity.ObjectName).casefold() != object_type.casefold():
            continue
        matched_count += 1
        if len(entities) < limit:
            entities.append(_inspect_info(doc, entity, reference_counts))
    return {"entities": entities, "matched_count": matched_count, "truncated": matched_count > limit}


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


def _editable_entity(doc, handle, types):
    entity = _entity(doc, handle)
    if (str(entity.ObjectName) not in types or int(entity.OwnerID) != int(doc.ModelSpace.ObjectID)):
        raise CadError(f"实体 #{handle} 的类型或所属空间不支持此几何修改。")
    if doc.Layers.Item(entity.Layer).Lock:
        raise CadError(f"实体 #{handle} 所在图层已锁定。")
    return _typed_entity(entity)


@mcp.tool()
@cad.on_sta
def line_set_endpoints(handle: str, start: Point, end: Point, drawing: str | None = None) -> dict:
    """修改模型空间原生直线端点，保留句柄和样式。"""
    entity = _editable_entity(_doc(drawing), handle, {"AcDbLine"})
    first, last = cad.coordinates(start), cad.coordinates(end)
    if first == last:
        raise CadError("直线端点不能重合。")
    cad.retry_busy(cad.set_property, entity, "StartPoint", cad.point(first))
    cad.retry_busy(cad.set_property, entity, "EndPoint", cad.point(last))
    cad.retry_busy(entity.Update)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def polyline_set_vertices(handle: str, vertices: PolylineVertices, bulges: list[float], drawing: str | None = None) -> dict:
    """修改二维轻量多段线的已有顶点和凸度，保留拓扑、句柄和图层。"""
    entity = _editable_entity(_doc(drawing), handle, {"AcDbPolyline"})
    if tuple(entity.Normal) != (0, 0, 1):
        raise CadError("轻量多段线的顶点必须位于标准二维平面。")
    ends = vertices[1:] + (vertices[:1] if entity.Closed else [])
    if (len(vertices) * 2 != len(entity.Coordinates) or len(bulges) != len(ends)
            or not all(isfinite(value) for point in vertices for value in point)
            or not all(map(isfinite, bulges)) or any(a == b for a, b in zip(vertices, ends))):
        raise CadError("顶点数量或相邻顶点无效。凸度须按每段提供。")
    points = _array(cad.pythoncom.VT_R8, (value for vertex in vertices for value in vertex))
    cad.retry_busy(cad.set_property, entity, "Coordinates", points)
    for i, bulge in enumerate(bulges):
        cad.retry_busy(entity.SetBulge, i, bulge)
    cad.retry_busy(entity.Update)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def linear_dimension_slide(handle: str, delta: Point, drawing: str) -> dict:
    """沿标准二维线性尺寸平移文字，保留测量点。"""
    if not drawing or not re.fullmatch(r"[A-Fa-f0-9]{1,16}", handle):
        raise CadError("需要指定图纸和有效的线性标注句柄。")
    entity = _editable_entity(_doc(drawing), handle, {"AcDbRotatedDimension", "AcDbAlignedDimension"})
    shift = cad.coordinates(delta)
    before = tuple(entity.TextPosition)
    if tuple(entity.Normal) != (0, 0, 1) or before[2] != 0 or shift[2] != 0:
        raise CadError("仅支持标准 XY 平面上的线性标注。")
    cad.retry_busy(cad.set_property, entity, "TextPosition", cad.point([x+y for x,y in zip(before, shift)]))
    cad.retry_busy(entity.Update)
    return {"reverse": [x-y for x,y in zip(before, entity.TextPosition)]}


@mcp.tool()
@cad.on_sta
def diameter_set_text_position(handle: str, position: Point, drawing: str) -> dict:
    """仅调整模型空间标准二维直径标注的原生文字位置，保留测量与样式。"""
    if not drawing or not re.fullmatch(r"[A-Fa-f0-9]{1,16}", handle):
        raise CadError("需要指定图纸和有效的直径标注句柄。")
    entity = _editable_entity(_doc(drawing), handle, {"AcDbDiametricDimension"})
    if tuple(entity.Normal) != (0, 0, 1) or cad.coordinates(position)[2] != 0 or entity.TextPosition[2] != 0:
        raise CadError("仅支持标准 XY 平面上的直径标注。")
    cad.retry_busy(cad.set_property, entity, "TextPosition", cad.point(position))
    cad.retry_busy(entity.Update)
    return _info(entity)


@mcp.tool()
@cad.on_sta
def dimension_set_witnesses(handle: str, first: Point, second: Point, dimension_point: Point | None = None,
                            text_override: str | None = None, drawing: str | None = None) -> dict:
    """更新标准平面无外部关联的原生线性尺寸测量点，保留句柄和原尺寸样式。"""
    if not re.fullmatch(r"[A-Fa-f0-9]{1,16}", handle):
        raise CadError("尺寸句柄无效。")
    doc = _doc(drawing)
    entity = _editable_entity(doc, handle, {"AcDbRotatedDimension", "AcDbAlignedDimension"})
    if tuple(entity.Normal) != (0, 0, 1):
        raise CadError("当前尺寸的测量点未处于标准 XY 平面。")
    points = {13: cad.coordinates(first), 14: cad.coordinates(second)}
    if dimension_point is not None:
        points[10] = cad.coordinates(dimension_point)
    if points[13] == points[14] or any(point[2] != 0 for point in points.values()):
        raise CadError("尺寸需要标准 XY 平面中两个不同的测量点。")
    # The rotated ActiveX type has no witness setters. Send only a fixed DXF edit with validated numbers.
    substitutions = " ".join(f'(setq ed (subst (list {code} {" ".join(format(n, ".17f") for n in point)}) (assoc {code} ed) ed))'
                             for code, point in points.items())
    status = "USERI5"
    read = cad.lookup_member(doc, "GetVariable")
    write = cad.lookup_member(doc, "SetVariable")
    send = cad.lookup_member(doc, "SendCommand")
    original = int(cad.retry_busy(read, status))
    command = (f'((lambda (/ en ed dn) (setq en (handent "{handle}")) '
               f'(setvar "{status}" -1) '
               '(if (and en (setq ed (entget en)) (assoc 10 ed) (assoc 13 ed) (assoc 14 ed) '
               '(equal 0.0 (caddr (cdr (assoc 13 ed))) 1e-8) (equal 0.0 (caddr (cdr (assoc 14 ed))) 1e-8) '
               '(not (member (cons 102 "{ACAD_REACTORS") ed)) '
               '(not (and (setq dn (cdr (assoc 360 ed))) (dictsearch dn "ACAD_DIMASSOC")))) '
               f'(progn {substitutions} (if (entmod ed) (progn (entupd en) (setvar "{status}" -2))))) (princ)))\n')
    try:
        cad.retry_busy(write, status, cad.VARIANT(cad.pythoncom.VT_I2, 0))
        send(command)
        if cad.retry_busy(read, status) != -2:
            raise CadError(f"尺寸 #{handle} 有外部关联，或 AutoCAD 未确认测量点更新。")
        if text_override is not None:
            cad.retry_busy(cad.set_property, entity, "TextOverride", text_override)
        cad.retry_busy(cad.lookup_member(doc, "Regen"), 0)
    finally:
        cad.retry_busy(write, status, cad.VARIANT(cad.pythoncom.VT_I2, original))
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
                layer: str | None = None, drawing: str | None = None,
                style: str | None = None, alignment: Literal["center"] | None = None,
                width: float | None = None) -> dict:
    """创建单行文字，或在指定 width 时以左上角为锚点创建自动换行文字。"""
    _positive(height)
    doc = _doc(drawing)
    style_name = doc.TextStyles.Item(style).Name if style else None
    point = cad.point(insertion_point)

    def configure(entity):
        if style_name:
            cad.retry_busy(cad.set_property, entity, "StyleName", style_name)
        if width is not None:
            cad.retry_busy(cad.set_property, entity, "AttachmentPoint", 1)
            cad.retry_busy(cad.set_property, entity, "InsertionPoint", point)
            cad.retry_busy(cad.set_property, entity, "Height", height)
            cad.retry_busy(lambda: entity.Update())
        elif alignment == "center":
            cad.retry_busy(cad.set_property, entity, "Alignment", 1)
            cad.retry_busy(cad.set_property, entity, "TextAlignmentPoint", point)
            cad.retry_busy(lambda: entity.Update())

    if width is not None:
        _positive(width)
        content = (content.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
                   .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\P"))
        result = cad.add_entity(doc, layer, "AddMText", point, width, content, configure=configure)
    else:
        result = cad.add_entity(doc, layer, "AddText", content, point, height, configure=configure)
    return _info(_entity(doc, result["handle"])) if style_name else result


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
def text_style_create(name: str, font_file: str, drawing: str | None = None,
                      reuse_existing: bool = False) -> dict:
    """创建文字样式。reuse_existing 为真时保留已有同名样式及其字体。"""
    doc = _doc(drawing)
    style = next((item for item in doc.TextStyles if str(item.Name).casefold() == name.casefold()), None)
    if style is not None:
        if reuse_existing:
            return {"name": str(style.Name), "font_file": str(style.fontFile)}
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
def dimension_create(kind: Literal["aligned", "rotated", "angular", "radial", "diametric"],
                     points: DimensionPoints, leader_length: float = 0,
                     layer: str | None = None, drawing: str | None = None, rotation: float = 0,
                     annotation_scale: float | None = None, text_position: Point | None = None,
                     measurement_scale: float | None = None,
                     diameter_prefix: bool = False, nominal_only: bool = False,
                     diameter_layout: Literal["outside", "outside_shared_center"] | None = None) -> dict:
    """创建尺寸。diameter_layout 可外置直径标注或共用同心标记。annotation_scale 调整文字和箭头；measurement_scale 换算放大视图的长度、直径或半径显示值。"""
    method, count = {"aligned": ("AddDimAligned", 3), "rotated": ("AddDimRotated", 3), "angular": ("AddDimAngular", 4),
                     "radial": ("AddDimRadial", 2), "diametric": ("AddDimDiametric", 2)}[kind]
    if len(points) != count:
        raise CadError(f"该标注需要 {count} 个坐标点。")
    args = [cad.point(point) for point in points]
    if kind == "rotated":
        if not isfinite(rotation):
            raise CadError("尺寸线旋转角必须为有限数。")
        args.append(rotation)
    if count == 2:
        if not isfinite(leader_length) or leader_length < 0:
            raise CadError("引线长度必须是非负有限数。")
        args.append(leader_length)
    if annotation_scale is not None:
        _positive(annotation_scale)
    if measurement_scale is not None:
        _positive(measurement_scale)
        if kind == "angular":
            raise CadError("角度尺寸无需设置测量比例。")

    if diameter_prefix and kind != "rotated":
        raise CadError("直径前缀仅用于投影线性尺寸。")
    if diameter_layout and kind != "diametric":
        raise CadError("仅直径标注可设置外置尺寸线。")

    def configure_dimension(entity):
        if nominal_only:
            # Override only this new entity. Preserve the source drawing's named styles.
            cad.retry_busy(cad.set_property, entity, "ToleranceDisplay", 0)
            if cad.retry_busy(lambda: entity.ToleranceDisplay) != 0:
                raise CadError("模板尺寸公差未能关闭。")
            if annotation_scale is not None:
                for prop, value in (("TextStyle", "ENGINEER_CN"), ("TextHeight", 2.5),
                                    ("ArrowheadSize", 2.5), ("ScaleFactor", 1.0)):
                    cad.retry_busy(cad.set_property, entity, prop, value)
            if kind != "angular":
                cad.retry_busy(cad.set_property, entity, "LinearScaleFactor", measurement_scale or 1.0)
                cad.retry_busy(cad.set_property, entity, "PrimaryUnitsPrecision", 4)
                cad.retry_busy(cad.set_property, entity, "SuppressTrailingZeros", True)
        if diameter_prefix:
            cad.retry_busy(cad.set_property, entity, "TextPrefix", "%%c")
        if diameter_layout:
            cad.retry_busy(cad.set_property, entity, "ForceLineInside", False)
            # AutoCAD AcDimCenterType: acCenterNone=2, acCenterMark=0.
            center_type = 2 if diameter_layout == "outside_shared_center" else 0
            cad.retry_busy(cad.set_property, entity, "CenterType", center_type)
        if measurement_scale is not None:
            cad.retry_busy(cad.set_property, entity, "LinearScaleFactor", measurement_scale)
        if annotation_scale is not None:
            factor = cad.retry_busy(lambda: float(entity.ScaleFactor))
            if factor > 0:
                cad.retry_busy(cad.set_property, entity, "ScaleFactor", factor * annotation_scale)
        if text_position is not None:
            cad.retry_busy(cad.set_property, entity, "TextPosition", cad.point(text_position))
        cad.retry_busy(lambda: entity.Update())

    return cad.add_entity(_doc(drawing), layer, method, *args,
                          configure=configure_dimension if nominal_only or diameter_prefix or diameter_layout or any(value is not None for value in
                              (annotation_scale, text_position, measurement_scale)) else None)

