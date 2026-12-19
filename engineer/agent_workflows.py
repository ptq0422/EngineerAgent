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
from xml.etree import ElementTree

from starlette.exceptions import HTTPException

from openjiuwen.core.session import WORKFLOW_EXECUTE_TIMEOUT
from openjiuwen.core.workflow import End, Start, Workflow, WorkflowCard, create_workflow_session
from openjiuwen.core.workflow.components.component import WorkflowComponent
from agent_activity import activity

logger = logging.getLogger(__name__)


class Step(WorkflowComponent):
    def __init__(self, name, action):
        super().__init__()
        self.name = name
        self.action = action
        self.failure = None

    async def invoke(self, inputs, session, context):
        try:
            with activity("step", self.name):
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
        step = Step(name, action)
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
        while offset is not None:
            page = await tool(client, "component_list", offset=offset, limit=100)
            pending.difference_update(row["component_id"] for row in page["components"])
            if not pending:
                return
            offset = page["next_offset"]
        if attempt < 2:
            await asyncio.sleep(1)
    raise HTTPException(422, f"工作台组件库未找到 {len(pending)} 个指定图块。"
                            f"请从组件库重新复制引用后规划。缺失 ID：{'、'.join(sorted(pending)[:5])}")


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
        if resource.get("library") == "designcenter":
            raise HTTPException(409, "旧任务引用了 AutoCAD 安装示例。请从工作台组件库复制引用，重新规划并确认。")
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
        if query.handle or query.handles:
            handles = list(dict.fromkeys([query.handle] if query.handle else query.handles))
            next_offset = None
        else:
            result = await tool(client, "entity_find", drawing=path, layer=query.layer,
                                object_type=query.object_type, offset=query.offset, limit=12)
            handles, next_offset = [row["handle"] for row in result["entities"]], result["next_offset"]
        details = await inspect_edit_entities(client, tool, path, handles)
        return {"entities": details, "next_offset": next_offset, "unit_code": units["value"]}, digest


def saved_dimension_properties(entity_type, native):
    from agent_cad import linear_dimension_location
    fields = ("witnesses", "rotation_angle", "dimension_point", "plane_z")
    if any(field not in native for field in fields):
        return {}
    values = {field: native[field] for field in fields}
    values["dimension_point"] = linear_dimension_location(entity_type, values["witnesses"],
                                                            values["rotation_angle"], values["dimension_point"])
    return values


async def inspect_edit_entities(client, tool, path, handles):
    from cad_coverage import read_saved_geometry
    details = [await tool(client, "entity_inspect", drawing=path, handle=handle) for handle in handles]
    dimensions = {row["handle"] for row in details if row.get("type") in {"AcDbAlignedDimension", "AcDbRotatedDimension"}}
    if dimensions:
        try:
            saved = await read_saved_geometry(path, dimensions)
        except (OSError, RuntimeError, ValueError, TimeoutError):
            logger.warning("Could not read source dimension witnesses", exc_info=True)
            saved = {}
        for row in details:
            if row["handle"] in dimensions:
                row.update(saved_dimension_properties(row["type"], saved.get(row["handle"].upper(), {})))
    return details




def cad_value_matches(actual, expected):
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(cad_value_matches(a, b) for a, b in zip(actual, expected)))
    if isinstance(expected, float):
        return isinstance(actual, (float, int)) and math.isclose(actual, expected, rel_tol=0, abs_tol=1e-7)
    return actual == expected


def validate_docx(path, original_hash, expected_text=()):
    if sha256(path.read_bytes()).digest() == original_hash:
        raise HTTPException(502, "WPS 保存后的文档与原副本相同。")
    try:
        with ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist() or archive.testzip() is not None:
                raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。")
            root = ElementTree.fromstring(archive.read("word/document.xml"))
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            paragraphs = []
            for paragraph in root.iter(ns + "p"):
                paragraphs.append("".join((node.text or "") if node.tag == ns + "t" else " "
                                          for node in paragraph.iter() if node.tag in {ns + "t", ns + "br", ns + "tab", ns + "cr"}))
            text = " ".join(" ".join(paragraphs).split())
            if any(" ".join(value.split()) not in text for value in expected_text if value.strip()):
                raise HTTPException(502, "保存后的文档缺少任务单章节内容。")
    except (BadZipFile, ElementTree.ParseError) as exc:
        raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。") from exc


async def wps_workflow(writer, tool, path, edits, phase=None):
    original_hash = await asyncio.to_thread(lambda: sha256(path.read_bytes()).digest())
    saved = False
    async with writer(read_only=False, discard=lambda: not saved) as (client, document, name):
        async def replace(data):
            count = 0
            for edit in data["edits"]:
                text = edit["new_text"].replace("\n", "\r")
                if not edit["old_text"]:
                    current = await tool(client, "wps_writer_text", params={"operation": "read", "document": name})
                    await tool(client, "wps_writer_text", params={
                        "operation": "insert", "document": name, "position": max(0, current["end"] - 1),
                        "text": ("\r" if current["text"].strip() else "") + text,
                    })
                    count += 1
                    continue
                result = await tool(client, "wps_writer_text", params={
                    "operation": "replace_matches", "document": name, "text": edit["old_text"],
                    "replacement": text, "match_case": True, "replace_all": edit["replace_all"],
                })
                if not result["replaced_count"]:
                    raise HTTPException(422, f"模板中未找到指定文字「{edit['old_text'][:100]}」。")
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
            await asyncio.to_thread(validate_docx, path, original_hash, [edit.new_text for edit in edits])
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
