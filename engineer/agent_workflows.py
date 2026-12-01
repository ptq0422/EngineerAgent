"""agent-core workflows for producing and verifying desktop engineering files."""

import asyncio
import logging
import shutil
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from starlette.exceptions import HTTPException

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
        result = await flow.invoke({"data": inputs}, create_workflow_session(session_id=uuid4().hex))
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


async def cad_workflow(service, tool, data_root, calls, unit, unit_code, template):
    drawing_id = uuid4()
    target = data_root / "cad" / f"{drawing_id}.dwg"
    target.parent.mkdir(parents=True, exist_ok=True)
    drawing = None
    async with service("autocad") as client:
        with TemporaryDirectory(prefix="cad-", dir=data_root, ignore_cleanup_errors=True) as folder:
            staging = Path(folder)
            staged_dwg = staging / f"{drawing_id}.dwg"

            async def prepare(data):
                nonlocal drawing
                await tool(client, "acad_start", wait_seconds=100)
                await prepare_components(client, tool, data["calls"])
                if template and template.suffix.lower() == ".dwg":
                    copy = staging / f"base-{drawing_id}.dwg"
                    await asyncio.to_thread(shutil.copyfile, template, copy)
                    opened = await tool(client, "drawing_open", path=str(copy), read_only=False)
                else:
                    opened = await tool(client, "drawing_new", **({"template_path": str(template)} if template else {}))
                drawing = opened["name"]
                layers = await tool(client, "layer_list", drawing=drawing) if template else {"layers": []}
                await tool(client, "system_variable", name="INSUNITS", value=unit_code, drawing=drawing)
                return {**data, "layers": [layer["name"] for layer in layers["layers"]]}

            async def draw(data):
                handles = []
                for name, arguments in data["calls"]:
                    entity = await tool(client, name, drawing=drawing, **arguments)
                    handles.append(entity["handle"])
                return {"handles": handles, "layers": data["layers"]}

            async def save(data):
                nonlocal drawing
                saved = await tool(client, "drawing_save", drawing=drawing, new_path=str(staged_dwg))
                drawing = saved["name"]
                return data

            async def validate(data):
                nonlocal drawing
                unit_result = await tool(client, "system_variable", name="INSUNITS", drawing=drawing)
                if unit_result["value"] != unit_code:
                    raise HTTPException(502, "保存后的 CAD 图纸单位校验失败。")
                for handle in data["handles"]:
                    await tool(client, "entity_inspect", drawing=drawing, handle=handle)
                if data["layers"]:
                    layers = await tool(client, "layer_list", drawing=drawing)
                    if not set(data["layers"]).issubset(layer["name"] for layer in layers["layers"]):
                        raise HTTPException(502, "保存后的 CAD 图纸缺少模板图层。")
                await tool(client, "drawing_close", drawing=drawing)
                drawing = None
                if not staged_dwg.is_file() or staged_dwg.stat().st_size < 6:
                    raise HTTPException(502, "AutoCAD 未写出有效的 DWG。")
                with staged_dwg.open("rb") as stream:
                    if not stream.read(6).startswith(b"AC10"):
                        raise HTTPException(502, "AutoCAD 输出未通过 DWG 文件校验。")
                return {"cadId": str(drawing_id), "entities": len(data["handles"]), "unit": unit,
                        "verified": True, "template": template.name if template else None}

            try:
                artifact = await execute("engineering_cad", {"calls": calls},
                                         ("prepare", prepare), ("draw", draw), ("save", save), ("validate", validate))
                staged_dwg.replace(target)
                return artifact
            finally:
                if drawing is not None:
                    try:
                        await tool(client, "drawing_close", drawing=drawing, discard_changes=True)
                    except HTTPException:
                        logger.warning("Could not close the CAD workflow staging drawing")


def validate_docx(path, original_hash):
    if sha256(path.read_bytes()).digest() == original_hash:
        raise HTTPException(502, "WPS 保存后的文档与原副本相同。")
    try:
        with ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist() or archive.testzip() is not None:
                raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。")
    except BadZipFile as exc:
        raise HTTPException(502, "保存后的 WPS 文档未通过 DOCX 校验。") from exc


async def wps_workflow(writer, tool, path, edits):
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
            await asyncio.to_thread(validate_docx, path, original_hash)
            preview_path = path.with_name("preview.pdf")
            try:
                await document("export_pdf", document=name, file_path=str(preview_path), overwrite=True)
            except HTTPException:
                logger.warning("Could not render the WPS preview")
            return {**data, "verified": True, "preview": preview_path.is_file()}

        return await execute("engineering_wps", {"edits": [entry.model_dump() for entry in edits]},
                             ("replace", replace), ("save", save), ("validate", validate))
