"""Confirmed plans execute without a second model interpretation."""
import asyncio
import contextvars
import json
import logging
import re
import os
from contextlib import asynccontextmanager, contextmanager, nullcontext
from functools import partial
from uuid import UUID, uuid4
from typing import Annotated
from pathlib import Path

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse

from engineering_tasks import TaskStore, digest, now, is_batch, is_part_batch
from agent_outputs import artifact_filename, register_saved_output
from agent_outputs import INTERMEDIATE_FOLDER, delivery_directory, drawing_title_for_delivery
from agent_activity import activity, capture
from wps_document_workflow import execute_new_document, execute_source_report, execute_template_document
from solidworks_workflow import RadialPart, build_radial_part
from solidworks_tools import execute_sequence, is_final_delivery_stage, primary_solidworks_file, read_resume, resume_manifest, verified_feature_reference
from solidworks_trace import CURRENT_TRACE, SolidWorksTrace
from solidworks_project import (acceptance_summary, motion_summary, blocked_project, recovery_plan, require_delivery,
                                verify_receipts, parallel_retry_plan, retry_targets)
from solidworks_parallel import WORKERS, execute_parallel_build
from solidworks_delivery_evidence import load_part_snapshots
from solidworks_requirement_acceptance import accept_required_parameters, acceptance_state, unavailable_acceptance
from solidworks_shell_acceptance import inspect_shell_parameters
from solidworks_background import solidworks_task
from solidworks_live_preview import MAX_LIVE_MESH_BYTES, LivePartPreview, live_mesh_path
from solidworks_snapshot import has_model_snapshot, model_snapshot_path
from cad_request_evidence import assess_request, link_delivery_records
from cad_resources import verify_resources
from cad_plan_revision import verify_revision_base
from cad_wps_report import verify_report_source
from project_components import create_project_components, library_for

logger = logging.getLogger(__name__)

ROOT = Path(os.environ.get('ENGINEER_TASK_ROOT') or Path(__file__).resolve().parent / '.data' / 'engineering').resolve()
STORE = TaskStore(ROOT)
JOBS = {}
CHECK_JOBS = {}
FAILURE_NOTE_JOBS = {}
CONTINUATION_JOBS = {}
CHAT_JOBS = {}
MAX_SOLIDWORKS_CONTINUATIONS = 3
QUEUES = {name: asyncio.Lock() for name in ('cad', 'wps')}
STOPPED_BY_USER = '已停止。已校验的成果保留，当前写入结果以保存记录为准。'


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


def present_live_preview_times(task, data):
    progress = task.get("parallelProgress", {})
    for part in (task["plan"].get("parallelBuild") or {}).get("parts", ()):
        preview = progress.get(part["id"], {}).get("preview")
        if preview and "publishedAt" not in preview:
            path = live_mesh_path(task_artifact(task, data), part["id"])
            try:
                preview["publishedAt"] = path.stat().st_mtime_ns // 1_000_000
            except OSError:
                continue


class Parameter(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    value: str = Field(max_length=1000)
    unit: str = Field(default='', max_length=40)
    source: str = Field(default='', max_length=500)


PlotCoordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class TaskRequest(BaseModel):
    retry_unit: str = Field(default="_model", max_length=64)
    retry_generation: int = Field(default=0, ge=0)
    motion_note: str = Field(default="", max_length=2000)
    motion_conversation: list[dict] | None = None
    motion_workspace_path: str | None = Field(default=None, max_length=32_000)
    mesh_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    review_snapshot: str | None = Field(default=None, max_length=64)
    plot_focus: tuple[PlotCoordinate, PlotCoordinate] | None = None
    review_attachment: UUID | None = None
    review_page: int = Field(default=1, ge=1, le=4)
    image_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_profile: str | None = Field(default=None, max_length=100)
    preview_page: int | None = Field(default=None, ge=0)
    preview_model: int | None = Field(default=None, ge=0)
    preview_part: str | None = Field(default=None, pattern=r"^(?:_model|_assembly|[a-zA-Z][a-zA-Z0-9_-]{0,31})$")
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
    if task['status'] == 'queued' and not task.get('stopRequestedAt') and (key not in JOBS or JOBS[key].done()):
        if dependency := task['plan'].get('dependsOn'):
            preceding = STORE.get(task['owner'], dependency)
            if preceding['status'] != 'completed' and (preceding.get('continuation') or {}).get('status') == 'planning':
                return
            if preceding['status'] in ('failed', 'interrupted', 'superseded'):
                blocked = STORE.state(task, 'failed', retryable=False, dependencyBlocked=True,
                                      error='前置任务未完成，本任务未执行。')
                for dependent in STORE.queued_dependents(blocked):
                    spawn(dependent)
                return
            if preceding['status'] != 'completed':
                return
        JOBS[key] = asyncio.create_task(run(task), name='engineering-' + key)


@contextmanager
def task_activity(task, label, *, continuation=False):
    run_id = f"continuation:{task.get('attempt', 0)}" if continuation else uuid4().hex
    events = []

    def update(status="running"):
        STORE.record_activity(task, run_id, label, status, events)

    with capture(events, update), solidworks_task(task["plan"].get("outputTitle") or "工程任务"):
        try:
            yield events
        except asyncio.CancelledError:
            update("stopped")
            raise
        except Exception:
            update("failed")
            raise
        else:
            current = STORE.get(task['owner'], task['id'])
            if continuation:
                update("done" if current.get("continuation", {}).get("status") == "queued" else "failed")
            else:
                update({"failed": "failed", "queued": "failed", "interrupted": "stopped"}.get(current["status"], "done"))


@asynccontextmanager
async def inspection_service(task, name):
    import agent_backend as app

    plan = task["plan"]
    if task['kind'] == 'solidworks_mcp' and is_batch(plan):
        # Keep instance 1 available for the next batch. In single-instance mode
        # only inspection waits for the delivery chain to become idle.
        while WORKERS.limit == 1 and plan.get("deliveryId") and await asyncio.to_thread(STORE.delivery_busy, task):
            await asyncio.sleep(1)
        exclude = (1,) if WORKERS.limit > 1 else ()
        async with WORKERS.lease("分批建模校核", exclude=exclude) as worker:
            async with app.service(name, solidworks_worker=worker) as client:
                yield client
    elif plan.get("parallelBuild"):
        async with WORKERS.lease("模型校核") as worker:
            async with app.service(name, solidworks_worker=worker) as client:
                yield client
    else:
        async with app.service(name) as client:
            yield client


def deferred_requirements(task):
    plan = task["plan"]
    if (task["kind"] == "solidworks_mcp" and is_part_batch(plan) and (is_final_delivery_stage(plan) or plan.get("modelingScope"))
            and plan.get("solidworksRequirementReview", True)):
        return plan.get("modelRequirements", {}).get("parameters", ())
    return ()


async def finish_part_review(task):
    import agent_backend as app
    from solidworks_tools import review_saved_parts

    updates = {}

    def publish(row):
        if row.get("backgroundReview") == "running" and row["revision"] == task["revision"]:
            row["result"].update(updates)
            row.pop("backgroundReview", None)

    try:
        with solidworks_task("零件复验和预览"):
            result = await asyncio.to_thread(STORE.recovered_result, task)
            artifact = task_artifact(task, app.DATA)
            if result.get("deferredPartReview"):
                updates = await review_saved_parts(result, artifact, partial(inspection_service, task), app.tool)
            if parameters := deferred_requirements(task):
                updates["requirementAcceptance"] = await verify_solidworks_requirements(
                    task, parameters, {**result, **updates}, artifact, app)
    except Exception:
        logger.warning("Cannot inspect delivered batch %s", task["id"], exc_info=True)
    finally:
        STORE.change(task["owner"], task["id"], publish)


async def finish_model_check(task, extraction, profile):
    import agent_backend as app
    from solidworks_model_check import run_model_check

    owner, key = task['owner'], task['id']
    result = task['result']

    def publish(row):
        if row.get('modelCheck', {}).get('status') == 'running' and row['revision'] == task['revision']:
            row['modelCheck'] = report

    report = {'status': 'stopped'}
    try:
        features = await extraction if extraction is not None else None
        request = STORE.staged_check_request(task) if task.get("checkAfterDelivery") else task['plan']['modelCheckRequest']
        files = result.get('files') or [result.get('savedPath') or task_artifact(task, app.DATA)]
        with solidworks_task('模型校核'):
            report = await run_model_check(request, files, partial(inspection_service, task), app.tool,
                                           profile=profile, extracted=features, evidence=result)
    except Exception:
        logger.warning('Model check failed for %s', key, exc_info=True)
        report = {'status': 'failed', 'detail': '模型校核未完成，可在对话中引用文件重新校核。'}
    finally:
        STORE.change(owner, key, publish)


def start_check(task, extraction=None):
    from agent_models import REQUEST_MODEL
    key = task['id']
    profile = task["plan"].get("repairProfile") or REQUEST_MODEL.get()

    async def inspect():
        jobs = []
        if task.get("modelCheck", {}).get("status") == "running":
            jobs.append(finish_model_check(task, extraction, profile))
        if task.get("backgroundReview") == "running":
            jobs.append(finish_part_review(task))
        if len(jobs) == 1:
            await jobs[0]
        else:
            await asyncio.gather(*jobs)

    job = contextvars.Context().run(asyncio.create_task, inspect(), name='model-check-' + key)
    CHECK_JOBS[key] = job

    def done(finished):
        if CHECK_JOBS.get(key) is finished:
            CHECK_JOBS.pop(key)
        if extraction is not None:
            if not extraction.done():
                extraction.cancel()
            elif not extraction.cancelled():
                extraction.exception()
        if not finished.cancelled() and (error := finished.exception()):
            logger.error('Cannot publish model check for %s', key, exc_info=error)

    job.add_done_callback(done)


async def run(task):
    labels = {"automatic": "自动重试", "manual": "手动重试", "recovery": "服务恢复后自动续跑"}
    while task['status'] == 'queued':
        events = ()
        extraction = None
        batch = task["kind"] == "solidworks_mcp" and is_batch(task["plan"])
        try:
            if not batch and (request := task['plan'].get('modelCheckRequest')):
                from agent_models import REQUEST_MODEL
                from solidworks_model_check import extract_features
                extraction = contextvars.Context().run(asyncio.create_task,
                    extract_features(request, task['plan'].get('repairProfile') or REQUEST_MODEL.get()),
                    name='model-features-' + task['id'])
            with task_activity(task, labels.get(task.get('nextAttempt'), "自动执行" if task.get('autoExecute') else "确认执行")) as events:
                await execute_task(task)
            if extraction is not None:
                completed = STORE.get(task['owner'], task['id'])
                if completed.get('modelCheck', {}).get('status') == 'running':
                    start_check(completed, extraction)
                    extraction = None
        except asyncio.CancelledError:
            stopped = STORE.get(task['owner'], task['id'])
            if not stopped.get('stopRequestedAt'):
                remember_failure_note(stopped, events)
            raise
        finally:
            if extraction is not None:
                if not extraction.done():
                    extraction.cancel()
                await asyncio.gather(extraction, return_exceptions=True)
        task = STORE.get(task['owner'], task['id'])
        if task['status'] == 'completed' and task['kind'] == 'solidworks_mcp':
            record_solidworks_completion(task)
            task = STORE.get(task['owner'], task['id'])
        if (task.get('continuation') or {}).get('status') == 'planning':
            spawn_solidworks_continuation(task)
            if task['status'] != 'completed':
                return
        if (batch and task["status"] == "completed" and
                (task.get("modelCheck", {}).get("status") == "running" or task.get("backgroundReview") == "running")):
            start_check(task)
        if note := remember_failure_note(task, events):
            spawn_failure_note(task, note)
    for dependent in STORE.queued_dependents(task):
        spawn(dependent)


def current_failure_note_id(task):
    return f"{task['id']}:{task['revision']}:{task.get('attempt', 0)}"


def record_continuation_note(row, phase, text):
    key = f"{current_failure_note_id(row)}:continuation:{phase}"
    row.setdefault("progressNotes", {}).setdefault(key, {
        "id": key, "taskId": row["id"], "createdAt": now(), "status": "ready", "kind": "progress", "text": text,
    })


def spawn_solidworks_continuation(task):
    key = task['id']
    if key not in CONTINUATION_JOBS or CONTINUATION_JOBS[key].done():
        job = asyncio.create_task(continue_solidworks(task), name="solidworks-continuation-" + key)
        CONTINUATION_JOBS[key] = job
        job.add_done_callback(lambda done: CONTINUATION_JOBS.pop(key, None)
                              if CONTINUATION_JOBS.get(key) is done else None)


def continuation_models(task):
    root = Path(task["plan"]["outputFolder"]).resolve()
    saved = {item["savedModel"]: item["digest"] for item in task.get("savedModels", {}).values()}
    partial = task.get("partialResult") or {}
    if partial.get("savedPath"):
        saved[partial["savedPath"]] = partial.get("snapshotDigest")
    if task["status"] == "completed":
        result = task.get("result") or {}
        for file in [*(result.get("files") or []), result.get("savedPath")]:
            if file and Path(file).suffix.casefold() in {".sldprt", ".sldasm", ".slddrw"}:
                saved.setdefault(file, None)
    files = []
    for file, fingerprint in saved.items():
        try:
            path = Path(file).resolve(strict=True)
            if (path.is_relative_to(root) and path.is_file()
                    and (digest(path) == fingerprint if fingerprint else task["status"] == "completed")):
                files.append({"path": str(path), "partial": file == partial.get("savedPath")})
        except OSError:
            continue
    return files


async def continue_solidworks(task):
    label = "规划下一阶段" if task["status"] == "completed" else "规划失败后的续建"
    if (task.get("continuation") or {}).get("retryUnit"):
        label = "手动重试 · 重新规划执行任务单"
    with task_activity(task, label, continuation=True):
        await _plan_solidworks_continuation(task)


async def _plan_solidworks_continuation(task):
    import agent_backend as app
    from agent_react import ModelTemporarilyUnavailable

    child = None
    reason = "续建任务已取消。"
    quiet_model_failure = False
    request = task.get("continuation") or {}
    unit = request.get("retryUnit")
    try:
        if unit and task["plan"].get("parallelBuild"):
            with activity("step", "prepare_continuation"):
                params = {"version": task["parameterVersion"], "rows": task["parameters"]}
                plan = await asyncio.to_thread(parallel_retry_plan, task, params, unit, digest)
                if task.get("checkAfterDelivery"):
                    plan["modelCheckRequest"] = STORE.staged_check_request(task)
        else:
            with activity("step", "prepare_continuation"):
                models = await asyncio.to_thread(continuation_models, task)
            plan, reason = await app.replan_solidworks_task(task, models)
        if not plan:
            reason = reason or "对话模型未提交可执行的续建任务单。"
        else:
            child = STORE.queue_solidworks_continuation(task, plan)
    except ModelTemporarilyUnavailable as exc:
        quiet_model_failure = True
        reason = str(exc.detail)
        logger.warning("SolidWorks continuation exhausted model retries for %s", task["id"])
    except (HTTPException, TimeoutError, OSError, ValueError) as exc:
        logger.warning("SolidWorks continuation failed for %s", task["id"], exc_info=True)
        child = None
        reason = str(getattr(exc, "detail", None) or "重新规划或保存续建任务单失败，请检查后台日志。")
    except Exception:
        logger.exception("Could not continue SolidWorks task %s", task["id"])
        child = None
        reason = "重新规划时发生内部错误，请检查后台日志。"

    if child:
        spawn(child)
        return

    def report_failure(row):
        if row.get('stopRequestedAt') or (unit and row.get("continuation") != request):
            return
        row["continuation"] = {**request, "status": "failed", "reason": reason}
        if not quiet_model_failure and not unit:
            record_continuation_note(row, "stopped", f"自动续建已停止。{reason}")

    updated = STORE.change(task["owner"], task["id"], report_failure)
    for dependent in STORE.queued_dependents(updated):
        spawn(dependent)


def delivery_progress_text(plan, outcome):
    progress = plan.get("deliveryProgress") or {}
    titles = progress.get("titles") or []
    current = progress.get("current")
    if not isinstance(current, int) or len(titles) < 2 or not 1 <= current <= len(titles):
        return ""
    current_title = titles[current - 1]
    following = titles[current] if current < len(titles) else None
    if outcome == "queued":
        lines = [f"本次设计分 {len(titles)} 个任务单。即将自动执行第 {current} 项「{current_title}」。"]
        if current == 1:
            lines.append("\n".join(f"{i}. {title}" for i, title in enumerate(titles, 1)))
        return "\n\n".join(lines)
    if outcome == "completed":
        return (f"第 {current}/{len(titles)} 个任务单「{current_title}」已完成。"
                + (f"下一项任务是「{following}」。" if following else "本次分项交付已执行完毕。"))
    return (f"第 {current}/{len(titles)} 个任务单「{current_title}」已停止。"
            + (f"处理当前任务的错误后，再进入下一项「{following}」。" if following else "请先核对当前任务的错误。"))


def solidworks_completion_text(task):
    title = task["plan"].get("outputTitle") or "SolidWorks 模型"
    delivery = task.get("result") or {}
    if delivery.get("diagnosticOnly"):
        return f"「{title}」诊断已完成，未生成新的交付模型。"
    primary = primary_solidworks_file(delivery.get("files", []))
    name = f"，主要成果为「{primary.name}」" if primary else ""
    # delivery 围栏是给前端的显式标记，让它把交付摘要渲染成卡片而不是散文。
    summary = "```delivery\n" + "\n".join(filter(None, [
        delivery_progress_text(task["plan"], "completed"),
        f"「{title}」已执行 {delivery.get('stepCount', 0)} 个步骤{name}。",
    ])) + "\n```"
    if delivery.get("modelDelivery"):
        summary += ("\n\n**3D 总装已交付** · 固定布局版本，运动配合未完成。" if delivery["modelDelivery"].get("staticOnly")
                    else "\n\n**3D 总装已交付** · 已核对总装文件与零件引用。")
        if task["plan"].get("stageKind") == "static":
            summary += "\n\n如需添加运动，请在对话中引用已保存的 .SLDASM 文件并说明工况。"
        if delivery.get("motionAcceptance") and not delivery.get("motionStudies"):
            summary += "\n\n机构运动尚未完成验收，可在现有总装上复测。"
    if preview := delivery.get("nativePreview"):
        runs = preview.get("runs", [])
        count = sum(len(r["frames"]) > 1 for r in runs)
        summary += (f"\n\n已取得 {count} 组原生运动轨迹，可在预览页拖动滑块。"
                    if count else "\n\n总装已保存，暂未取得可拖动的原生运动轨迹。")
        return summary
    if delivery.get("motionStudies"):
        lines = []
        for study in delivery["motionStudies"]:
            reached = sum(bool(frame.get("reached")) for frame in study["frames"])
            state = {"passed": "通过", "failed": "未通过"}.get(study.get("status"), "待复核")
            reason = study.get("error") or study.get("detail") or ""
            action = (
                "可在查看验收中回放实测姿态"
                if reached >= 2
                else "仅有一个到位姿态"
                if reached
                else "暂无可回放姿态"
            )
            lines.append(
                f"{study['name']} · {state} · 到位 {reached}/{study['total']} · {action}"
                + (f"。{reason}" if state != "通过" and reason else "")
            )
        summary += "\n\n**机构运动验收**\n\n" + "\n\n".join(lines)
    if motion := task["plan"].get("motionTask"):
        if pending := motion.get("deferred"):
            summary += f"\n\n有 {len(pending)} 项需求仍待复核，可展开运动需求查看原因。"
        if motion.get("issues"):
            summary += "\n\n" + "\n".join(motion["issues"])
    if "modelRequirements" in task["plan"] or delivery.get("motionStudies"):
        rows = delivery.get("requirementAcceptance", [])
        if rows:
            states = [acceptance_state(row) for row in rows]
            passed, failed, missing = (states.count(state) for state in ("passed", "failed", "missing"))
            return f"{summary}\n\n**必要参数验收** · 通过 {passed} 项，实测不符 {failed} 项，待复核 {missing} 项。"
        return summary
    if not delivery.get("modelChecks") or task.get("checkAfterDelivery") or "solidworksRequirementReview" in task["plan"]:
        return summary
    messages = [summary, "### 验收结果"]
    names = {"bounding_box_mm": "包围盒尺寸（X × Y × Z）", "component_count": "组件实例数",
             "no_interference": "装配干涉", "solid_body_count": "实体数量", "volume_mm3": "体积",
             "feature_count": "特征数量", "mass_kg": "质量", "mate_count": "配合数量"}
    units = {"components": "个", "bodies": "个", "features": "个", "count": "个", "mm^3": "mm³", "deg": "°"}
    model_checks = delivery.get("modelChecks", [])

    def display(value):
        if value is None:
            return "未取得"
        if isinstance(value, (list, tuple)):
            return " × ".join(map(display, value))
        if isinstance(value, bool):
            return "是" if value else "否"
        return str(value)

    for entry in model_checks:
        result = entry["result"]
        measured = result.get("measured") or {}
        label = entry.get("document") or ("最终模型验收" if entry["step"] == "最终验收" else f"节点 `{entry['step']}`")
        checks = result.get("checks") or []
        interference = measured.get("interference") or ((result.get("data") or {}) if entry["tool"] == "check_interference" else {})
        count = interference.get("interference_count")
        rows = []
        if checks:
            passed = sum(row.get("passed") is True for row in checks)
            failed = sum(row.get("passed") is False for row in checks)
            messages.append(f"**{label}** · {passed} 项通过，{failed} 项未通过，{len(checks) - passed - failed} 项未确认。")
            for check in checks:
                state = check.get("passed")
                status = "通过" if state is True else "未通过" if state is False else "未确认"
                key = check["name"]
                if key == "no_interference":
                    actual = f"{count} 处" if count is not None else "未取得干涉数量"
                    expected = "0 处" if check.get("expected") is True else "存在干涉"
                    detail = f"实测 {actual}，预期 {expected}"
                else:
                    unit = check.get("unit") or ""
                    suffix = f" {units.get(unit, unit)}" if unit else ""
                    detail = f"实测 {display(check.get('actual'))}{suffix}，预期 {display(check.get('expected'))}{suffix}"
                    if check.get("tolerance") is not None:
                        detail += f"，允许偏差 ±{check['tolerance']:g}{suffix}"
                basis = check.get("basis") or {}
                label = basis.get("label") or names.get(key, key)
                source = f" · 依据 {basis['source']}" if basis.get("source") else ""
                reason = f" · {check['detail']}" if check.get("detail") else ""
                rows.append(f"- **{label} · {status}**  \n  {detail}{source}{reason}。")
                if key == "no_interference":
                    # 明细嵌在该检查项下，前端才能把它折叠进这一条。
                    pairs = interference.get("interferences") or []
                    for pair in pairs[:10]:
                        parts = " / ".join(pair.get("components") or []) or "组件未报告"
                        volume = pair.get("volume_mm3")
                        rows.append(f"  - 干涉明细 · {parts}"
                                    + (f"，重叠体积 {volume:g} mm³。" if volume is not None else "。"))
                    if count is not None and count > min(len(pairs), 10):
                        rows.append(f"  - 另有 {count - min(len(pairs), 10)} 处干涉未在此展开。")
        elif result.get("status") == "error" or result.get("verdict") == "inconclusive":
            messages.append(f"**{label} · 未确认**。{result.get('message', '')}")
        elif result.get("verdict") in {"fail", "failed"}:
            messages.append(f"**{label} · 未通过**。{result.get('message', '')}")
        elif entry["tool"] == "list_components":
            messages.append(f"**{label} · 通过**。{result['message']}")
        else:
            messages.append(f"**{label}** · 测量已完成。")
            if box := (measured.get("bounding_box_mm") or {}).get("size"):
                rows.append(f"- 包围盒尺寸（X × Y × Z）为 {display(box)} mm。")
            if measured.get("component_count") is not None:
                rows.append(f"- 组件实例数为 {measured['component_count']} 个。")
            if count is not None:
                rows.append(f"- 装配干涉 {count} 处。")
        if rows:
            messages.append("\n".join(rows))
    if any(Path(path).suffix.lower() == ".slddrw" for path in delivery.get("files", [])):
        drawing_checks = delivery.get("drawingChecks") or []
        messages.append("**工程图验收**")
        if not drawing_checks:
            messages.append("工程图已保存，本次没有单独的图纸验收记录。")
        for check in drawing_checks:
            # 每条检查连同明细拼成一块，明细才会真正嵌在该列表项下供前端折叠。
            entry = []
            if "assemblyDimensions" in check:
                labels = {"pattern_x": "孔组横距", "pattern_y": "孔组纵距", "pattern_diameter": "四处圆径",
                          "offset_x": "孔心横向边距", "offset_y": "孔心纵向边距", "base_width": "底板宽度",
                          "axis_pitch": "轴心距", "axis_height": "轴心至底座边缘", "shaft_diameter": "轴端直径",
                          "shaft_extension": "轴伸（自盖外端面）",
                          "envelope_x": "外形 X", "envelope_y": "外形 Y", "envelope_z": "外形 Z",
                          "control_x": "操作件横向中心距", "control_y": "操作件纵向中心距",
                          "control_diameter": "操作件直径",
                          "span_x": "可见横向跨度", "span_y": "可见纵向跨度"}
                views = check["assemblyDimensions"]
                kinds = {d["kind"] for v in views for d in v["measurements"]}
                annotated = any(v.get("dimensions_after", v["added"]) for v in views)
                entry.append(f"- **装配图标注 · {'通过' if annotated else '未通过'}**  \n"
                             f"  新增 {sum(v['added'] for v in views)} 项，单位 mm。")
                if not annotated:
                    entry.append("  - 未检测到有效尺寸，不可按完整工程图交付。")
                if any(k.startswith("envelope_") for k in kinds):
                    entry.append("  - 外形参考尺寸来自出图时的实体极值，模型变更后需重新出图。")
                for view in views:
                    measured = "、".join(f"{labels.get(d['kind'], d['kind'])} {d['value_mm']:g}"
                                        for d in view["measurements"])
                    if measured:
                        entry.append(f"  - {view['view']} · {measured}")
                    for warning in view["warnings"][:3]:
                        entry.append(f"  - {view['view']} · {warning}")
                missing = [label for label, group in (
                    ("安装孔组", {"pattern_x", "pattern_y", "pattern_diameter"}),
                    ("边距", {"offset_x", "offset_y"}), ("轴端直径", {"shaft_diameter"}),
                    ("中心高", {"axis_height"}), ("中心距", {"axis_pitch"})) if not group <= kinds]
                if missing:
                    entry.append("  - 本次未自动确认（如适用）：" + "、".join(missing) + "。")
                if "shaft_diameter" in kinds and "shaft_extension" not in kinds:
                    entry.append("  - 未确认轴伸长度。")
                supplement = check.get("supplement") or {}
                roles = {"end": "端视图", "section": "剖视图", "detail": "局部放大图", "mount": "安装面视图"}
                for v in supplement.get("views", []):
                    entry.append(f"  - {v['sheet']} · {roles[v['role']]} {v['name']}")
                if spec := supplement.get("requirements"):
                    entry.append(f"  - 技术要求依据《{spec['source']}》。配合公差为{'、'.join(spec.get('fits') or ['待校核'])}。")
                entry.extend(f"  - 待核对 · {w}" for w in supplement.get("warnings", []))
                entry.append("  - 可见跨度仅反映所选边界，标注结果不代表装配校核通过。")
            elif overlap := check.get("overlap"):
                if overlap.get("dimensions") == 0:
                    entry.append("- **标注重叠 · 未确认**  \n  主图没有可检查的尺寸。")
                else:
                    count = overlap.get("overlaps_after", 0)
                    entry.append(f"- **标注重叠 · {'通过' if count == 0 else '未通过'}**  \n"
                                 f"  实测 {count} 处，预期 0 处。")
                    findings = (overlap.get("remaining_overlaps") or []) + (overlap.get("annotation_overlaps") or [])
                    for item in findings[:10]:
                        entry.append(f"  - {item.get('dimension', '')} / {item.get('conflicts_with', '')} ({item.get('kind', '')})")
            elif check.get("status") == "error":
                entry.append(f"- **图纸完整性 · 未完成**  \n  {check.get('message', '')}")
            else:
                entry.append(f"- **图纸完整性 · {'通过' if check.get('passed') else '未通过'}**  \n"
                             f"  {check.get('errors', 0)} 项错误，{check.get('warnings', 0)} 项警告。")
                for item in (check.get("findings") or [])[:10]:
                    view = f" · {item['view']}" if item.get("view") else ""
                    entry.append(f"  - {item.get('message', item.get('rule', ''))}{view}")
            if entry:
                messages.append("\n".join(entry))
    return "\n\n".join(messages)


def record_solidworks_completion(task):
    key = f"{task['id']}:{task['revision']}:complete"

    def update(row):
        row.setdefault("progressNotes", {}).setdefault(key, {
            "id": key, "taskId": row["id"], "createdAt": now(), "status": "ready", "kind": "progress",
            "text": solidworks_completion_text(row),
        })
        plan = row["plan"]
        progress = plan.get("deliveryProgress") or {}
        current, titles = progress.get("current"), progress.get("titles") or []
        if (plan.get("autoAdvance") and not row.get("error") and not row.get('stopRequestedAt') and isinstance(current, int) and (1 <= current < len(titles) or (plan.get("stageKind") == "diagnostic" and titles))
                and not row.get("continuation")):
            row["continuation"] = {"status": "planning"}

    STORE.change(task["owner"], task["id"], update)


def remember_failure_note(task, events=()):
    if (task.get('stopRequestedAt') or task['kind'] not in {'solidworks', 'solidworks_mcp'}
            or task['status'] not in {'failed', 'interrupted'} or not task.get('error')):
        return None
    note_id = current_failure_note_id(task)
    if existing := task.get("failureNotes", {}).get(note_id):
        return existing if existing["status"] == "pending" else None
    block = task.get("projectBlock") or {}
    if block.get("stage") == "acceptance" and task.get("parallelProgress", {}).get("_assembly", {}).get("savedPath"):
        text = (f"「{task['plan'].get('outputTitle') or '总装'}」交付或验收中断。{task['error']}\n\n"
                f"已记录 {len(block.get('parts', []))} 个零件及总装的保存路径，"
                "总装引用检查已通过。可核对文件版本后复测。")
        note = {"id": note_id, "taskId": task["id"], "attempt": task.get("attempt", 0),
                "createdAt": now(), "status": "ready", "text": text, "model": None}
        STORE.change(task["owner"], task["id"],
                     lambda row: row.setdefault("failureNotes", {}).setdefault(note_id, note))
        return None
    progress = task.get("progressCheckpoint") or {}
    partial = task.get("partialResult") or {}
    repairs = [
        {"status": event["status"], **({"detail": event["detail"][:300]} if event.get("detail") else {})}
        for event in events if event.get("name") in {"_repair_operation", "_agent_repair_attempt"}
    ]
    facts = {
        "title": task['plan'].get('outputTitle') or 'SolidWorks 建模',
        "error": str(task["error"])[:1400],
        "completedSteps": sum(node.get("status") == "completed" for node in task.get("nodeStates", {}).values()) or progress.get("completed"),
        "lastSavedStep": progress.get("lastStep"),
        "repairs": repairs[-8:],
        "repairCount": sum(event.get("name") == "_repair_operation" for event in events),
        "agentRepairCalls": task.get("agentRepairCalls", 0),
        "hasPartialModel": bool(progress and task['kind'] == "solidworks_mcp"),
        "partialFilename": partial.get("filename"),
        "canResume": False,
    }
    if draft := task.get("repairDraft"):
        facts["repairDraft"] = {key: draft[key] for key in ("node", "reason", "blocked_on") if key in draft}
    missing_reference = re.search(r"无法定位前序结果\s+([A-Za-z][A-Za-z0-9_-]*#/[^\s。；]+)", facts["error"])
    if missing_reference and task["kind"] == "solidworks_mcp":
        import agent_backend as app
        snapshot = partial_solidworks_snapshot(task, task_artifact(task, app.DATA))
        if snapshot:
            reference = verified_feature_reference(missing_reference[1], task["plan"]["operations"], snapshot["results"])
            if reference:
                facts["verifiedReference"] = reference
    profile = task["plan"].get("repairProfile") or next(
        (event["name"] for event in task.get("activityRuns", {}).get("planning", {}).get("events", [])
         if event.get("kind") == "model"), None)
    pending = {"id": note_id, "taskId": task["id"], "attempt": task.get("attempt", 0), "status": "pending",
               "createdAt": now(), "facts": facts, "profile": profile}
    updated = STORE.change(task["owner"], task["id"],
                           lambda row: row.setdefault("failureNotes", {}).setdefault(note_id, pending))
    note = updated["failureNotes"][note_id]
    return note if note["status"] == "pending" else None


def spawn_failure_note(task, note):
    key = note["id"]
    if key not in FAILURE_NOTE_JOBS or FAILURE_NOTE_JOBS[key].done():
        job = asyncio.create_task(generate_failure_note(task, note), name="engineering-note-" + key)
        FAILURE_NOTE_JOBS[key] = job
        job.add_done_callback(lambda done: FAILURE_NOTE_JOBS.pop(key, None)
                              if FAILURE_NOTE_JOBS.get(key) is done else None)


async def generate_failure_note(task, note):
    import agent_backend as app
    facts = note["facts"]
    try:
        explanation = await app.explain_solidworks_failure(facts, note.get("profile"))
    except Exception:
        logger.warning("Could not generate SolidWorks failure explanation for task %s", task["id"], exc_info=True)
        explanation = None
    if not explanation or not explanation.get("text"):
        progress = (f"\n\n已保留前 {facts['completedSteps']} 步，可下载部分模型。"
                    if facts["hasPartialModel"] else "")
        explanation = {"text": f"「{facts['title']}」执行已停止。{facts['error']}{progress}", "model": None}
    public_note = {key: note[key] for key in ("id", "taskId", "attempt", "createdAt")}
    public_note.update(status="ready", hasPartialModel=facts["hasPartialModel"],
                       partialFilename=facts["partialFilename"], **explanation)
    def complete(row):
        notes = row["failureNotes"]
        if notes[note["id"]]["status"] == "pending":
            notes[note["id"]] = public_note

    STORE.change(task["owner"], task["id"], complete)


async def execute_task(task):
    import agent_backend as app
    from agent_workflows import (cad_workflow, modify_cad_workflow, verify_component_resources,
                                 prepare_components, wps_workflow)
    category = 'solidworks' if task['kind'] == 'solidworks_mcp' else task['kind'] if task['kind'] in ('wps', 'solidworks') else 'cad'
    # SolidWorks sessions are serialized on their own desktop instance by service().
    async with QUEUES.get(category, nullcontext()):
        task = STORE.get(task['owner'], task['id'])
        if task['status'] != 'queued':
            return
        plan = task['plan']
        artifact_path = task_artifact(task, app.DATA)
        started = False
        try:
            recovered = await recovered_delivery(task)
            if recovered:
                STORE.state(task, 'completed', result=recovered, error='已有校验完成的成果，可直接下载。')
                return
            if STORE.parameters(task['owner'], task['thread'])['version'] != task['parameterVersion']:
                raise HTTPException(409, '排队期间工程参数已变化，请重新规划。')
            template = plan.get('template')
            if (repair := plan.get("staticRepair")) and repair.get("sourcePath"):
                original = Path(repair["sourcePath"])
                if not original.is_file() or original.is_symlink() or await asyncio.to_thread(digest, original) != repair["digest"]:
                    raise HTTPException(409, "待修复零件版本已改变，请重新核验。")
            if template and (not Path(template['snapshot']).is_file() or digest(template['snapshot']) != template['digest']):
                raise HTTPException(409, '模板快照内容已变化，任务终止。')
            if category == 'cad':
                verify_component_resources(plan.get('componentResources'))
                if plan.get("revisionBase"):
                    await asyncio.to_thread(verify_revision_base, plan["revisionBase"])
            if category != 'wps' and artifact_path.exists():
                raise HTTPException(409, '已有未经完整校验的成果，请先核对。')
            if task['kind'] == 'solidworks_mcp' and (task.get('nextAttempt') == 'recovery' or plan.get("resumeCheckpoint")):
                raise HTTPException(409, '已取消保存点回放，请核对已保存的模型。')
            if category == 'wps' and plan.get("cadReportSource"):
                await asyncio.to_thread(verify_report_source, plan["cadReportSource"])
            if category == 'wps' and not wps_input_unchanged(plan, artifact_path):
                raise HTTPException(409, '文档任务副本已变化，请核对已有文件后重新规划。')
            if not STORE.claim(task):
                return
            started = True

            def update_parallel(key, **values):
                def update(row):
                    row.setdefault("parallelProgress", {}).setdefault(key, {}).update(values)
                STORE.change(task["owner"], task["id"], update)

            def native_progress(stage, checks):
                STORE.state(task, "verifying", acceptanceProgress={"stage": stage, "modelChecks": checks})

            async def phase(status):
                if category == "solidworks" and status == "verifying":
                    native_progress("正在核对保存的模型", [])
                else:
                    STORE.state(task, status)

            if category == "solidworks" and not plan.get("parallelBuild"):
                preview = LivePartPreview(live_mesh_path(artifact_path, "_model"), app.tool,
                                          lambda mesh: update_parallel("_model", preview=mesh))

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
                if template and not profile.get("model_area") and not profile.get("inferred"):
                    from cad_sheet import infer_template_profile
                    profile = {**profile, **infer_template_profile(template)}
                if profile.get("units") not in (None, 0, plan["unitCode"]):
                    raise HTTPException(409, "模板单位与任务不符，请重新规划。")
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
                    if (not task.get("autoExecute") and task.get("confirmedAt")
                            and task.get("confirmedRevision") == task.get("revision")
                            and any(e["status"] == "awaiting_confirmation" for e in task.get("events", []))):
                        result["manualConfirmation"] = task["confirmedAt"]
                    result["requestEvidence"] = assess_request(plan, result)
            elif task['kind'] == 'modify':
                edits = app.CadModification.model_validate({'source': plan['source'], 'edits': plan['edits']}).edits
                result = await modify_cad_workflow(scoped_cad_service, app.tool, app.DATA, Path(plan['sourcePath']), plan['sourceDigest'],
                                                   edits, plan['calls'], app.UNITS, artifact_id=task['id'], phase=phase,
                                                   repair_dimension_layout=plan.get('repairDimensionLayout', False))
            elif task['kind'] == 'solidworks_mcp' and plan.get("parallelBuild"):
                result = await execute_parallel_build(task, artifact_path, app.service, app.tool, phase, update_parallel,
                                                     repair_callback=app.solidworks_repair_callback,
                                                     on_verification=native_progress)
            elif task['kind'] == 'solidworks_mcp':
                trace = SolidWorksTrace(artifact_path.with_suffix(".trace"))
                def on_node(step, status, detail):
                    if status in {"running", "restored"}:
                        trace.step = step
                    def update(row):
                        states = row.setdefault("nodeStates", {})
                        if status == "replanned":
                            row["plan"].update(operations=detail["operations"], taskGraph=detail["taskGraph"])
                        elif status == "repair_draft":
                            row["repairDraft"] = {"node": step, **detail}
                        elif status == "repairing":
                            row["agentRepairCalls"] = row.get("agentRepairCalls", 0) + 1
                        if status == "restored":
                            for op in plan["operations"]:
                                key = op["id"]
                                states.setdefault(key, {}).update(status="completed" if key in detail else "pending")
                        else:
                            node = states.setdefault(step, {})
                            node["status"] = status
                            if status == "running":
                                node["attempts"] = node.get("attempts", 0) + 1
                            if status == "failed" and detail:
                                node.setdefault("firstFailure", detail)
                            if detail:
                                if status == "completed" and isinstance(detail, dict) and detail.get("savedModel"):
                                    row.setdefault("savedModels", {})[step] = detail
                                else:
                                    node["detail"] = detail
                    STORE.change(task["owner"], task["id"], update)

                trace_token = CURRENT_TRACE.set(trace)
                try:
                    result = await execute_sequence(plan, artifact_path, app.service, app.tool, phase, on_node=on_node,
                                                    on_part_preview=preview.snapshot, on_verification=native_progress,
                                                    propose_repair=app.solidworks_repair_callback(plan.get("repairProfile"), trace))
                finally:
                    CURRENT_TRACE.reset(trace_token)
            elif task['kind'] == 'solidworks':
                result = await build_radial_part(app.service, app.tool, artifact_path,
                                                 RadialPart.model_validate(plan['radialPart']), Path(template['snapshot']), phase,
                                                 snapshot=True, on_part_preview=preview.snapshot)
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
            if task["kind"] == "solidworks_mcp":
                require_delivery(plan, result)
            if (category == "solidworks" and not (task["kind"] == "solidworks_mcp" and is_part_batch(plan))
                    and (is_final_delivery_stage(plan) or plan.get("modelingScope"))):
                parameters = plan.get("modelRequirements", {}).get("parameters", ())
                motions = ((plan.get("parallelBuild") or {}).get("assembly") or {}).get("motions")
                if parameters or motions or result.get("assemblyReference"):
                    native_motion = bool(motions and plan.get("motionTask"))
                    requirement_review = bool(parameters) and not native_motion and plan.get("solidworksRequirementReview", True)
                    if motions and not native_motion:
                        result["requirementAcceptance"] = []
                    if requirement_review:
                        result["requirementAcceptance"] = unavailable_acceptance(parameters, "模型已保存，参数验收尚未完成。")
                    if result.get("assemblyReference"):
                        # Commit the versioned 3D delivery before opening any inspection copy.
                        await checkpoint_assembly(task, result, artifact_path)
                    else:
                        STORE.checkpoint(task, result, artifact_path)
                    def report_progress(stage, rows=None):
                        progress = {"stage": stage, "saved": True, "rows": rows,
                                    "modelChecks": result.get("modelChecks", []),
                                    "files": result.get("files", []), "primaryFile": result.get("primaryFile"),
                                    "modelSnapshots": result.get("modelSnapshots", {}),
                                    "snapshotDigest": result.get("snapshotDigest")}
                        if result.get("modelDelivery"):
                            progress["modelDelivery"] = result["modelDelivery"]
                        if result.get("motionStudies"):
                            progress["motionStudies"] = result["motionStudies"]
                        STORE.state(task, "verifying", acceptanceProgress=progress)

                    if native_motion:
                        from solidworks_native_preview import capture_native_preview

                        try:
                            result["nativePreview"] = await capture_native_preview(
                                motions, result, artifact_path.parent, app.service, app.tool, report_progress,
                                workers=WORKERS, preferred=task.get("parallelProgress", {}).get("_assembly", {}).get("worker")
                                or plan.get("motionWorker"))
                        except Exception as exc:
                            logger.warning("Native motion preview unavailable", exc_info=True)
                            result["nativePreview"] = {"runs": [], "error": str(getattr(exc, "detail", exc))[:240]}
                    elif not native_motion and (requirement_review or motions):
                        report_progress("3D 总装已交付，正在核对成品参数" if result.get("modelDelivery") else "正在读取成品参数")
                        result["requirementAcceptance"] = await verify_solidworks_requirements(
                            task, parameters if requirement_review else [], result, artifact_path, app,
                            on_progress=report_progress,
                        )
                    if motions and not native_motion:
                        result["motionAcceptance"] = motion_summary(plan, result)
                    if not native_motion and (requirement_review or motions):
                        report_progress("正在汇总验收报告", result["requirementAcceptance"])
            if plan.get("mechanicalProject"):
                await asyncio.to_thread(verify_receipts, plan, result, digest)
                if not plan.get("motionTask") and "modelRequirements" in plan:
                    result["projectAcceptance"] = acceptance_summary(plan, result)
            STORE.checkpoint(task, result, artifact_path)
            # Delivery is separate from successful execution: recovery never repeats desktop writes.
            with activity("step", "deliver"):
                await deliver(task, result)
        except asyncio.CancelledError:
            task = STORE.get(task['owner'], task['id'])
            manual_stop = task.get('stopRequestedAt')
            try:
                result = await recovered_delivery(task)
            except Exception:
                result = None
            if result:
                STORE.state(task, "completed", result=result, error="停止前成果已完成，可下载。")
                raise
            if snapshot := partial_solidworks_snapshot(task, artifact_path):
                await finish_partial_solidworks(task, snapshot, STOPPED_BY_USER if manual_stop else "执行中断。")
                raise
            STORE.state(task, 'interrupted', error=STOPPED_BY_USER if manual_stop else '服务停止，执行结果待核对；不会自动重复执行。')
            raise
        except Exception as exc:
            await handle_failure(STORE.get(task["owner"], task["id"]), exc, artifact_path, started)


async def recovered_delivery(task):
    result = STORE.recovered_result(task)
    if result and result.get("modelDelivery"):
        await asyncio.to_thread(verify_receipts, task["plan"], result, digest)
    return result


async def checkpoint_assembly(task, result, artifact_path):
    plan = task["plan"]
    require_delivery(plan, result)
    await asyncio.to_thread(verify_receipts, plan, result, digest)
    ref = result["assemblyReference"]
    primary = Path(ref["path"])
    result.update(await asyncio.to_thread(register_saved_output, primary))
    result.update(primaryFile=str(primary), filename=primary.name,
                  modelDelivery={"status":"delivered", "digest":ref["digest"],
                                 "staticOnly":bool((result.get("assemblyPlacement") or {}).get("staticOnly"))})
    if not plan.get("motionTask"):
        if "modelRequirements" in plan:
            result["projectAcceptance"] = acceptance_summary(plan, result)
        if motion := motion_summary(plan, result):
            result["motionAcceptance"] = motion
    STORE.checkpoint(task, result, artifact_path)


async def verify_solidworks_requirements(task, parameters, result, artifact, app, *, on_progress=None):
    plan = task["plan"]
    radial = task["kind"] == "solidworks"
    files = [str(artifact)] if radial else list(result.get("files", ()))
    stage_evidence = list(result.get("featureLocators", ()))
    static_rows = None

    async def retain_static(rows):
        nonlocal static_rows
        await asyncio.to_thread(verify_receipts, plan, result, digest)
        snapshot = {**result, "requirementAcceptance": rows}
        snapshot["projectAcceptance"] = acceptance_summary(plan, snapshot)
        STORE.checkpoint(task, snapshot, artifact)
        static_rows = rows

    previous_id = None if plan.get("parallelBuild") else plan.get("continuationFrom")
    visited = {task["id"]}
    while previous_id and previous_id not in visited:
        visited.add(previous_id)
        try:
            previous = STORE.get(task["owner"], previous_id)
        except HTTPException:
            break
        if previous["thread"] != task["thread"] or previous["kind"] != "solidworks_mcp":
            break
        if previous["status"] == "completed":
            files.extend((previous.get("result") or {}).get("files", ()))
            # Scoped stages compile their own measurement IDs.
            if not plan.get("modelingScope") or previous["plan"].get("modelingScope") == plan["modelingScope"]:
                stage_evidence.extend((previous.get("result") or {}).get("featureLocators", ()))
        previous_id = previous["plan"].get("continuationFrom")

    try:
        @asynccontextmanager
        async def service(name):
            if is_part_batch(plan):
                async with inspection_service(task, name) as client:
                    yield client
            elif plan.get("parallelBuild"):
                async with WORKERS.lease("SolidWorks 成品验收") as worker:
                    async with app.service(name, solidworks_worker=worker) as client:
                        yield client
            else:
                async with app.service(name) as client:
                    yield client

        snapshots = await asyncio.to_thread(load_part_snapshots, artifact, result.get("parts", ()))
        readings = {}
        if (shell_plan := plan.get("shellMeasurementPlan")) and (path := primary_solidworks_file(result.get("files", []))):
            files = [str(path)]
            report = json.loads(artifact.read_text(encoding="utf-8"))
            steps = {row["id"]: row for row in report["steps"]}
            pre_cut = {}
            for station, node in shell_plan.get("preCutCrownNodes", {}).items():
                rays = steps.get(node, {}).get("result", {}).get("rays", [])
                hits = rays[0].get("hits", []) if len(rays) == 1 and rays[0].get("status") == "success" else []
                if hits and hits[0].get("enters"):
                    pre_cut[station] = hits[0]["point_mm"][2]
            try:
                readings = await inspect_shell_parameters(path, shell_plan, service, app.tool, artifact.parent,
                                                         pre_cut_crowns=pre_cut)
            except (HTTPException, OSError, ValueError, TimeoutError):
                logger.warning("SolidWorks shell batch inspection failed for %s", task["id"], exc_info=True)
        manifest = plan.get("parallelBuild")
        if manifest and manifest.get("assembly"):
            placement = result.get("assemblyPlacement") or {}
            motion = plan.get("motionTask") or {}
            manifest = {**manifest, "motionDeferred": motion.get("deferred", {}),
                        "selectedAssembly": bool(motion.get("selectedAssembly")),
                        "assembly": {**manifest["assembly"],
                "plannedOrigins": placement.get("origins", []), "staticOnly": placement.get("staticOnly", False),
                "driveMates": placement.get("driveMates"),
                "unavailableMotionTools": result.get("unavailableMotionTools", [])}}
        return await accept_required_parameters(
            parameters, files, service, app.tool,
            inventory_folder=artifact.parent, profile=plan.get("repairProfile"),
            radial_result=result if radial else None, radial_path=artifact.resolve() if radial else None,
            aliases={str(Path(row["path"]).resolve()): row["id"] for row in result.get("parts", ())},
            parameter_readings=readings, stage_evidence=stage_evidence,
            part_snapshots=snapshots, native_checks=result.get("modelChecks", ()),
            manifest=manifest,
            motion_runs=result.setdefault("motionStudies", []) if (
                (plan.get("parallelBuild") or {}).get("assembly") or {}).get("motions") else None,
            evidence_path=artifact.with_suffix(".evidence.json"), on_progress=on_progress,
            on_static_complete=retain_static if result.get("modelDelivery") else None,
            conditions=plan.get("modelRequirements", {}).get("conditions", ()),
        )
    except Exception:
        logger.warning("SolidWorks parameter verification failed for task %s", task["id"], exc_info=True)
        rows = static_rows if static_rows is not None else unavailable_acceptance(parameters, "验收过程未取得可核对的结果。")
        if ((plan.get("parallelBuild") or {}).get("assembly") or {}).get("motions"):
            rows.append({"parameter":"机构运动检查", "specification":"按计划逐姿态实测", "frame":"motion",
                                          "status":"missing","passed":None,
                         "detail":"运动取证中断，尚未形成完整的姿态验收报告。"})
        return rows


def wps_input_unchanged(plan, path):
    if "reportRows" in plan or "documentSections" in plan:
        return not path.exists()
    return path.is_file() and digest(path) == plan["documentDigest"]


def partial_solidworks_snapshot(task, artifact):
    if task['kind'] != 'solidworks_mcp' or task['plan'].get('parallelBuild'):
        return None
    try:
        plan = task['plan']
        reference = resume_manifest(artifact) or plan.get('resumeCheckpoint')
        if reference:
            return read_resume(reference, plan['operations'])
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        return None
    return None


def partial_solidworks_name(task, snapshot):
    title = artifact_filename(task['plan'].get('outputTitle'), 'SolidWorks', '.sldprt')
    return f"{Path(title).stem[:60]}_部分成果_前{snapshot['completed']}步.sldprt"


def record_solidworks_failure(task, error, *, auto_continue=False, **values):
    def update(row):
        manual_stop = bool(row.get('stopRequestedAt'))
        row.update(status="interrupted" if manual_stop else "failed", error=error, retryable=False, **values)
        if auto_continue and not manual_stop:
            row["continuation"] = {"status": "planning"}
            record_continuation_note(row, "planning", f"{error}\n\n正在修复。对话模型会根据执行记录和已保存的模型重新生成续建任务单。")
    STORE.change(task["owner"], task["id"], update)


async def finish_partial_solidworks(task, snapshot, error, *, auto_continue=False):
    import agent_backend as app
    model = snapshot['model']
    filename = partial_solidworks_name(task, snapshot)
    progress = {key: snapshot[key] for key in ('completed', 'lastStep')}
    previous = task.get('partialResult') or {}
    reusable = False
    if previous.get('snapshotDigest') == model['digest'] and previous.get('savedPath'):
        try:
            reusable = await asyncio.to_thread(digest, Path(previous['savedPath'])) == model['digest']
        except OSError:
            pass
    if reusable:
        delivery = {key: previous[key] for key in ('savedPath', 'outputReceipt') if key in previous}
    else:
        try:
            with activity("step", "_deliver_partial"):
                folder = task['plan'].get('outputFolder')
                delivery = await app.publish_output(Path(model['path']),
                                                    str(Path(folder) / INTERMEDIATE_FOLDER) if folder else None, filename)
        except Exception:
            logger.warning("Could not publish partial SolidWorks artifact for task %s", task['id'], exc_info=True)
            delivery = {"saveError": "工作区自动保存失败，部分模型仍可下载。"}
    partial = {**progress, **delivery, "filename": filename, "snapshotDigest": model['digest']}
    message = f"{error} 已保留前 {progress['completed']} 步的部分模型，可下载。"
    record_solidworks_failure(task, message, auto_continue=auto_continue, progressCheckpoint=progress, partialResult=partial)


async def handle_failure(task, exc, artifact_path, started):
    from cad_create_workflow import DrawingCreationUncertain
    try:
        recovered = await recovered_delivery(task)
        if recovered:
            message = ("3D 总装已交付，后续验收中断，可直接复测。" if recovered.get("modelDelivery")
                       else "执行已完成，交付目录写入失败，可从任务成果下载。")
            STORE.state(task, 'completed', result=recovered, error=message)
            return
        artifact_unchanged = (
            wps_input_unchanged(task['plan'], artifact_path) if task['kind'] == 'wps' else not artifact_path.exists()
        )
    except (OSError, HTTPException, ValueError, KeyError):
        artifact_unchanged = False
    error = exc.detail if isinstance(exc, HTTPException) else '执行失败，请检查桌面程序及日志。'
    if task["plan"].get("mechanicalProject"):
        snapshot = STORE.get(task["owner"], task["id"])
        partial = await asyncio.to_thread(blocked_project, snapshot, artifact_path)
        def block(row):
            row["projectBlock"] = partial
            row["error"] = row["projectBlock"]["detail"] or str(error)
            row["status"] = "interrupted" if row.get("stopRequestedAt") else "failed"
            row["retryable"] = False
        STORE.change(task["owner"], task["id"], block)
        return
    auto_continue = (started and task['kind'] == 'solidworks_mcp' and not task['plan'].get('parallelBuild')
                     and task['plan'].get('autonomous')
                     and task['plan'].get('continuationDepth', 0) < MAX_SOLIDWORKS_CONTINUATIONS)
    if started and task['kind'] == 'solidworks_mcp' and task['plan'].get('continuationDepth', 0) >= MAX_SOLIDWORKS_CONTINUATIONS:
        error = f"{error} 已达到三次自动续建上限。"
    if started and (snapshot := partial_solidworks_snapshot(task, artifact_path)):
        await finish_partial_solidworks(task, snapshot, error, auto_continue=auto_continue)
        return
    if auto_continue:
        record_solidworks_failure(task, error, auto_continue=True)
        return
    retryable = (task['kind'] != 'solidworks_mcp' and not task["plan"].get("projectComponents")
                 and started and artifact_unchanged) and (not isinstance(exc, HTTPException) or exc.status_code >= 500)
    if (retryable and not isinstance(exc, DrawingCreationUncertain)
            and not task.get('autoRetried') and task.get('nextAttempt') != 'manual'):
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
    check = {"modelCheck": {"status": "running"}} if task.get("checkAfterDelivery") or plan.get("modelCheckRequest") else {}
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
        primary = primary_solidworks_file(result.get("files", []))
        if primary:
            delivery = {} if result.get("modelDelivery") else await asyncio.to_thread(register_saved_output, primary)
            result = {**result, **delivery, "primaryFile": str(primary), "filename": primary.name}
        else:
            result = {**result, "filename": "SolidWorks 执行报告.json"}
        if result.pop("deferredPartReview", None) or deferred_requirements(task):
            check["backgroundReview"] = "running"
        STORE.state(task, "completed", result=result, error=None, **check)
        return
    elif task['kind'] == 'solidworks':
        filename = artifact_filename(plan.get('outputTitle'), '零件-' + task['id'], '.sldprt')
    else:
        filename = artifact_filename(drawing_title_for_delivery(plan.get('outputTitle')),
                                     ('修改图纸-' if task['kind'] == 'modify' else '图纸-') + task['id'], '.dwg')
    delivery = await app.publish_output(path, delivery_directory(plan.get('outputFolder'), filename), filename)
    saved_path = delivery.get('savedPath')
    if task["kind"] in ("create", "modify") and saved_path and Path(saved_path).is_file():
        try:
            with activity("step", "open_output"):
                await open_published_geometry(task["kind"], saved_path, app.service, app.tool)
        except Exception:
            logger.warning("Could not open published CAD artifact for task %s", task["id"], exc_info=True)
            delivery["desktopOpenWarning"] = "文件已保存到工作区。桌面软件自动打开失败，可手动打开该文件。"
        else:
            delivery["desktopOpened"] = True
    def complete(row):
        row.update(status="completed", result={**result, **delivery, "filename": Path(saved_path).name if saved_path else filename},
                   error=None, **check)
    STORE.change(task["owner"], task["id"], complete)


def stop_inspection(row):
    row.pop("backgroundReview", None)
    if row.get("modelCheck", {}).get("status") == "running":
        row["modelCheck"] = {"status": "stopped"}


async def recover():
    import agent_backend as app
    for task in STORE.running_checks():
        if task['id'] not in CHECK_JOBS:
            STORE.change(task['owner'], task['id'], stop_inspection)
    for task in STORE.all_unfinished():
        if (job := JOBS.get(task['id'])) is not None and not job.done():
            continue
        try:
            result = await recovered_delivery(task)
            if result:
                # Return the existing artifact. Do not republish a file with an uncertain delivery status.
                STORE.state(task, 'completed', result=result, error='服务恢复：已核对现有成果，可下载；未重复执行。')
            elif task['status'] == 'queued':
                continue
            elif snapshot := partial_solidworks_snapshot(task, task_artifact(task, app.DATA)):
                await finish_partial_solidworks(task, snapshot, "上次执行中断。")
            else:
                STORE.state(task, 'interrupted', error='上次执行中断，尚无完整校验记录，请核对已有文件后重新规划。')
        except Exception:
            STORE.state(task, 'interrupted', error='恢复校验失败，请检查现有成果，系统未自动重试。')
        if note := remember_failure_note(STORE.get(task['owner'], task['id'])):
            spawn_failure_note(task, note)
    for task in STORE.all_unfinished():
        spawn(task)
    for task in STORE.completed_solidworks_stages_to_advance():
        record_solidworks_completion(task)
    for task in STORE.pending_solidworks_continuations():
        spawn_solidworks_continuation(task)
    for task in STORE.pending_failure_notes():
        for note in task["failureNotes"].values():
            if note["status"] == "pending":
                spawn_failure_note(task, note)


def present_solidworks_delivery(task):
    if task["kind"] != "solidworks_mcp" or task["status"] != "completed":
        return
    result = task.get("result") or {}
    if primary := primary_solidworks_file(result.get("files", [])):
        if result.get("savedPath") != str(primary):
            result.pop("outputReceipt", None)
        result.update(primaryFile=str(primary), filename=primary.name, savedPath=str(primary))


def stop_thread(owner, thread):
    now_stopping = []
    jobs = set(CHAT_JOBS.get((str(owner), thread), ()))
    for task in STORE.stoppable_in_thread(owner, thread):
        key = task['id']
        worker = JOBS.get(key)

        def mark(row):
            stop_inspection(row)
            if row['status'] != 'completed':
                row.setdefault('stopRequestedAt', now())
            if row['status'] == 'queued' or (row['status'] in {'executing', 'verifying'} and (not worker or worker.done())):
                row.update(status='interrupted', error=STOPPED_BY_USER, retryable=False)
            if (row.get('continuation') or {}).get('status') == 'planning':
                row['continuation'] = {**row['continuation'], 'status': 'stopped'}
            for note in row.get('failureNotes', {}).values():
                if note['status'] == 'pending':
                    note['status'] = 'stopped'

        STORE.change(owner, key, mark)
        now_stopping.append(key)
        jobs.update(job for job in (worker if task['status'] != 'completed' else None, CHECK_JOBS.get(key), CONTINUATION_JOBS.get(key)) if job)
        for note_id, note in task.get('failureNotes', {}).items():
            if note['status'] == 'pending' and (job := FAILURE_NOTE_JOBS.get(note_id)):
                jobs.add(job)
    for job in jobs:
        if not job.done() and not job.cancelling():
            job.cancel()
    return {'stopped': now_stopping}


async def prepare_dependent_motion(task, body):
    import agent_backend as app
    from agent_models import REQUEST_MODEL, REQUEST_REASONING_EFFORT
    from chat_workflows import add_motion_drawing
    from solidworks_motion_task import MotionInputNeeded, plan_selected_motion

    pending = task["plan"].get("pendingMotion")
    if not pending or task["status"] != "awaiting_confirmation" or task["revision"] != body.revision:
        raise HTTPException(409, "运动任务单已更新，请刷新后核对。")
    dependency = task["plan"]["dependsOn"]
    source = STORE.get(task["owner"], dependency)
    if source["thread"] != task["thread"] or source["status"] != "completed":
        raise HTTPException(409, "前置总装任务完成后才能生成运动任务单。")
    params = STORE.parameters(task["owner"], task["thread"])
    if not all(row["parameterVersion"] == params["version"] and row["parameters"] == params["rows"]
               for row in (source, task)):
        raise HTTPException(409, "工程参数已更新，请基于对应版本的总装重新规划。")
    result = source.get("result") or {}
    reference = result.get("assemblyReference") or {}
    files = set(path for path in result.get("files", ()) if Path(path).suffix.casefold() == ".sldasm")
    if reference.get("path"):
        files &= {reference["path"]}
    if len(files) != 1 or not source["plan"].get("outputFolder"):
        raise HTTPException(422, "前置任务没有唯一的已交付总装，请引用要添加运动的 SLDASM 文件重新发起。")
    path = Path(files.pop()).resolve()
    root = Path(source["plan"]["outputFolder"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(409, "找不到前置任务交付的总装。")
    if reference.get("digest") and await asyncio.to_thread(digest, path) != reference["digest"]:
        raise HTTPException(409, "前置总装与交付版本不一致，请核对后重新规划。")
    note = body.motion_note.strip() or pending["note"]
    model = REQUEST_MODEL.set(REQUEST_MODEL.get() or pending.get("modelProfile"))
    effort = REQUEST_REASONING_EFFORT.set(pending.get("reasoningEffort"))
    question = ""
    try:
        conversation = body.motion_conversation or task["plan"].get("planningConversation", ())
        context_request = app.ChatRequest(
            user_id=task["owner"], thread_id=task["thread"],
            messages=conversation or [{"role": "user", "content": note}],
            workspace_path=body.motion_workspace_path or task["plan"].get("planningWorkspacePath") or task["plan"].get("outputFolder"),
            project_path=task["plan"].get("planningProjectPath"),
        )
        planning_context = {"planningConversation": conversation,
                            "planningWorkspacePath": context_request.workspace_path,
                            "planningProjectPath": context_request.project_path,
                            "planningDocuments": await app.chat_documents(context_request, conversation)}
        with task_activity(task, "基于已交付的总装规划运动"):
            plan = await plan_selected_motion(path, root, params, note, pending.get("question", ""),
                                              app.service, app.tool, source_id=source["id"],
                                              expected_digest=reference.get("digest"),
                                              planning_context=planning_context)
        if spec := task["plan"].get("modelCheckRequest"):
            plan["modelCheckRequest"] = {**spec, "request": note, "sources": [*spec["sources"], ["运动说明", note]]}
        if pending["drawing"]:
            add_motion_drawing(plan, params, pending["bom"])
    except MotionInputNeeded as exc:
        question = exc.detail
        plan = {**task["plan"], "pendingMotion": {**pending, "note": note, "question": question}}
    finally:
        REQUEST_REASONING_EFFORT.reset(effort)
        REQUEST_MODEL.reset(model)

    def replace_pending(row):
        current_source = STORE.get(row["owner"], dependency)
        if (row["status"] != "awaiting_confirmation" or row["revision"] != body.revision
                or current_source["status"] != "completed" or current_source["revision"] != source["revision"]
                or (current_source.get("result") or {}) != result
                or STORE.parameters(row["owner"], row["thread"]) != params):
            raise HTTPException(409, "规划期间任务或参数版本已变化，请刷新后重试。")
        project = plan.get("mechanicalProject")
        if project:
            project["id"] = row["id"]
        row.update(plan={**plan, "dependsOn": dependency,
                         "solidworksRequirementReview": False}, revision=row["revision"] + 1)

    return STORE.change(task["owner"], task["id"], replace_pending)


async def request(body: TaskRequest):
    if body.action == 'stop_thread':
        return stop_thread(body.user_id, body.thread_id)
    if body.action == 'parameters':
        return STORE.parameters(body.user_id, body.thread_id)
    if body.action == 'save_parameters':
        names = [row.name for row in body.rows]
        if len(names) != len(set(names)):
            raise HTTPException(422, '参数名称不能重复。')
        return STORE.save_parameters(body.user_id, body.thread_id, body.version, [row.model_dump() for row in body.rows])
    if body.action == 'list':
        import agent_backend as app

        tasks = STORE.list(body.user_id, body.thread_id)
        notes = []
        for task in tasks:
            # Resolve legacy evidence for display without rewriting the archived result or review receipt.
            if task["kind"] == "create" and task["status"] == "completed":
                result = task.get("result") or {}
                if evidence := result.get("requestEvidence"):
                    task["result"] = {**result, "requestEvidence": link_delivery_records(task["plan"], result, evidence)}
            present_solidworks_delivery(task)
            present_live_preview_times(task, app.DATA)
            task['dependencyPending'] = STORE.is_dependency_pending(task)
            if task["kind"] in {"solidworks", "solidworks_mcp"}:
                task["plan"].pop("modelCheckRequest", None)
                task["solidworksRetryTargets"] = retry_targets(task)
            failure_notes = task.pop("failureNotes", {})
            task["failureNoteInChat"] = not task.get('stopRequestedAt') and (
                bool(task.get("continuation")) or current_failure_note_id(task) in failure_notes)
            for note in failure_notes.values():
                if note['status'] == 'stopped':
                    continue
                public = {key: value for key, value in note.items() if key not in {"facts", "profile"}}
                if (note["id"] == current_failure_note_id(task) and note["status"] == "ready"
                        and (progress := delivery_progress_text(task["plan"], "failed"))):
                    public["text"] = "\n\n".join(filter(None, [public.get("text"), progress]))
                notes.append(public)
            for note in task.pop("progressNotes", {}).values():
                if (note["id"].endswith(":continuation:queued")
                        or (note["id"].endswith(":continuation:planning")
                            and note["text"].startswith("正在自动规划第 "))):
                    continue
                if (task["kind"] == "solidworks_mcp" and task["status"] == "completed"
                        and note["id"] == f"{task['id']}:{task['revision']}:complete"):
                    note = {**note, "text": solidworks_completion_text(task)}
                notes.append(note)
        return {'tasks': tasks, 'parameters': STORE.parameters(body.user_id, body.thread_id),
                'conversationNotes': sorted(notes, key=lambda note: note["createdAt"])}
    task = STORE.get(body.user_id, body.task_id)
    if task['thread'] != body.thread_id:
        raise HTTPException(404, '该任务不属于当前对话。')
    if body.action in ('acknowledge_cad', 'reopen_cad'):
        def record_review(row):
            result = row.get('result') or {}
            if (row['kind'] not in ('create', 'modify') or row['status'] != 'completed'
                    or not result.get('cadId') or not result.get('verified') or result.get('saveError')):
                raise HTTPException(409, '仅可复核已保存并回读的二维图纸。')
            if row['revision'] != body.revision or row['updatedAt'] != body.review_snapshot:
                raise HTTPException(409, '验收记录已更新，请刷新后重新核对。')
            # Acknowledgement belongs to this delivered version. Keep machine evidence immutable.
            if body.action == 'reopen_cad':
                row.pop('cadReviewReceipt', None)
            else:
                row['cadReviewReceipt'] = dict(at=now(), revision=row['revision'], cadId=result['cadId'])

        STORE.change(body.user_id, body.task_id, record_review)
        return {'ok': True}
    if body.action in ('cad_plot', 'cad_review'):
        from cad_visual_review import visual_action
        return await visual_action(STORE, task, body)
    if body.action == 'get':
        present_solidworks_delivery(task)
        if source := task['plan'].get('cadReportSource'):
            with STORE.connect() as db:
                task['reportOutdated'] = source['taskId'] in STORE.revision_parents(db, task['owner'], task['thread'])
        return task
    if body.action == "repair_static":
        from solidworks_static_repair import part_repair_order, static_repair_plan
        if task["revision"] != body.revision:
            raise HTTPException(409, "任务版本已改变，请刷新后重试。")
        if task.get("staticRepairChild"):
            return STORE.get(body.user_id, task["staticRepairChild"])
        params = STORE.parameters(body.user_id, body.thread_id)
        if task["plan"].get("parallelBuild"):
            plan = await asyncio.to_thread(static_repair_plan, task, params, digest)
        else:
            import agent_backend as app
            order = part_repair_order(task, params)
            models = await asyncio.to_thread(continuation_models, task)
            result = task["result"]
            delivered = {Path(file).resolve() for file in result.get("files", []) if file.lower().endswith(".sldprt")}
            models = [m for m in models if Path(m["path"]) in delivered]
            if len(models) != 1:
                raise HTTPException(409, "未找到已交付零件，请先核对保存路径和版本。")
            path = Path(models[0]["path"])
            checksum = await asyncio.to_thread(digest, path)
            if result.get("modelSnapshots", {}).get(str(path), checksum) != checksum:
                raise HTTPException(409, "零件与验收版本不一致，请先核验。")
            order.update(sourcePath=str(path), digest=checksum)
            plan, reason = await app.replan_solidworks_task(task, models, repair_order=order)
            if not plan:
                raise HTTPException(422, reason or "未能生成可执行的零件修复工单。")
        if STORE.parameters(body.user_id, body.thread_id) != params:
            raise HTTPException(409, "修复规划期间参数已更新，请重新核对。")
        key = f"solidworks:repair:{task['id']}:{body.revision}"
        return STORE.create_batch(body.user_id, body.thread_id, [(key, "solidworks_mcp", plan, None)], params)[0]
    if body.action in {"resume_project", "inspect_project"}:
        if (task["kind"] != "solidworks_mcp" or not (task["plan"].get("parallelBuild") or {}).get("assembly")
                or task["revision"] != body.revision):
            raise HTTPException(409, "当前任务不支持此工程操作，请刷新任务单。")
        params = STORE.parameters(body.user_id, body.thread_id)
        mode = "inspect" if body.action == "inspect_project" else "resume"
        plan = await asyncio.to_thread(recovery_plan, task, params, mode, digest)
        return STORE.create_batch(body.user_id, body.thread_id,
                                  [(f"solidworks:{mode}:{task['id']}:{body.revision}", "solidworks_mcp", plan, None)],
                                  params)[0]
    if body.action == "prepare_motion":
        return await prepare_dependent_motion(task, body)
    if body.action == 'confirm':
        task = STORE.confirm(body.user_id, body.task_id, body.revision)
        if task['status'] == 'queued':
            spawn(task)
        return task
    if body.action == 'retry':
        if task["kind"] in {"solidworks", "solidworks_mcp"}:
            worker = JOBS.get(task["id"])
            planning = CONTINUATION_JOBS.get(task["id"])
            if ((planning and not planning.done()) or
                    (worker and not worker.done() and task["status"] != "executing")):
                raise HTTPException(409, "当前任务仍在收尾，请稍后重试。")
            task = STORE.begin_solidworks_retry(task, body.revision, body.version, body.retry_unit, body.retry_generation)
            # A failed part can be selected while its siblings are running. run()
            # will start the continuation once their final receipts are available.
            if task["status"] != "executing":
                spawn_solidworks_continuation(task)
            return {key: value for key, value in task.items() if key not in {"failureNotes", "progressNotes"}}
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
    if body.action == "motion_model":
        from solidworks_live_preview import finished_mesh
        key = body.preview_part
        receipt = task.get("acceptanceProgress") if task["status"] == "verifying" else task.get("result")
        native = (receipt or {}).get("nativePreview")
        runs = native.get("runs", []) if native else (receipt or {}).get("motionStudies", [])
        if native and (not native.get("snapshot") or native["snapshot"] != receipt["assemblyReference"]["digest"]):
            raise HTTPException(409, "运动预览与总装版本不一致。")
        geometry = next((g for run in runs
                         if (g := (run.get("geometry") or {}).get(key)) and g.get("snapshot") == body.mesh_version
                         and not run.get("invalidVersion")), None)
        state = task.get("parallelProgress", {}).get(key, {})
        if (task["kind"] != "solidworks_mcp" or not geometry or not geometry.get("configuration")
                or not body.mesh_version or state.get("digest") != body.mesh_version or not state.get("savedPath")):
            raise HTTPException(409, "未找到该版本的运动零件。")
        source = Path(state["savedPath"])
        if (source.is_symlink() or source.suffix.casefold() != ".sldprt"
                or not source.resolve().is_relative_to(Path(task["plan"]["outputFolder"]).resolve())):
            raise HTTPException(409, "运动零件来源异常。")
        path, box = await finished_mesh(task_artifact(task, app.DATA), {"path": str(source), "digest": state["digest"]},
                                        geometry["configuration"], WORKERS, app.service, app.tool, box=geometry.get("box"))
        return FileResponse(path, media_type="model/stl", headers={"Cache-Control": "no-store",
                            "X-SW-Box": json.dumps(box, allow_nan=False, separators=(",", ":"))})
    if body.action == "live_model":
        parts = (task["plan"].get("parallelBuild") or {}).get("parts", ())
        allowed = {part["id"] for part in parts}
        if task["kind"] in {"solidworks", "solidworks_mcp"}:
            if not parts:
                allowed.add("_model")
            elif task["plan"]["parallelBuild"].get("assembly"):
                allowed.add("_assembly")
        if not body.preview_part or body.preview_part not in allowed:
            raise HTTPException(404, "找不到该任务中的零件。")
        if body.mesh_version and task.get("parallelProgress", {}).get(body.preview_part, {}).get("digest") != body.mesh_version:
            raise HTTPException(409, "静态网格的零件版本不匹配。")
        path = live_mesh_path(task_artifact(task, app.DATA), body.preview_part)
        if (path.is_symlink() or path.parent.is_symlink() or not path.is_file()
                or not 84 < path.stat().st_size <= MAX_LIVE_MESH_BYTES):
            raise HTTPException(404, "该零件还没有可查看的建模快照。")
        return FileResponse(path, media_type="model/stl", headers={"Cache-Control": "no-store"})
    result = task.get('result') or {}
    preview = body.action == 'preview'
    model_snapshot = body.action == "model_snapshot"
    if model_snapshot and task["kind"] not in {"solidworks", "solidworks_mcp"}:
        raise HTTPException(404, "此成果没有三维模型快照。")

    async def snapshot_response(artifact, model, checksum):
        image = model_snapshot_path(artifact, checksum)
        if (not has_model_snapshot(image) or model is None or model.is_symlink() or not model.is_file()
                or await asyncio.to_thread(digest, model) != checksum):
            raise HTTPException(404, "该版本没有可查看的模型快照。")
        return FileResponse(image, media_type="image/png", filename="model.png", content_disposition_type="inline")

    if body.action in {"verification", "verification_preview"}:
        saved = (task.get("verificationFailure") or {}).get("savedModel")
        path = Path(saved["path"]) if saved else None
        if path is None or not path.is_file() or digest(path) != saved["digest"]:
            raise HTTPException(404, "找不到已校验保存的验收副本。")
        if body.action == "verification_preview":
            from file_preview import render_preview
            return await render_preview(path, app.service, app.tool)
        return FileResponse(path, filename=path.name, media_type="application/octet-stream")
    if body.action == 'partial':
        if task['status'] not in {'failed', 'interrupted', 'superseded'}:
            raise HTTPException(409, '当前任务没有可下载的部分模型。')
        snapshot = partial_solidworks_snapshot(task, task_artifact(task, app.DATA))
        if not snapshot:
            raise HTTPException(409, '部分模型的保存点不可用或已变化。')
        return FileResponse(Path(snapshot['model']['path']), filename=partial_solidworks_name(task, snapshot),
                            media_type="application/octet-stream")
    if preview and task['kind'] == 'modify':
        path = Path(task['plan']['sourcePath'])
        if digest(path) != task['plan']['sourceDigest']:
            raise HTTPException(409, '来源已变化，请重新核对。')
    elif (task['status'] == 'completed' or
          (task['status'] == 'verifying' and task["kind"] in {"solidworks", "solidworks_mcp"}
           and (task.get("acceptanceProgress") or {}).get("saved")
           and (preview or model_snapshot or (task.get("acceptanceProgress") or {}).get("modelDelivery")))):
        verified_result = await recovered_delivery(task)
        if verified_result is None:
            raise HTTPException(409, '成果缺少完整校验记录，请先核对。')
        path = task_artifact(task, app.DATA)
        if task["kind"] == "solidworks_mcp":
            files = verified_result.get("files", [])
            if body.action == "report":
                return FileResponse(path, filename="SolidWorks 执行报告.json", media_type="application/json")
            if body.preview_model is not None:
                if body.preview_model >= len(files):
                    raise HTTPException(404, "找不到该项成果。")
                model = Path(files[body.preview_model])
            else:
                model = primary_solidworks_file(files)
            if model_snapshot:
                checksum = verified_result.get("modelSnapshots", {}).get(str(model))
                if not checksum and is_part_batch(task["plan"]):
                    checksum = verified_result.get("modelVersions", {}).get(str(model))
                return await snapshot_response(path, model, checksum)
            if model and preview:
                from file_preview import render_preview
                return await render_preview(model, app.service, app.tool, body.preview_page or 0)
            if model:
                if model.is_symlink() or not model.is_file():
                    raise HTTPException(404, "成果文件已移动或不存在。")
                return FileResponse(model, filename=model.name, media_type="application/octet-stream")
            if preview:
                raise HTTPException(415, "本次任务没有可预览的成果文件。")
            return FileResponse(path, filename="SolidWorks 执行报告.json", media_type="application/json")
        if model_snapshot:
            return await snapshot_response(path, path, verified_result.get("snapshotDigest"))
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
