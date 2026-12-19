from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import cos, isfinite, sin
import os
from pathlib import Path
import re
import time
import unicodedata

from win32com.client import gencache

from . import activex as cad
from .component_preview import add_previews
from .component_validation import library_files, load_sidecar, validate_library
from .geometry import _array, _positive
from .protocol import CadError, Point, mcp

_SOURCE_APP = "AUTOCADMCP_COMPONENT"
_cache = {}

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROOT = _PROJECT_ROOT / "components"

_DESIGNCENTER_CATEGORIES = {
    "Fasteners - Metric": "机械紧固件", "Fasteners - US": "机械紧固件", "Pipe Fittings": "管件",
    "Plant Process": "工艺", "Hydraulic - Pneumatic": "液压气动", "HVAC - Heating Ventilation Air Conditioning": "暖通",
    "Electrical Power": "电气", "Basic Electronics": "电子", "House Designer": "建筑",
    "Home - Space Planner": "空间布置", "Welding": "焊接",
}

_UNITS = {0: "unitless", 1: "inch", 2: "foot", 3: "mile", 4: "mm", 5: "cm", 6: "m", 7: "km",
          8: "microinch", 9: "mil", 10: "yard", 11: "angstrom", 12: "nanometer", 13: "micron",
          14: "decimeter", 15: "decameter", 16: "hectometer", 17: "gigameter",
          18: "astronomical_unit", 19: "light_year", 20: "parsec"}


@dataclass(frozen=True)
class LibraryFile:
    path: Path
    kind: str
    category: str
    identity: str
    relative_path: str = ""


def _library_roots(library_type=None):
    if library_type == "designcenter":
        if os.environ.get("AUTOCAD_MCP_WORKBENCH_ONLY") == "1":
            raise CadError("工作台只使用内置、用户和项目组件库。")
        samples = Path(os.environ.get("AUTOCAD_EXE", cad.DEFAULT_EXE)).parent / "Sample"
        for locale in ("zh-CN", "en-US"):
            root = samples / locale / "DesignCenter"
            if root.is_dir():
                return [(root, "designcenter", False)], []
        return [], ["未找到 AutoCAD 安装目录下的 DesignCenter 示例库。"]
    project = os.environ.get("AUTOCAD_MCP_PROJECT_COMPONENT_DIR", "").strip()
    root_value = os.environ.get("AUTOCAD_MCP_COMPONENTS_DIR", "").strip()
    builtin = Path(root_value) if root_value else _DEFAULT_ROOT
    configured = [Path(value.strip()) for value in os.environ.get("AUTOCAD_MCP_BLOCK_DIRS", "").split(os.pathsep)
                  if value.strip()]
    roots = [(Path(project), "project", False)] if project else []
    roots += [(builtin, "components", True), *((path, "custom", True) for path in configured)]
    return [item for item in roots if library_type in (None, item[1])], []


def _libraries(library_type=None):
    roots, warnings = _library_roots("designcenter" if library_type == "designcenter" else None)
    files = {}
    for root, kind, recursive in roots:
        if not root.is_absolute() or not root.is_dir():
            if library_type in (None, kind):
                warnings.append(f"组件库目录不存在或不是绝对路径：{root}")
            continue
        root = root.resolve()
        for path in library_files(root, "*.dwg", recursive):
            relative = path.relative_to(root).as_posix()
            category = path.parent.name
            identity = os.path.normcase(str(path))
            if kind == "components":
                category = category if path.parent != root else "未分类"
                identity = relative
            elif kind == "designcenter":
                category = _DESIGNCENTER_CATEGORIES.get(path.stem, "其他示例")
            files.setdefault(path, LibraryFile(path, kind, category, identity, relative))
    return [file for file in files.values() if library_type in (None, file.kind)], warnings


_BUSY_CODES = (0x80010001, 0x8001010A)


def _db(app, path):
    """打开 DWG 读取块定义。AutoCAD 刚启动或忙于命令时会拒绝入口呼叫，这里退避重试。"""
    for attempt in range(4):
        try:
            source = app.GetInterfaceObject("ObjectDBX.AxDbDocument.25")
            source.Open(str(path))
            return source
        except cad.pywintypes.com_error as error:
            if (error.hresult & 0xffffffff) not in _BUSY_CODES or attempt == 3:
                raise
            time.sleep(0.4)
    raise CadError(f"AutoCAD 持续拒绝读取 {Path(path).name}，请稍后重试。")


def _component_id(identity, name):
    key = f"{identity.casefold()}\n{name.casefold()}"
    return sha256(key.encode("utf-8")).hexdigest()[:24]


def _destination_block_name(component_id):
    """给目标图中的块定义添加组件来源命名空间。"""
    return f"ACM_{component_id}"


def _normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("×", "x")
    value = re.sub(r"毫米|(?<![a-z])mm\b", "mm", value)
    value = value.replace("英寸", "in").replace("°", "度")
    return re.sub(r"[^\w.]", "", value).replace("_", "")


def _spec(name, library):
    dimensions = re.search(r"(\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?)?)\s*(毫米|英寸|英尺|度|°)",
                           name, re.IGNORECASE)
    if not dimensions:
        return None, []
    value, unit = dimensions.groups()
    compact = _normalize(value)
    aliases = [compact]
    if library.path.stem == "Fasteners - Metric" and unit == "毫米":
        aliases.append("M" + compact)
    return f"{value} {unit}", aliases


def _sidecar(path):
    if not path.is_file():
        return {}
    if path.resolve() != path:
        raise ValueError("组件元数据必须是组件目录内的普通文件。")
    data, issues = load_sidecar(path)
    if issues:
        raise ValueError("；".join(f"{issue.path.rsplit('#', 1)[-1]} {issue.message}" for issue in issues[:5]))
    return data


def _unit_name(code):
    return _UNITS.get(int(code), f"code_{int(code)}")


# AutoCAD INSUNITS 对应的米制长度，用于块单位与图档单位之间的换算。
_UNIT_METERS = {1: 0.0254, 2: 0.3048, 3: 1609.344, 4: 0.001, 5: 0.01, 6: 1.0, 7: 1000.0,
                8: 2.54e-8, 9: 2.54e-5, 10: 0.9144, 11: 1e-10, 12: 1e-9, 13: 1e-6,
                14: 0.1, 15: 10.0, 16: 100.0, 17: 1e9}


def _unit_factor(source_code, target_code):
    """把源块单位换算到目标图档单位的倍数；任一侧未定义单位时按 1 处理。"""
    source = _UNIT_METERS.get(int(source_code))
    target = _UNIT_METERS.get(int(target_code))
    if not source or not target:
        return 1.0
    return round(source / target, 10)


def _placed_port(port, position, angle, scale):
    """把块基点局部坐标中的锚点按插入参数换算成世界坐标。"""
    cosine, sine = cos(angle), sin(angle)
    x, y = float(port[0]) * scale, float(port[1]) * scale
    return [round(position[0] + x * cosine - y * sine, 6),
            round(position[1] + x * sine + y * cosine, 6),
            round(float(port[2] if len(port) > 2 else 0) * scale + position[2], 6)]


def _ports(metadata, position, angle, scale):
    return {name: _placed_port(point, position, angle, scale)
            for name, point in (metadata or {}).items()}


@mcp.tool()
def component_validate(library: str | None = None, catalog: bool = False) -> dict:
    """离线检查组件库文件配对、元数据格式和重复块名。

    单位、规格、尺寸和接口坐标是可选资料。缺失时只返回 warnings，不阻止组件插入。
    catalog=true 时检查搜索所用的全部来源，可用 library 按来源筛选。默认可传入单个目录。
    """
    if catalog:
        _validate_page(library, 0, 1)
        roots, warnings = _library_roots("designcenter" if library == "designcenter" else None)
        claimed = set()
        libraries = []
        for path, kind, recursive in roots:
            report = validate_library(path, recursive=recursive, claimed=claimed)
            if library in (None, kind):
                libraries.append({**report, "library": kind})
        errors = [{**issue, "library": report["library"]} for report in libraries for issue in report["errors"]]
        notices = [{**issue, "library": report["library"]} for report in libraries for issue in report["warnings"]]
        notices.extend({"message": message} for message in warnings)
        return {"valid": not errors, "errors": errors, "warnings": notices, "libraries": libraries,
                **{field: sum(report[field] for report in libraries)
                   for field in ("dwg_count", "sidecar_count", "component_count")}}
    root_value = library or os.environ.get("AUTOCAD_MCP_COMPONENTS_DIR", "").strip()
    root = Path(root_value) if root_value else _DEFAULT_ROOT
    return validate_library(root)


def _index(app, library):
    path = library.path
    sidecar = path.with_suffix(".components.json")
    stamp = path.stat()
    revision = f"{stamp.st_mtime_ns}:{stamp.st_size}"
    info = sidecar.stat() if sidecar.is_file() else None
    token = (revision, (info.st_mtime_ns, info.st_size) if info else None, library)
    cached = _cache.get(path)
    if cached is not None and cached[0] == token:
        return cached[1]
    metadata = {name.casefold(): row for name, row in _sidecar(sidecar).items()}
    rows = []
    source = _db(app, path)
    for block in source.Blocks:
        name = str(block.Name)
        if name.startswith("*") or block.IsLayout or block.IsXRef or not block.Count:
            continue
        spec, aliases = _spec(name, library)
        extra = metadata.get(name.casefold(), {})
        try:
            base_point = [round(float(value), 6) for value in block.Origin]
        except Exception:
            base_point = [0.0, 0.0, 0.0]
        rows.append({
            "component_id": _component_id(library.identity, name), "block_name": name,
            "name": extra.get("name", name), "category": extra.get("category", library.category),
            "spec": extra.get("spec", spec), "aliases": aliases + extra.get("aliases", []),
            "description": str(block.Comments or ""), "unit_code": int(block.Units),
            "unit": _unit_name(block.Units), "base_point": base_point,
            "ports": extra.get("ports", {}), "size": extra.get("size"),
            "source": str(path), "source_ref": library.relative_path or path.name,
            "library": library.kind, "_revision": revision,
        })
    _cache[path] = (token, rows)
    return rows


@mcp.tool()
@cad.on_sta(retry_busy=True)
def component_inspect_source(path: str) -> dict:
    """核对待登记 DWG 的可插入块和同名元数据。以只读方式解析源文件。"""
    source = cad.file_path(path, ".dwg", True)
    library = LibraryFile(source, "custom", source.parent.name, os.path.normcase(str(source)))
    try:
        rows = _index(cad.application(), library)
        metadata = _sidecar(source.with_suffix(".components.json"))
    except (ValueError, OSError, cad.pywintypes.com_error) as error:
        return {"valid": False, "error": str(error)}
    if not rows:
        return {"valid": False, "error": "DWG 没有可插入的命名图块。请先在 AutoCAD 将几何定义为块。"}
    block_names = {row["block_name"].casefold() for row in rows}
    missing = [name for name in metadata if name.casefold() not in block_names]
    if missing:
        return {"valid": False, "error": "元数据中以下块名在 DWG 中未找到：" + "、".join(missing[:10])}
    return {"valid": True, "blocks": [{key: row[key] for key in ("name", "block_name", "unit")} for row in rows]}


def _catalog(app, library_type):
    files, warnings = _libraries(library_type)
    for path in list(_cache):
        if not path.is_file():
            del _cache[path]
    rows = []
    pending = files
    errors = []
    # 首次索引可能撞上 AutoCAD 拒绝入口呼叫，失败项再补一轮，避免清单残缺。
    for attempt in range(2):
        errors = []
        for library in pending:
            try:
                rows.extend(_index(app, library))
            except (OSError, ValueError, cad.pywintypes.com_error, AttributeError) as error:
                errors.append((library, error))
        pending = [library for library, _ in errors]
        if not errors:
            break
        time.sleep(0.5)
    for library, error in errors:
        reason = " ".join(str(error).split())[:80]
        warnings.append(f"无法读取图块库 {library.path.name}：{reason or type(error).__name__}")
    return rows, warnings


def _matches(term, candidates):
    if not term:
        return True
    return all(any(_normalize(word) in _normalize(value) for value in candidates)
               for word in term.split() if _normalize(word))


def _spec_matches(term, row):
    if not term.strip():
        return True
    value = _normalize(term)
    return bool(value) and any(
        re.search(r"(?<![\d.])" + re.escape(value) + r"(?![\d.])", _normalize(candidate))
        for candidate in (row["spec"] or "", *row["aliases"])
    )


def _term_score(term, row):
    """单个词对一条组件的相关度。

    分数只反映匹配位置。顺序原则：组件的正式名称永远优先于别名，
    别名只是补充叫法，不能盖过本来就叫这个名的件。
    """
    term = _normalize(term)
    if not term:
        return 0
    names = [_normalize(row["name"]), _normalize(row["block_name"])]
    if any(value == term for value in names):
        return 100
    if any(value.startswith(term) for value in names):
        return 90
    if any(term in value for value in names):
        return 80
    spec = _normalize(row["spec"] or "")
    if spec == term:
        return 76
    if spec and re.search(r"(?<![\d.])" + re.escape(term) + r"(?![\d.])", spec):
        return 72
    aliases = [_normalize(value) for value in row["aliases"]]
    if any(value == term for value in aliases):
        return 60
    if any(term in value for value in aliases):
        return 52
    if term in _normalize(row["category"]):
        return 40
    if term in _normalize(row["description"]):
        return 20
    return 0


def _relevance(row, query):
    """多词查询逐词打分，任一词完全没命中就判为不匹配。"""
    terms = [word for word in query.split() if _normalize(word)]
    if not terms:
        return 0
    if len(terms) == 1 and _normalize(terms[0]) == row.get("component_id"):
        return 100
    total = 0
    for term in terms:
        score = _term_score(term, row)
        if not score:
            return None
        total += score
    return total


def _validate_page(library, offset, limit):
    if library not in (None, "components", "custom", "designcenter", "project") or offset < 0 or not 1 <= limit <= 100:
        raise CadError("图块库类型无效，或分页范围不正确。可用值为 project、components、custom、designcenter。")


def _page(rows, warnings, offset, limit, preserve=False):
    if not preserve:
        rows.sort(key=lambda row: (row["library"], row["category"], row["name"], row["source"], row["component_id"]))
    def title_key(row):
        return unicodedata.normalize("NFKC", row["name"]).strip().casefold()

    same_names = Counter(map(title_key, rows))
    items = [{**{key: value for key, value in row.items() if key != "_revision"},
              "same_name_count": same_names[title_key(row)]} for row in rows[offset:offset + limit]]
    return {"components": items, "total": len(rows), "warnings": warnings,
            "offset": offset, "page_size": limit,
            "next_offset": offset + limit if offset + limit < len(rows) else None}


@mcp.tool()
@cad.on_sta(retry_busy=True)
def component_list(category: str = "", library: str | None = None,
                   offset: int = 0, limit: int = 25) -> dict:
    """浏览所有可插入组件，无需提前知道名称。按 next_offset 翻页，空值表示结束。

    categories 提供分类和数量，分类名即组件库下的子文件夹名。选择后将组件的 component_id
    交给 component_insert。library 可选 project（当前项目）、components（内置组件库）、custom（外部配置目录）或 designcenter（安装示例）。
    """
    _validate_page(library, offset, limit)
    rows, warnings = _catalog(cad.application(), library)
    counts = Counter(row["category"] for row in rows)
    category = category.strip().casefold()
    matching = [row for row in rows if not category or row["category"].casefold() == category
                or (category == "自定义" and row["library"] == "custom")]
    result = _page(matching, warnings, offset, limit)
    result["categories"] = [{"category": name, "count": count} for name, count in sorted(counts.items())]
    return result


@mcp.tool()
@cad.on_sta(retry_busy=True)
def component_search(query: str = "", spec: str = "", category: str = "",
                     library: str | None = None, offset: int = 0, limit: int = 25,
                     include_previews: bool = False) -> dict:
    """按名称、别名或规格查找组件，结果按相关度排序。不知道名称时，可先调用 component_list 浏览。

    排序只看匹配位置：名称完全一致 > 名称开头 > 名称包含 > 规格 > 别名 > 分类 > 描述。
    组件的正式名称永远优先于别名。score 字段便于核对排序依据。
    """
    _validate_page(library, offset, limit)
    rows, warnings = _catalog(cad.application(), library)
    scored = []
    for row in rows:
        categories = [row["category"], "自定义"] if row["library"] == "custom" else [row["category"]]
        if not _matches(category, categories) or not _spec_matches(spec, row):
            continue
        score = _relevance(row, query)
        if score is None:
            continue
        scored.append((score + (20 if spec.strip() else 0), row))
    scored.sort(key=lambda item: (-item[0], item[1]["library"] != "project", len(item[1]["name"]), item[1]["name"],
                                  item[1]["library"], item[1]["source_ref"], item[1]["component_id"]))
    ordered = [{**row, "score": score} for score, row in scored]
    page = _page(ordered, warnings, offset, limit, preserve=True)
    if include_previews:
        add_previews(cad.application(), page["components"], _db)
    return page


def _provenance(block):
    typed = gencache.EnsureDispatch(block._oleobj_)
    _, values = typed.GetXData(_SOURCE_APP)
    return values[1] if values and len(values) > 1 else None


def _tag(doc, block, origin):
    if not any(str(item.Name).casefold() == _SOURCE_APP.casefold() for item in doc.RegisteredApplications):
        doc.RegisteredApplications.Add(_SOURCE_APP)
    block.SetXData(_array(cad.pythoncom.VT_I2, (1001, 1000)),
                   _array(cad.pythoncom.VT_VARIANT, (_SOURCE_APP, origin)))


def _discard(doc, name):
    """回滚导入的块定义，避免中断后留下无来源标记的同名块阻塞后续插入。"""
    try:
        block = next((item for item in doc.Blocks if str(item.Name).casefold() == name.casefold()), None)
        if block is not None:
            block.Delete()
    except Exception:
        pass


@mcp.tool()
@cad.on_sta
def component_insert(component_id: str, position: Point, drawing: str, scale: float = 1,
                     angle: float = 0, layer: str | None = None) -> dict:
    """用 component_list 或 component_search 返回的 component_id 插入组件。需指定图档和插入点，角度使用弧度。

    scale 是相对真实大小的倍数，默认 1 表示按真实大小插入。块单位与图档单位不一致时，服务按 AutoCAD
    的单位规则自动换算（英寸块插入毫米图会乘 25.4），实际使用值见返回的 scale 与 unit_factor。
    返回的 ports 是换算后的世界坐标，可直接作为下一个组件的插入点。
    """
    _positive(scale)
    if not isfinite(angle):
        raise CadError("旋转角必须为有限数。")
    placement = cad.coordinates(position)
    point = cad.point(position)
    app, doc = cad.ready_document(drawing)
    if cad.retry_busy(lambda: bool(doc.ReadOnly)):
        raise CadError("目标图档以只读方式打开。")
    if layer is not None:
        cad.retry_busy(lambda: doc.Layers.Item(layer))
    drawing_name, drawing_unit_code = cad.retry_busy(lambda: (str(doc.Name), int(doc.GetVariable("INSUNITS"))))
    rows, _ = _catalog(app, None)
    row = next((item for item in rows if item["component_id"] == component_id), None)
    if row is None and os.environ.get("AUTOCAD_MCP_WORKBENCH_ONLY") != "1":
        legacy_rows, _ = _catalog(app, "designcenter")
        row = next((item for item in legacy_rows if item["component_id"] == component_id), None)
    if row is None:
        raise CadError("组件不存在或源文件已移走，请重新搜索。")
    source_name = row["block_name"]
    destination_name = _destination_block_name(component_id)
    provenance = f"{component_id}:{row['_revision']}"
    existing = cad.retry_busy(lambda: next((block for block in doc.Blocks
                                            if str(block.Name).casefold() == destination_name.casefold()), None))
    imported = existing is None
    if imported:
        try:
            source = _db(app, Path(row["source"]))
            block = cad.retry_busy(lambda: source.Blocks.Item(source_name))
            # 修改仅作用于 ObjectDBX 内存副本，不会写回组件库的源 DWG。
            cad.retry_busy(cad.set_property, block, "Name", destination_name)
            source.CopyObjects(_array(cad.pythoncom.VT_DISPATCH, (block._oleobj_,)), doc.Blocks._oleobj_)
            existing = cad.retry_busy(lambda: doc.Blocks.Item(destination_name))
            cad.retry_busy(_tag, doc, existing, provenance)
        except Exception:
            _discard(doc, destination_name)
            raise
    else:
        known = cad.retry_busy(_provenance, existing)
        if known != provenance:
            hint = "该块来自其他文件或旧版本" if known else "该块没有来源标记，可能是上次中断留下的"
            raise CadError(f"目标图档已有组件块“{destination_name}”，{hint}。请先用 block_edit 重命名或删除后重试。")
    drawing_unit = _unit_name(drawing_unit_code) if drawing_unit_code else None
    factor = _unit_factor(row["unit_code"], drawing_unit_code)
    applied = scale * factor
    try:
        result = cad.add_entity(doc, layer, "InsertBlock", point, destination_name,
                                applied, applied, applied, angle)
    except Exception:
        if imported:
            _discard(doc, destination_name)
        raise
    warnings = []
    if not drawing_unit_code or not row["unit_code"]:
        warnings.append("块或图档未定义单位，未做单位换算。")
    return {**result, "component_id": component_id, "block_name": source_name,
            "source_block_name": source_name, "destination_block_name": destination_name,
            "imported": imported,
            "drawing": drawing_name, "source_unit": row["unit"],
            "source_unit_code": row["unit_code"], "drawing_unit": drawing_unit,
            "scale": applied, "unit_factor": factor, "base_point": row["base_point"],
            "ports": _ports(row.get("ports"), placement, angle, applied),
            "warnings": warnings}
