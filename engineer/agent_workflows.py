"""agent-core workflows for producing and verifying desktop engineering files."""

import asyncio
import logging
import math
import shutil
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from starlette.exceptions import HTTPException

from openjiuwen.core.session import WORKFLOW_EXECUTE_TIMEOUT
from openjiuwen.core.workflow import End, Start, Workflow, WorkflowCard, create_workflow_session
from openjiuwen.core.workflow.components.component import WorkflowComponent

logger = logging.getLogger(__name__)


class Step(WorkflowComponent):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.failure = None

    async def invoke(self, inputs, session, context):
        try:
            return {"data": await self.action(inputs["data"])}
        except HTTPException as exc:
            self.failure = exc
            raise


async def execute(workflow_id, inputs, *actions):
    flow = Workflow(card=WorkflowCard(id=workflow_id, name=workflow_id, version="1.0.0"))
    flow.set_start_comp("start", Start(), inputs_schema={"data": "${data}"})
    previous = "start"
    steps = []
    for name, action in actions:
        step = Step(action)
        steps.append(step)
        flow.add_workflow_comp(name, step, inputs_schema={"data": f"${{{previous}.data}}"})
        flow.add_connection(previous, name)
        previous = name
    flow.set_end_comp("end", End(), inputs_schema={"data": f"${{{previous}.data}}"})
    flow.add_connection(previous, "end")
    try:
        result = await flow.invoke({"data": inputs}, create_workflow_session(session_id=uuid4().hex, envs={WORKFLOW_EXECUTE_TIMEOUT: 180}))
    except Exception as exc:
        for step in steps:
            if step.failure is not None:
                raise step.failure from None
        logger.exception("Workflow failed: %s", workflow_id)
        raise HTTPException(502, "工程工作流未完成，请检查桌面程序和服务日志。") from exc
    if result.state.value.lower() != "completed":
        raise HTTPException(502, "工程工作流未完成。")
    return result.result["output"]["data"]


async def prepare_components(client, tool, calls):
    pending = {arguments["component_id"] for name, arguments in calls if name == "component_insert"}
    if not pending:
        return
    for attempt in range(3):
        offset = 0
        while offset is not None and pending:
            page = await tool(client, "component_list", offset=offset, limit=100)
            pending.difference_update(row["component_id"] for row in page["components"])
            offset = page["next_offset"]
        if not pending:
            return
        if attempt < 2:
            await asyncio.sleep(1)
    raise HTTPException(422, "所选组件当前无法读取，请在组件库重新查找。")


async def prepare_call_layers(client, tool, drawing, calls):
    requested = {arguments["layer"] for _, arguments in calls
                 if isinstance(arguments.get("layer"), str) and arguments["layer"].strip()}
    if not requested:
        return []
    existing = await tool(client, "layer_list", drawing=drawing)
    names = {str(layer["name"]).casefold() for layer in existing.get("layers", [])}
    created = []
    for name in sorted(requested):
        if name.casefold() not in names:
            await tool(client, "layer_create", name=name, drawing=drawing)
            created.append(name)
    return created


async def prepare_text_style(client, tool, drawing, calls):
    if not any(name == "text_create" and str(arguments.get("style") or "").casefold() == "engineer_cn"
               for name, arguments in calls):
        return
    await tool(client, "text_style_create", name="ENGINEER_CN", font_file=r"C:\Windows\Fonts\simhei.ttf",
               drawing=drawing, reuse_existing=True)


def component_resource_digest(source):
    """Digest the DWG together with its optional sidecar metadata."""
    source = Path(source)
    digest = sha256()
    for path in (source, source.with_suffix(".components.json")):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"\xff")
        digest.update(b"\0")
    return digest.hexdigest()


def verify_component_resources(resources):
    for resource in resources or []:
        source = Path(resource["source"])
        if not source.is_file() or component_resource_digest(source) != resource["sha256"]:
            raise HTTPException(409, f"组件“{resource['name']}”在任务确认后发生变化，请重新搜索并规划。")





def copy_cad_source(source, destination):
    try:
        shutil.copyfile(source, destination)
        with destination.open("rb") as stream:
            header = stream.read(6)
            if len(header) != 6 or not header.startswith(b"AC10") or not header[4:].isdigit():
                raise HTTPException(422, "来源文件缺少有效的 DWG 文件标记。")
            stream.seek(0)
            return sha256_file(stream)
    except OSError as exc:
        raise HTTPException(422, "无法读取来源 DWG，请检查文件是否已移动。") from exc


def sha256_file(stream):
    digest = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


@asynccontextmanager
async def cad_source_copy(service, tool, data_root, source, read_only, expected_digest=None):
    data_root.mkdir(parents=True, exist_ok=True)
    async with service("autocad") as client:
        with TemporaryDirectory(prefix="cad-edit-", dir=data_root, ignore_cleanup_errors=True) as folder:
            staging = Path(folder)
            copy = staging / f"source-{uuid4()}.dwg"
            digest = await asyncio.to_thread(copy_cad_source, source, copy)
            if expected_digest is not None and digest != expected_digest:
                raise HTTPException(409, "来源 DWG 已更新，请重新核对图纸与修改目标。")
            await tool(client, "acad_start", wait_seconds=100)
            opened = await tool(client, "drawing_open", path=str(copy), read_only=read_only)
            drawing = {"path": opened["path"]}
            try:
                yield client, drawing, staging, digest
            finally:
                if drawing["path"]:
                    try:
                        await tool(client, "drawing_close", drawing=drawing["path"], discard_changes=True)
                    except HTTPException:
                        logger.warning("Could not close the CAD source copy")


async def inspect_cad(service, tool, data_root, source, query):
    async with cad_source_copy(service, tool, data_root, source, True) as (client, drawing, _, digest):
        path = drawing["path"]
        units = await tool(client, "system_variable", drawing=path, name="INSUNITS")
        if query.handle:
            entities = [{"handle": query.handle}]
            next_offset = None
        else:
            result = await tool(client, "entity_find", drawing=path, layer=query.layer,
                                object_type=query.object_type, offset=query.offset, limit=12)
            entities, next_offset = result["entities"], result["next_offset"]
        details = [await tool(client, "entity_inspect", drawing=path, handle=row["handle"]) for row in entities]
        return {"entities": details, "next_offset": next_offset, "unit_code": units["value"]}, digest





def cad_value_matches(actual, expected):
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(cad_value_matches(a, b) for a, b in zip(actual, expected)))
    if isinstance(expected, float):
        return isinstance(actual, (float, int)) and math.isclose(actual, expected, rel_tol=0, abs_tol=1e-7)
    return actual == expected


def validate_docx(path, original_hash):
    if sha256(path.read_bytes()).digest() == original_hash:
        raise HTTPException(502, "WPS 保存后的文档与原副本相同。")
    try:
        with ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist() or archive.testzip() is not None:
                raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。")
    except BadZipFile as exc:
        raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。") from exc


async def wps_workflow(writer, tool, path, edits, phase=None):
    original_hash = await asyncio.to_thread(lambda: sha256(path.read_bytes()).digest())
    saved = False
    async with writer(read_only=False, discard=lambda: not saved) as (client, document, name):
        async def replace(data):
            count = 0
            for edit in data["edits"]:
                result = await tool(client, "wps_writer_text", params={
                    "operation": "replace_matches", "document": name, "text": edit["old_text"],
                    "replacement": edit["new_text"], "match_case": True, "replace_all": edit["replace_all"],
                })
                if not result["replaced_count"]:
                    raise HTTPException(422, f"模板中未找到指定文字「{edit['old_text'][:100]}」。")
                if edit["new_text"]:
                    found = await tool(client, "wps_writer_text", params={
                        "operation": "find", "document": name, "text": edit["new_text"], "match_case": True, "max_results": 1,
                    })
                    if not found["matches"]:
                        raise HTTPException(502, "WPS 替换后的文本校验失败。")
                count += result["replaced_count"]
            return {"replacedCount": count}

        async def save(data):
            nonlocal saved
            await document("save", document=name)
            saved = True
            return data

        async def validate(data):
            if phase:
                await phase("verifying")
            await asyncio.to_thread(validate_docx, path, original_hash)
            preview_path = path.with_name("preview.pdf")
            try:
                await document("export_pdf", document=name, file_path=str(preview_path), overwrite=True)
            except HTTPException:
                logger.warning("Could not render the WPS preview")
            return {**data, "verified": True, "preview": preview_path.is_file()}

        return await execute("engineering_wps", {"edits": [entry.model_dump() for entry in edits]},
                             ("replace", replace), ("save", save), ("validate", validate))


# Public entry points retained for backend callers.
from cad_create_workflow import cad_workflow
from cad_modify_workflow import modify_cad_workflow
from cad_inspect_workflow import inspect_cad_workflow
