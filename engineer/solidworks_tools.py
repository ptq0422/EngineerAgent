
"""Discover and execute reviewed SolidWorks MCP tool sequences."""
import asyncio
import json
import re
from pathlib import Path, PureWindowsPath
from time import monotonic
from typing import Any

from jsonschema import validators
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from agent_activity import activity

_catalog = {}
_catalog_at = 0.0
_catalog_lock = asyncio.Lock()
EXPLICIT_DOCUMENT_START = {"open_model", "create_part", "create_assembly", "create_drawing", "activate_document"}
DOCUMENT_SWITCHES = EXPLICIT_DOCUMENT_START | {
    "close_model", "save_file", "execute_macro", "create_technical_drawing",
    "generate_drawing_package",
}


class SolidWorksOperation(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    tool: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,95}$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class SolidWorksSequence(BaseModel):
    output_title: str = Field(min_length=1, max_length=120)
    operations: list[SolidWorksOperation] = Field(min_length=1, max_length=96)
    expected_document: str | None = Field(default=None, max_length=1500)


class SolidWorksToolQuery(BaseModel):
    query: str = Field(default="", max_length=220)
    names: list[str] = Field(default_factory=list, max_length=20)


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
            async with service("solidworks") as client:
                _catalog = await fetch_catalog(client)
                _catalog_at = monotonic()
        return _catalog


def search_catalog(catalog, query, names):
    if names:
        unknown = [name for name in names if name not in catalog]
        return {"tools": [catalog[name] for name in names if name in catalog], "unknown": unknown}
    tokens = re.findall(r"\w+", query.casefold())
    ranked = sorted(catalog.values(), key=lambda row: (
        -sum(8 * (term in row["name"]) + (term in row["description"].casefold()) for term in tokens),
        row["name"],
    ))
    return {"total": len(catalog), "tools": [
        {"name": row["name"], "description": row["description"].split("\n", 1)[0][:260]} for row in ranked[:20]
    ]}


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


def validate_sequence(operations, catalog):
    seen = set()
    outputs = set()
    for operation in operations:
        step, name, args = operation["id"], operation["tool"], operation["arguments"]
        if step in seen or name not in catalog:
            raise HTTPException(422, f"步骤重复或 SolidWorks MCP 未注册工具：{step} / {name}。")
        resolved = convert(args, seen, outputs)
        if '"$result"' not in json.dumps(args, ensure_ascii=False):
            validate_arguments(catalog[name], resolved)
        seen.add(step)
    if len({name.casefold() for name in outputs}) != len(outputs):
        raise HTTPException(422, "输出文件名不能仅大小写不同。")
    return sorted(outputs)


async def active_document(client, tool):
    result = await tool(client, "list_open_documents")
    if not isinstance(result.get("documents"), list):
        raise HTTPException(502, "无法核对 SolidWorks 活动文档。")
    return next((doc.get("path") or doc.get("title") for doc in result["documents"] if doc.get("is_active")), None)


def same_document(actual, expected):
    if actual is None or expected is None:
        return actual == expected
    return (actual if PureWindowsPath(expected).is_absolute() else PureWindowsPath(actual).name).casefold() == expected.casefold()


async def execute_sequence(plan, artifact, service, tool, phase):
    operations = plan["operations"]
    results = {}
    artifact.parent.mkdir(parents=True, exist_ok=True)
    output_root = Path(plan["outputFolder"])
    output_paths = {name: output_root / name for name in plan["outputNames"]}
    async with service("solidworks") as client:
        catalog = await fetch_catalog(client)
        validate_sequence(operations, catalog)
        for path in output_paths.values():
            if path.exists() or path.is_symlink():
                raise HTTPException(409, f"输出已存在：{path.name}。请重新规划文件名。")
        if output_paths:
            output_root.mkdir(parents=True, exist_ok=True)
        expected = plan.get("expectedDocument")
        starts_with_selection = operations[0]["tool"] in EXPLICIT_DOCUMENT_START
        if not starts_with_selection and not plan.get("pinActive") and expected is None:
            expected = await active_document(client, tool)
        for index, operation in enumerate(operations):
            step, name = operation["id"], operation["tool"]
            try:
                if (index or not starts_with_selection) and not same_document(await active_document(client, tool), expected):
                    raise HTTPException(409, "SolidWorks 活动文档已切换。请核对任务目标。")
                arguments = convert(operation["arguments"], set(results), set(), results, output_paths, output_root)
                validate_arguments(catalog[name], arguments)
                with activity("step", step):
                    result = await tool(client, name, wait_seconds=180, **arguments)
                    if (result.get("status") in {"error", "failed"} or result.get("success") is False
                            or result.get("error") or result.get("verdict") in {"fail", "failed"}):
                        raise HTTPException(502, str(result.get("message") or result.get("error") or "工具检查未通过。"))
                results[step] = result
                if name in DOCUMENT_SWITCHES:
                    expected = await active_document(client, tool)
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"步骤 {step}（{name}）失败；已完成 {len(results)} 项，未自动重试。{exc.detail}") from exc
    await phase("verifying")
    files = [str(path) for path in output_paths.values() if path.exists()]
    missing = [name for name, path in output_paths.items() if not path.exists()]
    if missing:
        raise HTTPException(502, "已执行的操作没有生成声明的输出：" + "、".join(missing))
    report = {"workflow": "solidworks_mcp", "steps": [
        {"id": row["id"], "tool": row["tool"], "result": results[row["id"]]} for row in operations
    ], "files": files}
    pending = artifact.with_suffix(".pending")
    pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    pending.replace(artifact)
    return {"workflow": "solidworks_mcp", "stepCount": len(results), "files": files}
