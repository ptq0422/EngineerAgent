"""Confirmed plans execute without a second model interpretation."""
import asyncio
import json
import logging
import os
from contextlib import contextmanager
from uuid import UUID, uuid4
from typing import Annotated
from pathlib import Path

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse

from engineering_tasks import TaskStore, digest
from agent_outputs import artifact_filename, drawing_title_for_delivery
from agent_activity import activity, capture
from wps_document_workflow import execute_new_document, execute_source_report, execute_template_document
from deepseek_search import reference_decided
from solidworks_workflow import RadialPart, build_radial_part
from solidworks_tools import execute_sequence
from cad_request_evidence import assess_request
from cad_resources import verify_resources
from cad_plan_revision import verify_revision_base
from cad_wps_report import verify_report_source
from project_components import create_project_components, library_for

logger = logging.getLogger(__name__)

ROOT = Path(os.environ.get('ENGINEER_TASK_ROOT') or Path(__file__).resolve().parent / '.data' / 'engineering').resolve()
STORE = TaskStore(ROOT)
JOBS = {}
QUEUES = {name: asyncio.Lock() for name in ('cad', 'wps', 'solidworks')}


def task_artifact(task, data):
    if task['kind'] == 'wps':
        return Path(task['plan']['documentPath'])
    if task['kind'] == 'cad_component':
        return data / 'cad' / (task['id'] + '.components.json')
    if task['kind'] == 'solidworks_mcp':
        return data / 'solidworks' / (task['id'] + '.json')
    if task['kind'] == 'solidworks':
        return data / 'solidworks' / (task['id'] + '.sldprt')
    return data / 'cad' / (task['id'] + '.dwg')


class Parameter(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    value: str = Field(max_length=1000)
    unit: str = Field(default='', max_length=40)
    source: str = Field(default='', max_length=500)


PlotCoordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class TaskRequest(BaseModel):
    plot_focus: tuple[PlotCoordinate, PlotCoordinate] | None = None
    review_attachment: UUID | None = None
    review_page: int = Field(default=1, ge=1, le=4)
    image_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_profile: str | None = Field(default=None, max_length=100)
    preview_page: int | None = Field(default=None, ge=0)
    user_id: str
    thread_id: str = Field(default='initial', min_length=1, max_length=100)
    action: str = 'list'
    task_id: str | None = None
    revision: int = 1
    version: int = 0
    rows: list[Parameter] = Field(default_factory=list, max_length=100)
    scope: str = 'selected'
    handles: list[str] = Field(default_factory=list, max_length=60)


def edit_rows(edits, originals):
    rows = []
    for edit in edits:
        original = originals[edit.handle]
        if original.get("editable_model_space") is False:
            raise HTTPException(422, "当前执行器仅修改模型空间实体或图块参照，不能直接修改共享块定义内部实体。")
        _, _, expected = edit.tool_call(original)
        rows.append({'handle': edit.handle, 'operation': edit.operation, 'before': {key: original.get(key) for key in expected},
                     'after': expected, 'original': original})
    return rows


def spawn(task):
    key = task['id']
    if key not in JOBS or JOBS[key].done():
        JOBS[key] = asyncio.create_task(run(task), name='engineering-' + key)


@contextmanager
def task_activity(task, label):
    run_id = uuid4().hex
    events = []

    def update(status="running"):
        STORE.record_activity(task, run_id, label, status, events)

    with capture(events, update):
        try:
            yield
        except asyncio.CancelledError:
            update("stopped")
            raise
        except Exception:
            update("failed")
            raise
        else:
            status = STORE.get(task['owner'], task['id'])['status']
            update({"failed": "failed", "queued": "failed", "interrupted": "stopped"}.get(status, "done"))


async def run(task):
    labels = {"automatic": "自动重试", "manual": "手动重试"}
    while task['status'] == 'queued':
        with task_activity(task, labels.get(task.get('nextAttempt'), "确认执行")):
            await execute_task(task)
        task = STORE.get(task['owner'], task['id'])


async def execute_task(task):
    import agent_backend as app
    from agent_workflows import (cad_workflow, modify_cad_workflow, verify_component_resources,
                                 prepare_components, wps_workflow)
    category = 'solidworks' if task['kind'] == 'solidworks_mcp' else task['kind'] if task['kind'] in ('wps', 'solidworks') else 'cad'
    async with QUEUES[category]:
        task = STORE.get(task['owner'], task['id'])
        if task['status'] != 'queued':
            return
        plan = task['plan']
        artifact_path = task_artifact(task, app.DATA)
        started = False
        try:
            recovered = STORE.recovered_result(task)
            if recovered:
                STORE.state(task, 'completed', result=recovered, error='已有校验完成的成果，可直接下载。')
                return
            if STORE.parameters(task['owner'], task['thread'])['version'] != task['parameterVersion']:
                raise HTTPException(409, '排队期间工程参数已变化，请重新规划。')
            template = plan.get('template')
            if template and (not Path(template['snapshot']).is_file() or digest(template['snapshot']) != template['digest']):
                raise HTTPException(409, '模板快照内容已变化，任务终止。')
            if category == 'cad':
                verify_component_resources(plan.get('componentResources'))
                if plan.get("revisionBase"):
                    await asyncio.to_thread(verify_revision_base, plan["revisionBase"])
            if category != 'wps' and artifact_path.exists():
                raise HTTPException(409, '已有未经完整校验的成果，请先核对。')
            if category == 'wps' and plan.get("cadReportSource"):
                await asyncio.to_thread(verify_report_source, plan["cadReportSource"])
            if category == 'wps' and not wps_input_unchanged(plan, artifact_path):
                raise HTTPException(409, '文档任务副本已变化，请核对已有文件后重新规划。')
            if not STORE.claim(task):
                return
            started = True

            async def phase(status):
                STORE.state(task, status)

            project_library = library_for(plan.get("projectRoot")) if category == "cad" else None

            cad_options = {}
            if category == "cad":
                cad_options.update(app.component_scope(plan.get("componentFolder")))
                if project_library:
                    cad_options["component_library"] = project_library
                verify_resources(plan.get("calls", []), plan.get("runtimeOperations", []))
                for component in plan.get("projectComponents", []):
                    verify_resources(component["calls"])

            def scoped_cad_service(name):
                return app.service(name, **cad_options)

            components = []
            if category == "cad":
                components = await create_project_components(plan, app.DATA, cad_workflow, scoped_cad_service, app.tool)
            if task["kind"] == "cad_component":
                await phase("verifying")
                async with scoped_cad_service("autocad") as client:
                    await app.tool(client, "acad_start", wait_seconds=100)
                    await prepare_components(client, app.tool, [
                        ("component_insert", {"component_id": item["component_id"]}) for item in components
                    ])
                result = {"workflow": "cad_component", "projectComponents": components}
                artifact_path.parent.mkdir(parents=True, exist_ok=True)
                artifact_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            elif task['kind'] == 'create':
                from cad_create_workflow import sheet_metadata
                profile = (template or {}).get("profile", {})
                if profile.get("dwg_sha256") and profile["dwg_sha256"] != template["digest"]:
                    raise HTTPException(409, "CAD 图框档案与已固定的模板版本不一致。")
                sheet = sheet_metadata(profile, plan["geometry"].get("title_fields", {}))
                result = await cad_workflow(scoped_cad_service, app.tool, app.DATA, plan['calls'], plan['unit'], plan['unitCode'],
                                            Path(template['snapshot']) if template else None, artifact_id=task['id'], phase=phase,
                                            stages=plan['geometry'].get('stages'), call_outputs=plan.get('callOutputs'),
                                            call_views=plan.get('callViews'),
                                             runtime_operations=plan.get('runtimeOperations'), requirements=plan.get('requirements'),
                                             sheet=sheet, revision_check=plan.get("revisionCheck"),
                                             revision_base=plan.get("revisionBase"))
                result['template'] = template['name'] if template else None
                result['workflow'] = 'create'
                if plan.get("requestContract"):
                    result["requestEvidence"] = assess_request(plan, result)
            elif task['kind'] == 'modify':
                edits = app.CadModification.model_validate({'source': plan['source'], 'edits': plan['edits']}).edits
                result = await modify_cad_workflow(scoped_cad_service, app.tool, app.DATA, Path(plan['sourcePath']), plan['sourceDigest'],
                                                   edits, plan['calls'], app.UNITS, artifact_id=task['id'], phase=phase,
                                                   repair_dimension_layout=plan.get('repairDimensionLayout', False))
            elif task['kind'] == 'solidworks_mcp':
                result = await execute_sequence(plan, artifact_path, app.service, app.tool, phase)
            elif task['kind'] == 'solidworks':
                result = await build_radial_part(app.service, app.tool, artifact_path,
                                                 RadialPart.model_validate(plan['radialPart']), Path(template['snapshot']), phase)
            else:
                if "reportRows" in plan:
                    result = await execute_source_report(plan, artifact_path, app.service, app.tool, phase)
                elif "documentSections" in plan:
                    result = await execute_new_document(plan, artifact_path, app.service, app.tool, phase)
                else:
                    result = await execute_template_document(
                        task, artifact_path, app.service, app.tool, wps_workflow, phase,
                    )
                result.update(documentId=plan['documentId'], workflow='wps')
            if components:
                result["projectComponents"] = components
            result['templateVersion'] = template['digest'] if template else None
            result['parameterVersion'] = task['parameterVersion']
            STORE.checkpoint(task, result, artifact_path)
            # Delivery is separate from successful execution: recovery never repeats desktop writes.
            with activity("step", "deliver"):
                await deliver(task, result)
        except asyncio.CancelledError:
            try:
                result = STORE.recovered_result(task)
            except Exception:
                result = None
            if result:
                STORE.state(task, "completed", result=result, error="服务停止前成果已完成，可下载。")
                raise
            STORE.state(task, 'interrupted', error='服务停止，执行结果待核对；不会自动重复执行。')
            raise
        except Exception as exc:
            handle_failure(task, exc, artifact_path, started)


def wps_input_unchanged(plan, path):
    if "reportRows" in plan or "documentSections" in plan:
        return not path.exists()
    return path.is_file() and digest(path) == plan["documentDigest"]


def handle_failure(task, exc, artifact_path, started):
    try:
        recovered = STORE.recovered_result(task)
        if recovered:
            STORE.state(task, 'completed', result=recovered, error='执行已完成，交付目录写入失败，可从任务成果下载。')
            return
        artifact_unchanged = (
            wps_input_unchanged(task['plan'], artifact_path) if task['kind'] == 'wps' else not artifact_path.exists()
        )
    except (OSError, HTTPException, ValueError, KeyError):
        artifact_unchanged = False
    error = exc.detail if isinstance(exc, HTTPException) else '执行失败，请检查桌面程序及日志。'
    retryable = (task['kind'] != 'solidworks_mcp' and not task["plan"].get("projectComponents")
                 and started and artifact_unchanged) and (not isinstance(exc, HTTPException) or exc.status_code >= 500)
    if retryable and not task.get('autoRetried') and task.get('nextAttempt') != 'manual':
        STORE.state(task, 'queued', error=error, autoRetried=True, nextAttempt='automatic')
    else:
        STORE.state(task, 'failed', error=error, retryable=retryable)


async def open_published_geometry(kind, saved_path, service, tool):
    """Leave the editable workspace copy open and keep the verified archive separate."""
    path = Path(saved_path).resolve(strict=True)
    solidworks = kind == "solidworks"
    async with service("solidworks" if solidworks else "autocad") as client:
        if solidworks:
            result = await tool(client, "open_model", input_data={"file_path": str(path)})
            opened_path = (result.get("model") or {}).get("path")
        else:
            await tool(client, "acad_start", wait_seconds=100)
            result = await tool(client, "drawing_open", path=str(path), read_only=False)
            opened_path = result.get("path")
        if (result.get("status") == "error" or result.get("success") is False or result.get("error")
                or result.get("read_only") is True or not opened_path or Path(opened_path).resolve() != path):
            raise HTTPException(502, "桌面软件未确认已打开交付文件。")


async def deliver(task, result):
    import agent_backend as app
    plan = task['plan']
    path = task_artifact(task, app.DATA)
    if task["kind"] == "cad_component":
        STORE.state(task, "completed", result={**result, "filename": "项目组件创建记录.json",
                                               "savedPath": result["projectComponents"][0]["path"]}, error=None)
        return
    if task['kind'] == 'wps':
        filename = artifact_filename(plan.get("outputTitle"), f"文档-{plan['documentId']}", ".docx")
        # Keep the existing download/preview API compatible with background tasks.
        metadata = {'completedAt': __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(), **result}
        marker = path.with_name('completed')
        if "replacements" in plan and not marker.exists():
            marker.write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf-8')
    elif task['kind'] == 'solidworks_mcp':
        filename = artifact_filename(plan.get('outputTitle'), 'SolidWorks-' + task['id'], '.json')
    elif task['kind'] == 'solidworks':
        filename = artifact_filename(plan.get('outputTitle'), '零件-' + task['id'], '.sldprt')
    else:
        filename = artifact_filename(drawing_title_for_delivery(plan.get('outputTitle')),
                                     ('修改图纸-' if task['kind'] == 'modify' else '图纸-') + task['id'], '.dwg')
    delivery = await app.publish_output(path, plan.get('outputFolder'), filename)
    saved_path = delivery.get('savedPath')
    if task["kind"] in ("create", "modify", "solidworks") and saved_path and Path(saved_path).is_file():
        try:
            with activity("step", "open_output"):
                await open_published_geometry(task["kind"], saved_path, app.service, app.tool)
        except Exception:
            logger.warning("Could not open published CAD artifact for task %s", task["id"], exc_info=True)
            delivery["desktopOpenWarning"] = "文件已保存到工作区。桌面软件自动打开失败，可手动打开该文件。"
        else:
            delivery["desktopOpened"] = True
    STORE.state(task, 'completed', result={**result, **delivery, 'filename': Path(saved_path).name if saved_path else filename}, error=None)


async def recover():
    for task in STORE.all_unfinished():
        try:
            result = STORE.recovered_result(task)
            if result:
                # Return the existing artifact. Do not republish a file with an uncertain delivery status.
                STORE.state(task, 'completed', result=result, error='服务恢复：已核对现有成果，可下载；未重复执行。')
            elif task['status'] == 'queued':
                spawn(task)
            else:
                STORE.state(task, 'interrupted', error='上次执行中断，尚无完整校验记录，请核对已有文件后重新规划。')
        except Exception:
            STORE.state(task, 'interrupted', error='恢复校验失败，请检查现有成果，系统未自动重试。')


async def request(body: TaskRequest):
    if body.action == 'parameters':
        return STORE.parameters(body.user_id, body.thread_id)
    if body.action == 'save_parameters':
        names = [row.name for row in body.rows]
        if len(names) != len(set(names)):
            raise HTTPException(422, '参数名称不能重复。')
        return STORE.save_parameters(body.user_id, body.thread_id, body.version, [row.model_dump() for row in body.rows])
    if body.action == 'list':
        tasks = STORE.list(body.user_id, body.thread_id)
        for task in tasks:
            task['dependencyPending'] = STORE.is_dependency_pending(task)
            recommendation = task['plan'].get('webRecommendation')
            task['pendingWebRecommendation'] = bool(recommendation and not reference_decided(body.user_id, recommendation['id']))
        return {'tasks': tasks, 'parameters': STORE.parameters(body.user_id, body.thread_id)}
    task = STORE.get(body.user_id, body.task_id)
    if task['thread'] != body.thread_id:
        raise HTTPException(404, '该任务不属于当前对话。')
    if body.action in ('cad_plot', 'cad_review'):
        from cad_visual_review import visual_action
        return await visual_action(STORE, task, body)
    if body.action == 'get':
        if source := task['plan'].get('cadReportSource'):
            with STORE.connect() as db:
                task['reportOutdated'] = source['taskId'] in STORE.revision_parents(db, task['owner'], task['thread'])
        return task
    if body.action == 'confirm':
        recommendation = task['plan'].get('webRecommendation')
        if recommendation and not reference_decided(body.user_id, recommendation['id']):
            raise HTTPException(409, '请先在对话中决定是否将推荐文档加入知识库。')
        task = STORE.confirm(body.user_id, body.task_id, body.revision)
        if task['status'] == 'queued':
            spawn(task)
        return task
    if body.action == 'retry':
        task = STORE.retry(task, body.revision, body.version)
        spawn(task)
        return task
    if body.action == 'scope':
        with task_activity(task, "核对修改范围"):
            await change_scope(task, body)
        return STORE.get(body.user_id, body.task_id)
    raise HTTPException(422, '未知任务操作。')


async def change_scope(task, body):
    import agent_backend as app
    from agent_cad import NATIVE_GEOMETRY_EDITS
    from agent_workflows import cad_source_copy
    if task['kind'] != 'modify' or task['status'] != 'awaiting_confirmation':
        raise HTTPException(409, '仅待确认的修改任务可调整范围。')
    plan = task['plan']
    seed = plan['seedEdits']
    if plan.get('repairDimensionLayout') or any(edit['operation'] in NATIVE_GEOMETRY_EDITS for edit in seed):
        raise HTTPException(422, '成组几何及尺寸修改须整体复核。请重新规划所需的修改范围。')
    if body.scope not in ('selected', 'same_radius', 'current_block'):
        raise HTTPException(422, '无效作用范围。')
    originals = {row['handle']: row['original'] for row in plan['seedRows']}
    edits = seed
    if body.scope == 'selected' and body.handles:
        edits = [edit for edit in seed if edit['handle'] in body.handles]
        if not edits:
            raise HTTPException(422, '至少选择一个已核对实体。')
    elif body.scope == 'current_block':
        if len(originals) != 1 or not all(row['type'] == 'AcDbBlockReference' for row in originals.values()):
            raise HTTPException(422, '当前图块范围需选中一个图块参照；只修改该参照的整体属性，不改共享块定义。')
    elif body.scope == 'same_radius':
        if len(seed) != 1 or seed[0]['operation'] != 'radius':
            raise HTTPException(422, '同规格孔范围需要一个圆的半径修改作为基准。')
        radius = next(iter(originals.values()))['radius']
        candidates = []
        async with cad_source_copy(app.service, app.tool, app.DATA, Path(plan['sourcePath']), True, plan['sourceDigest']) as (client, drawing, _, _):
            offset = 0
            while offset is not None:
                page = await app.tool(client, 'entity_find', drawing=drawing['path'], object_type='AcDbCircle', offset=offset, limit=100)
                for item in page['entities']:
                    row = await app.tool(client, 'entity_inspect', drawing=drawing['path'], handle=item['handle'])
                    if abs(row['radius'] - radius) < 1e-7:
                        candidates.append(row)
                    if len(candidates) > 60:
                        raise HTTPException(422, '同规格圆超过 60 个，请缩小范围。')
                offset = page['next_offset']
        originals = {row['handle']: row for row in candidates}
        edits = [{**seed[0], 'handle': handle} for handle in originals]
        if not edits:
            raise HTTPException(409, '找不到符合条件的圆，请重新规划。')
    typed = app.CadModification.model_validate({'source': plan['source'], 'edits': edits}).edits
    rows = edit_rows(typed, originals)
    def apply(row):
        if row['revision'] != body.revision or row['status'] != 'awaiting_confirmation':
            raise HTTPException(409, '任务已变化，请刷新。')
        row['plan'].update(edits=edits, rows=rows, scope=body.scope)
        row['revision'] += 1
        row.pop('confirmedAt', None)
    return STORE.change(body.user_id, body.task_id, apply)


async def file_request(request):
    import agent_backend as app
    app.authorize(request.headers.get('authorization'))
    body = TaskRequest.model_validate(await request.json())
    task = STORE.get(body.user_id, body.task_id)
    if task['thread'] != body.thread_id:
        raise HTTPException(404, '任务不属于当前对话。')
    result = task.get('result') or {}
    preview = body.action == 'preview'
    if preview and task['kind'] == 'modify':
        path = Path(task['plan']['sourcePath'])
        if digest(path) != task['plan']['sourceDigest']:
            raise HTTPException(409, '来源已变化，请重新核对。')
    elif task['status'] == 'completed':
        if STORE.recovered_result(task) is None:
            raise HTTPException(409, '成果缺少完整校验记录，请先核对。')
        path = task_artifact(task, app.DATA)
        if preview and task['kind'] in ('wps', 'solidworks'):
            if task['kind'] == 'wps':
                pdf = path.with_name('preview.pdf')
                if result.get('preview') and pdf.is_file():
                    if body.preview_page is None:
                        return FileResponse(pdf, filename=pdf.name, content_disposition_type="inline")
                    path = pdf
            from file_preview import render_preview
            return await render_preview(path, app.service, app.tool, body.preview_page or 0)
    else:
        raise HTTPException(409, '尚无可下载的完整成果。')
    media_type = "application/octet-stream" if task["kind"] == "solidworks" else None
    return FileResponse(path, media_type=media_type,
                        filename=task.get("result", {}).get("filename", path.name) if not preview else path.name)
