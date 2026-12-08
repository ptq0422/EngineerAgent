
"""Discover and execute reviewed SolidWorks MCP tool sequences."""
import asyncio
import json
import re
import shutil
from contextlib import AsyncExitStack
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from jsonschema import validators
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from agent_activity import activity
from engineering_tasks import digest

_catalog = {}
_catalog_at = 0.0
_catalog_lock = asyncio.Lock()
# These are routing hints. Schemas and availability always come from the installed MCP.
PLANNING_GROUPS = (
    (r"矩形|长方形|方板|安装板|rectangle|mounting plate", ("create_part", "create_sketch", "add_rectangle",
        "exit_sketch", "create_extrusion", "save_part", "save_file")),
    (r"草图|拉伸|挤出|sketch|extrud", ("create_part", "create_sketch", "add_line", "exit_sketch", "create_extrusion", "save_part")),
    (r"通孔|盲孔|钻孔|切除|hole|cut.extrud", ("add_circles", "add_circle", "create_cut_extrude", "create_hole")),
    (r"装配|配合|sldasm|assembly|mate", ("create_assembly", "insert_component", "add_mate", "save_assembly", "list_components")),
    (r"工程图|剖视|详图|slddrw|drawing", ("create_drawing", "add_drawing_view", "create_section_view", "create_detail_view", "save_as")),
    (r"钣金|折弯|展开|sheet.metal|(?:base|edge) flange", ("create_part", "create_sketch", "add_rectangle", "exit_sketch",
        "create_base_flange", "add_edge_flange", "export_flat_pattern", "save_part")),
    (r"偏移面|基准面|reference plane|offset plane", ("create_reference_plane", "create_sketch", "list_features")),
    (r"圆角|fillet", ("add_fillet", "select_face_edges")),
    (r"倒角|chamfer", ("add_chamfer", "select_face_edges")),
    (r"旋转体|旋转凸台|revolve", ("create_part", "create_sketch", "add_line", "exit_sketch", "create_revolve", "save_part")),
    (r"阵列|pattern", ("pattern_circular", "pattern_linear", "select_feature")),
    (r"\b(?:STEP|STP)\b", ("export_step",)),
    (r"\bSTL\b", ("export_stl",)),
    (r"\bIGES\b", ("export_iges",)),
    (r"\bPDF\b", ("export_pdf",)),
)
SOLIDWORKS_REQUEST = re.compile(r"Solid\s*Works|\bSLD(?:PRT|ASM|DRW)\b|(?:三维|3\s*D)\s*(?:零件|模型|建模)", re.I)
RADIAL_REQUEST = re.compile(r"轮毂|法兰|圆盘|圆环|\b(?:hub|flange|disk|disc|ring)\b", re.I)

EXPLICIT_DOCUMENT_START = {"open_model", "create_part", "create_assembly", "create_drawing", "activate_document"}
PLANE_ARGUMENTS = {"create_sketch": "plane", "create_reference_plane": "reference", "mirror_feature": "mirror_plane"}
NUMBERED_PLANE = re.compile(r"(?:Plane|基准面|參考基準面|参考基准面)\s*\d+", re.IGNORECASE)
SAVE_TOOLS = {"save_file", "save_part", "save_as", "save_assembly"}
DOCUMENT_SWITCHES = EXPLICIT_DOCUMENT_START | {
    "close_model", "execute_macro", "create_technical_drawing",
    "generate_drawing_package",
} | SAVE_TOOLS
READ_ONLY = {"list_open_documents", "list_features", "get_model_info", "get_mass_properties",
             "list_faces", "list_edges", "list_components", "verify_model", "check_interference"}
TRANSPORT_ERROR = re.compile(
    r"stdio 连接失败|connection (?:closed|reset|refused|lost)|broken pipe|closedresourceerror|"
    r"endofstream|not connected|transport closed|server disconnected|rpc server is unavailable|"
    r"connection error|eai_again|econnreset|econnrefused|etimedout|"
    r"0x800706ba|0x80010108|远程过程调用失败|rpc 服务器不可用", re.I,
)


class SolidWorksOperation(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    tool: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,95}$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class SolidWorksSequence(BaseModel):
    output_title: str = Field(min_length=1, max_length=120)
    operations: list[SolidWorksOperation] = Field(min_length=1, max_length=96)
    expected_document: str | None = Field(default=None, max_length=1500)
    milestones: list[str] = Field(default_factory=list, max_length=12)
    previous_task_id: str | None = Field(default=None, max_length=36)
    checkpoint_file: str | None = Field(default=None, max_length=220)
    next_questions: list[str] = Field(default_factory=list, max_length=5)


class SolidWorksToolQuery(BaseModel):
    query: str = Field(default="", max_length=220)
    names: list[str] = Field(default_factory=list, max_length=20)
    queries: list[str] = Field(default_factory=list, max_length=6)


async def fetch_catalog(client):
    try:
        cards = await client.list_tools(timeout=30)
    except TimeoutError as exc:
        raise HTTPException(504, "读取 SolidWorks MCP 工具目录超时。") from exc
    catalog = {
        card.name: {"name": card.name, "description": card.description or "", "schema": card.input_params}
        for card in cards
    }
    if not catalog or {"search_tools", "call_tool"} <= catalog.keys():
        raise HTTPException(503, "SolidWorks MCP 未返回完整 tools/list 目录。")
    return catalog


async def catalog_for(service):
    global _catalog, _catalog_at
    async with _catalog_lock:
        if not _catalog or monotonic() - _catalog_at >= 300:
            for delay in (0, 1, 3):
                try:
                    if delay:
                        with activity("step", "reconnect"):
                            await asyncio.sleep(delay)
                    async with service("solidworks") as client:
                        _catalog = await fetch_catalog(client)
                    break
                except Exception as exc:
                    if not is_transport_error(exc) or delay == 3:
                        raise
                _catalog_at = monotonic()
        return _catalog


def planning_tool_names(query):
    if (not SOLIDWORKS_REQUEST.search(query) or re.search(r"怎么|如何|为什么|\b(?:how|why)\b", query, re.I)
            or not re.search(r"创建|设计|生成|建模|拉伸|挤出|出图|导出|修改|制作|画|保存|建一|做一|"
                             r"\b(?:create|design|build|model|extrude|export|save|modify|generate)\b", query, re.I)):
        return ()
    groups = [names for pattern, names in PLANNING_GROUPS if re.search(pattern, query, re.I)]
    # The verified radial workflow already handles holes without the native catalog.
    radial_groups = {"add_circles", "create_extrusion"}
    if not groups:
        return ()
    if RADIAL_REQUEST.search(query):
        if all(radial_groups.intersection(names) for names in groups):
            return ()
        groups.insert(0, ("create_part", "create_sketch", "add_circle", "exit_sketch", "create_extrusion",
                          "add_circles", "create_cut_extrude", "save_part", "save_file"))
    if re.search(r"已有|现有|打开|修改|\b(?:existing|open|modify)\b", query, re.I):
        groups.insert(0, ("open_model", "get_model_info", "save_as"))
    return tuple(dict.fromkeys(name for group in groups for name in group))


def tool_definition(row):
    return {
        "name": row["name"],
        "description": row["description"].split("\n", 1)[0][:320],
        "schema": row["schema"],
    }


def search_catalog(catalog, query="", names=None, queries=None, *, delivered=None):
    """Return usable schemas in one call, interleaving results across search terms."""
    delivered = delivered if delivered is not None else set()
    known = {name.casefold(): name for name in catalog}
    requested = [*dict.fromkeys(name.strip() for name in names or [] if name.strip())]
    exact = [known[name.casefold()] for name in requested if name.casefold() in known]
    unknown = [name for name in requested if name.casefold() not in known]
    terms = dict.fromkeys(term.strip().casefold() for term in (query, *(queries or ())) if term.strip())
    rankings = []
    for term in terms:
        tokens = set(re.findall(r"[^\W_]+", term))
        aliases = {name for pattern, group in PLANNING_GROUPS if re.search(pattern, term, re.I) for name in group}
        matches = []
        for name, row in catalog.items():
            parts = set(name.casefold().split("_"))
            description = set(re.findall(r"[^\W_]+", row["description"].casefold()))
            score = (100 * (name.casefold() == term) + 12 * len(tokens & parts)
                     + 2 * len(tokens & description) + 16 * (name in aliases))
            if score:
                matches.append((-score, name))
        rankings.append([name for _, name in sorted(matches)[:4]])
    candidates = dict.fromkeys([*exact, *(name for depth in range(4) for ranking in rankings for name in ranking[depth:depth + 1])])
    fresh = [name for name in candidates if name not in delivered][:max(12, len(exact))]
    delivered.update(fresh)
    return {
        "tools": [tool_definition(catalog[name]) for name in fresh],
        "unknown": unknown,
        "already_provided": [name for name in candidates if name not in fresh and name in delivered],
        "next_step": "使用本轮已提供的 schema 提交 plan_solidworks_operations；只补查仍缺少的工具。"
                     if candidates else "未匹配工具。请一次给出所缺的操作关键词或明确工具名。",
    }


class SolidWorksPlanError(HTTPException):
    def __init__(self, step, tool_name, detail):
        super().__init__(422, f"步骤 {step}（{tool_name}）：{detail}")
        self.tool_name = tool_name


def validate_arguments(tool, arguments):
    schema = tool["schema"]
    errors = validators.validator_for(schema)(schema).iter_errors(arguments)
    if error := next(errors, None):
        field = "/".join(str(part) for part in error.absolute_path)
        raise HTTPException(422, f"{tool['name']} {field}：{error.message[:600]}")


def output_name(value):
    if (not isinstance(value, str) or not value or len(value) > 220 or value.endswith((".", " "))
            or value.startswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
            or PureWindowsPath(value).is_reserved()):
        raise HTTPException(422, "$output 必须是有效且不含路径的文件名。")
    return value


def convert(value, known, outputs, results=None, output_paths=None, workspace=None):
    if isinstance(value, list):
        return [convert(item, known, outputs, results, output_paths, workspace) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"$output"}:
        name = output_name(value["$output"])
        outputs.add(name)
        if output_paths is not None:
            return str(output_paths[name])
        return name
    if set(value) == {"$workspace"}:
        relative = value["$workspace"]
        if not isinstance(relative, str) or PureWindowsPath(relative).drive:
            raise HTTPException(422, "$workspace 必须是工作区内的相对路径。")
        components = relative.replace("\\\\", "/").split("/")
        if not all(components) or ".." in components:
            raise HTTPException(422, "$workspace 不能引用工作区以外的路径。")
        if workspace is None:
            return relative
        root = workspace.resolve()
        source = root.joinpath(*components).resolve()
        if source == root or not source.is_relative_to(root) or not source.exists():
            raise HTTPException(404, f"工作区来源不存在：{relative}。")
        return str(source)
    if set(value) == {"$result"}:
        spec = value["$result"]
        step, separator, pointer = spec.partition("#") if isinstance(spec, str) else ("", "", "")
        if step not in known or not separator or (pointer and not pointer.startswith("/")):
            raise HTTPException(422, "$result 使用此前步骤 ID 和 JSON Pointer，例如 step#/model/path。")
        if results is None:
            return None
        item = results[step]
        try:
            for component in pointer.split("/")[1:]:
                key = component.replace("~1", "/").replace("~0", "~")
                item = item[int(key)] if isinstance(item, list) and key.isdecimal() else item[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise HTTPException(422, f"无法定位前序结果 {spec}。") from exc
        return item
    return {key: convert(item, known, outputs, results, output_paths, workspace) for key, item in value.items()}


def validate_plane_reference(name, arguments, created_planes):
    field = PLANE_ARGUMENTS.get(name)
    if not field:
        return
    inputs = arguments.get("input_data", arguments)
    plane = inputs.get(field) if isinstance(inputs, dict) else None
    if isinstance(plane, str) and created_planes and NUMBERED_PLANE.fullmatch(plane.strip()):
        example = created_planes[-1] + "#/plane/name"
        raise HTTPException(422, f"{field} 引用了可能随语言或特征顺序变化的名称「{plane}」。"
                            f"请改用对应基准面创建步骤的返回值，例如 {{\"$result\":\"{example}\"}}。")
    if isinstance(plane, dict):
        spec = plane.get("$result")
        if isinstance(spec, str):
            step, _, pointer = spec.partition("#")
            if step in created_planes and pointer != "/plane/name":
                raise HTTPException(422, f"{field} 引用 {step} 的基准面名称时，请使用 {step}#/plane/name。")


def validate_sequence(operations, catalog, *, allow_legacy_planes=False):
    seen = set()
    created_planes = []
    outputs = set()
    for operation in operations:
        step, name, args = operation["id"], operation["tool"], operation["arguments"]
        if step in seen or name not in catalog:
            raise SolidWorksPlanError(step, name, "步骤 ID 重复或安装的 SolidWorks MCP 未注册该工具。")
        try:
            validate_plane_reference(name, args, [] if allow_legacy_planes else created_planes)
            resolved = convert(args, seen, outputs)
            if '"$result"' not in json.dumps(args, ensure_ascii=False):
                validate_arguments(catalog[name], resolved)
        except HTTPException as exc:
            raise SolidWorksPlanError(step, name, exc.detail) from exc
        if name == "create_reference_plane":
            created_planes.append(step)
        elif name in EXPLICIT_DOCUMENT_START or name in {"close_model", "execute_macro"}:
            created_planes.clear()
        seen.add(step)
    if len({name.casefold() for name in outputs}) != len(outputs):
        raise HTTPException(422, "输出文件名不能仅大小写不同。")
    return sorted(outputs)


async def active_document(client, tool):
    result = await tool(client, "list_open_documents")
    if not isinstance(result.get("documents"), list):
        raise HTTPException(502, "无法核对 SolidWorks 活动文档。")
    return next((doc.get("path") or doc.get("title") for doc in result["documents"] if doc.get("is_active")), None)


def is_transport_error(exc):
    detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
    return (isinstance(exc, (TimeoutError, ConnectionError, EOFError))
            or isinstance(exc, HTTPException) and exc.status_code == 504
            or type(exc).__name__ in {"ClosedResourceError", "EndOfStream", "BrokenResourceError"}
            or bool(TRANSPORT_ERROR.search(str(detail))))


def check_result(result):
    if (result.get("status") in {"error", "failed"} or result.get("success") is False
            or result.get("error") or result.get("verdict") in {"fail", "failed"}):
        raise HTTPException(502, str(result.get("message") or result.get("error") or "工具检查未通过。"))
    return result


def sketch_plane_repair(step, arguments, error, features, created_planes):
    inputs = arguments.get("input_data", arguments)
    plane = inputs.get("plane")
    if (not isinstance(plane, str) or inputs.get("face_point") is not None
            or not re.search(r"Failed to select plane:.*not found in the document", str(error), re.I)):
        return None
    available = {row["name"] for row in features if isinstance(row, dict) and isinstance(row.get("name"), str)
                 and str(row.get("type")).casefold() in {"refplane", "plane", "reference plane"}
                 and not row.get("suppressed") and not row.get("component")}
    target = plane.strip().casefold()
    matches = {name for name in available if name.strip().casefold() == target}
    if not matches and NUMBERED_PLANE.fullmatch(plane.strip()):
        # A previous step may describe the same part of the model, e.g. left_wheel_plane.
        def stem(value):
            return re.sub(r"[-_](?:reference[-_])?(?:plane|sketch|profile)(?:[-_]?\d+)?$", "", value.casefold())
        def tokens(value):
            return set(re.split(r"[-_]", value.casefold())) - {"reference", "plane", "sketch", "profile"}
        key = stem(step)
        related = {name for source, name in created_planes.items() if name in available
                   and (tokens(source) == tokens(step) or stem(source) == key
                        or key.startswith(stem(source) + "_") or key.startswith(stem(source) + "-"))}
        number = re.search(r"\d+$", target).group()
        localized = {name for name in available if NUMBERED_PLANE.fullmatch(name.strip())
                     and re.search(r"\d+$", name.strip()).group() == number}
        matches = related or localized
    if len(matches) != 1 or plane in matches:
        return None
    replacement = {**inputs, "plane": next(iter(matches))}
    return {**arguments, "input_data": replacement} if "input_data" in arguments else replacement


def same_document(actual, expected):
    if actual is None or expected is None:
        return actual == expected
    return (actual if PureWindowsPath(expected).is_absolute() else PureWindowsPath(actual).name).casefold() == expected.casefold()


async def execute_sequence(plan, artifact, service, tool, phase):
    operations = list(plan["operations"])
    results = {}
    repairs = []
    created_planes = {}
    artifact.parent.mkdir(parents=True, exist_ok=True)
    output_root = Path(plan["outputFolder"])
    output_paths = {name: output_root / name for name in plan["outputNames"]}
    async with AsyncExitStack() as scope:
        connection = await scope.enter_async_context(AsyncExitStack())

        async def connect(*, reconnect=False):
            nonlocal client, catalog
            await connection.aclose()
            for delay in ((1, 3, 7) if reconnect else (0, 1, 3)):
                try:
                    if delay:
                        with activity("step", "reconnect"):
                            await asyncio.sleep(delay)
                            client = await connection.enter_async_context(service("solidworks"))
                            catalog = await fetch_catalog(client)
                    else:
                        client = await connection.enter_async_context(service("solidworks"))
                        catalog = await fetch_catalog(client)
                    return
                except Exception as exc:
                    await connection.aclose()
                    if not is_transport_error(exc) or delay == (7 if reconnect else 3):
                        raise

        client = catalog = None
        await connect()
        validate_sequence(operations, catalog, allow_legacy_planes=True)
        previous_copy = None
        if checkpoint := plan.get("inputCheckpoint"):
            source = Path(checkpoint["path"])
            if not source.is_file() or digest(source) != checkpoint["digest"]:
                raise HTTPException(409, "上一阶段模型已变化，请核对成果后重新规划。")
            directory = scope.enter_context(TemporaryDirectory(prefix="solidworks-stage-", dir=artifact.parent,
                                                              ignore_cleanup_errors=True))
            previous_copy = Path(directory) / source.name
            shutil.copyfile(source, previous_copy)
            if digest(previous_copy) != checkpoint["digest"]:
                raise HTTPException(409, "上一阶段模型在复制时发生变化。")
            operations.insert(0, {"id": "_open_checkpoint", "tool": "open_model",
                                  "arguments": {"input_data": {"file_path": str(previous_copy)}}})

            async def close_checkpoint():
                try:
                    if same_document(await active_document(client, tool), str(previous_copy)):
                        await tool(client, "close_model", input_data={"save": False})
                except Exception:
                    pass

            scope.push_async_callback(close_checkpoint)
        for path in output_paths.values():
            if path.exists() or path.is_symlink():
                raise HTTPException(409, f"输出已存在：{path.name}。请重新规划文件名。")
        if output_paths:
            output_root.mkdir(parents=True, exist_ok=True)
        expected = plan.get("expectedDocument")
        starts_with_selection = operations[0]["tool"] in EXPLICIT_DOCUMENT_START

        async def inspect_document():
            try:
                return await active_document(client, tool)
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                await connect(reconnect=True)
                return await active_document(client, tool)

        async def invoke(name, arguments, *, document_expected):
            try:
                return check_result(await tool(client, name, wait_seconds=180, **arguments))
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                try:
                    await connect(reconnect=True)
                except Exception as reconnect_error:
                    if name not in READ_ONLY:
                        raise HTTPException(502, "重连失败，且此次写入结果未确认。请核对当前模型。") from reconnect_error
                    raise
                if name not in READ_ONLY:
                    raise HTTPException(502, "已重连，但此次写入结果未确认。请核对当前模型，再从安全的阶段继续。") from exc
                if not same_document(await active_document(client, tool), document_expected):
                    raise HTTPException(409, "重连后活动文档与任务目标不同。") from exc
                validate_arguments(catalog[name], arguments)
                return check_result(await tool(client, name, wait_seconds=180, **arguments))

        if not starts_with_selection and not plan.get("pinActive") and expected is None:
            expected = await inspect_document()
        for index, operation in enumerate(operations):
            step, name = operation["id"], operation["tool"]
            try:
                if (index or not starts_with_selection) and not same_document(await inspect_document(), expected):
                    raise HTTPException(409, "SolidWorks 活动文档已切换。请核对任务目标。")
                arguments = convert(operation["arguments"], set(results), set(), results, output_paths, output_root)
                validate_arguments(catalog[name], arguments)
                with activity("step", step):
                    try:
                        result = await invoke(name, arguments, document_expected=expected)
                    except HTTPException as exc:
                        if (name != "create_sketch" or not re.search(
                                r"Failed to select plane:.*not found in the document", str(exc.detail), re.I)):
                            raise
                        with activity("step", "repair_plane"):
                            if not same_document(await inspect_document(), expected):
                                raise HTTPException(409, "活动文档已切换，无法修复基准面。") from exc
                            features = await invoke("list_features", {"input_data": {"max_assembly_depth": 0}},
                                                    document_expected=expected)
                            updated = sketch_plane_repair(step, arguments, exc.detail,
                                                          features.get("features") or [], created_planes)
                            if updated is None:
                                raise HTTPException(422, f"{exc.detail} 已核对特征树，无法唯一确定目标基准面。") from exc
                            if not same_document(await inspect_document(), expected):
                                raise HTTPException(409, "重试前活动文档已切换。") from exc
                            validate_arguments(catalog[name], updated)
                            result = await invoke(name, updated, document_expected=expected)
                            repairs.append({"step": step, "reason": str(exc.detail),
                                            "plane": updated.get("input_data", updated)["plane"]})
                if name == "create_reference_plane":
                    plane = result.get("plane")
                    if not isinstance(plane, dict) or not isinstance(plane.get("name"), str) or not plane["name"].strip():
                        raise HTTPException(502, "SolidWorks 没有返回基准面名称，后续步骤无法安全引用。")
                    created_planes[step] = plane["name"]
                results[step] = result
                if name in DOCUMENT_SWITCHES:
                    expected = await inspect_document()
                    if step == "_open_checkpoint" and not same_document(expected, str(previous_copy)):
                        raise HTTPException(409, "SolidWorks 未打开上一阶段的工作副本。")
                    if name not in SAVE_TOOLS:
                        created_planes.clear()
            except Exception as exc:
                status = exc.status_code if isinstance(exc, HTTPException) else 502
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                raise HTTPException(status, f"步骤 {step}（{name}）失败，已完成 {len(results)} 项。{detail}") from exc
    await phase("verifying")
    files = [str(path) for path in output_paths.values() if path.exists()]
    missing = [name for name, path in output_paths.items() if not path.exists()]
    if missing:
        raise HTTPException(502, "已执行的操作没有生成声明的输出：" + "、".join(missing))
    checkpoint = None
    if name := plan.get("checkpointFile"):
        path = output_paths[name]
        if not path.is_file() or not path.stat().st_size:
            raise HTTPException(502, "阶段模型为空或无法读取。")
        checkpoint = {"path": str(path), "digest": digest(path)}
    report = {"workflow": "solidworks_mcp", "steps": [
        {"id": row["id"], "tool": row["tool"], "result": results[row["id"]]} for row in operations
    ], "files": files, "repairs": repairs}
    pending = artifact.with_suffix(".pending")
    pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    pending.replace(artifact)
    return {"workflow": "solidworks_mcp", "stepCount": len(results), "files": files,
            "repairs": repairs, **({"checkpoint": checkpoint} if checkpoint else {})}
