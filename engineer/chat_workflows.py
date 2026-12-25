"""Route chat operations to their existing planners and bind selected motion inputs."""

import asyncio
import json
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from starlette.exceptions import HTTPException

from agent_activity import activity
from agent_models import DEFAULT_MODEL, REQUEST_MODEL, REQUEST_REASONING_EFFORT, reasoning_efforts
from agent_react import TEXT_STREAM
from engineering_tasks import digest
from solidworks_model_check import CAPABILITIES, VERDICTS, check_request, run_model_check
from solidworks_project import project_source, recovery_plan
from solidworks_requirement_plan import conversation_references, request_text
from workflow_routing import JOINT_FAMILY, ROUTING_PROMPT, WorkflowRouting, validate_steps
from workspace_search import find_workspace_files


MOTION_QUESTION = "运动任务还需要确认。"
SPECIAL = {"motion_selected", "motion_retest", "cad_inspect", "cad_review", "solidworks_inspect", "solidworks_resume",
           "solidworks_retest", "wps_template"}


async def plan_steps(dependencies, plan):
    """Run independent planners concurrently and return results in request order."""
    jobs = []

    async def run(index, after):
        if after is not None:
            await jobs[after]
        return await plan(index)

    try:
        for index, after in enumerate(dependencies):
            jobs.append(asyncio.create_task(run(index, after)))
        return await asyncio.gather(*jobs)
    except BaseException:
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        raise


def _question(text):
    return {"text": text, "sources": []}


def _references(message, suffixes):
    return list(dict.fromkeys(row["path"] for row in conversation_references([message.model_dump()])
                              if isinstance(row.get("path"), str) and Path(row["path"]).suffix.casefold() in suffixes))


async def _motion_context(app, body):
    history = app.planning_conversation(body.messages)
    documents = await app.chat_documents(body, history)
    files = {row["path"]: row for row in (body.workspace or {}).get("files", ())}
    files.update((row["path"], row) for row in documents)
    return {"planningConversation": history, "planningDocuments": list(files.values()),
            "planningWorkspacePath": body.workspace_path, "planningProjectPath": body.project_path}


async def _check_context(app, body, request, params, *, motion_only=False, context=None):
    context = context or await _motion_context(app, body)
    refs = [(d["path"], d.get("content")) for d in context.get("planningDocuments", ())]
    refs.extend((p.get("source") or "工程参数", f"{p['name']} {p['value']} {p['unit']}") for p in params["rows"])
    refs.append(("项目说明", body.project_description))
    return check_request(context["planningConversation"], refs, request, motion_only=motion_only)


def _task_files(tasks, suffixes):
    return [(Path(path), task) for task in tasks if task["status"] == "completed"
            for path in (task.get("result") or {}).get("files", ())
            if Path(path).suffix.casefold() in suffixes]


def _source_file(body, request, references, tasks, suffixes, *, active=None):
    roots = list(dict.fromkeys(Path(root).resolve() for root in (body.workspace_path, body.project_path) if root))
    owned = _task_files(tasks, suffixes)

    def locate(value):
        path = Path(value)
        if path.suffix.casefold() not in suffixes or path.is_symlink():
            return []
        matches = {}
        for root in roots:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                matches[candidate] = (root, None)
        for candidate, task in owned:
            output = Path(task["plan"]["outputFolder"]).resolve()
            if (candidate == path or candidate.name.casefold() == str(path).casefold()) and candidate.is_file():
                candidate = candidate.resolve()
                if candidate.is_relative_to(output):
                    root, _ = matches.get(candidate, (output, None))
                    matches[candidate] = (root, task)
        return [(path, root, task) for path, (root, task) in matches.items()]

    def matches(values):
        return {row[0]: row for value in values for row in locate(value)}

    query = request.replace("\\", "/").casefold()
    mentioned = any(ext in query for ext in suffixes)
    hits = {}
    if mentioned:
        quoted = re.findall(r'[「“`"]([^」”`"\r\n]+)[」”`"]', request)
        indexed = [value for value in (body.workspace or {}).get("filenames", ()) if isinstance(value, str)]
        indexed.extend(str(candidate) for candidate, _ in owned)
        exact = [value for value in [*references, *indexed] if "/" in value.replace("\\", "/")
                 and value.replace("\\", "/").casefold() in query]
        hits = matches([*quoted, *exact])
        if not hits:
            candidates = [value for value in [*references, *indexed] if Path(value).name.casefold() in query]
            if not candidates:
                for root in roots:
                    page = find_workspace_files(root, extensions=suffixes, mentioned_in=query)
                    if page.get("next_offset") is not None:
                        raise HTTPException(422, "有多份同名文件，请引用确切的文件路径。")
                    candidates.extend(str(root / item["path"]) for item in page.get("files", ()))
            hits = matches(candidates)
    if not hits:
        hits = matches(references or ([active] if active and not mentioned else []))
    if len(hits) > 1:
        raise HTTPException(422, "找到多份可能的来源。请只引用本步骤要用的文件。\n" + "\n".join(str(path) for path in hits))
    return next(iter(hits.values()), None)


async def _semantic_steps(app, body, origin, refs, tasks, project, pending):
    request = request_text(origin.content)
    recent = []
    for message in body.messages:
        if message is origin:
            break
        if message.role in {"user", "assistant"}:
            recent.append({"role": message.role, "text": request_text(message.content)[:500]})
    context = {
        "request": request, "selectedFiles": refs, "activeDwg": body.active_dwg, "activeModel": body.active_model,
        "recentMessages": recent[-4:], "hasProject": bool(project),
        "recentTasks": [{"kind": row["kind"], "status": row["status"], "title": row["plan"].get("outputTitle")}
                        for row in tasks[:5]],
        "pendingRequest": request_text(pending.content) if pending else None,
        "schema": WorkflowRouting.model_json_schema(),
    }
    token = TEXT_STREAM.set(None)
    profile = REQUEST_MODEL.get() or DEFAULT_MODEL
    effort = REQUEST_REASONING_EFFORT.set("low" if isinstance(profile, str) and reasoning_efforts(profile) else None)
    try:
        with activity("step", "识别工程意图"):
            async with asyncio.timeout(20):
                raw = await app.run_react(json.dumps(context, ensure_ascii=False), ROUTING_PROMPT, max_iterations=1)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.removeprefix("```").removeprefix("json").removesuffix("```").strip()
        parsed = WorkflowRouting.model_validate_json(raw)
        if parsed.continue_previous and not pending:
            raise ValueError("没有待补充的请求。")
        source = pending if parsed.continue_previous else origin
        return source, validate_steps(parsed.steps, request_text(source.content))
    except Exception as exc:
        app.logger.debug("Workflow routing unavailable, continuing in chat (%s)", type(exc).__name__)
        return origin, []
    finally:
        REQUEST_REASONING_EFFORT.reset(effort)
        TEXT_STREAM.reset(token)


def _motion_reply(tasks):
    return {"text": "已生成运动任务单。请核对源总装、驱动件、参考件、方向和行程。确认后将在总装副本上创建原生配合。",
            "sources": [], "engineeringTasks": tasks, "engineeringTask": tasks[0]}


async def route_chat(body, origin, audit, *, submitted_steps=None):
    import agent_backend as app
    from solidworks_motion_task import MotionInputNeeded

    if origin is None:
        return await app._plan_chat(body, origin, audit, workflow_action="chat")
    text = request_text(origin.content)
    tasks = app.STORE.list(body.user_id, body.thread_id)
    project = project_source(tasks)
    if project and (root := body.workspace_path) and Path(root).resolve() != Path(project["plan"]["outputFolder"]).resolve():
        project = None
    refs = _references(origin, {".sldasm", ".sldprt", ".docx", ".dwg", ".xlsx"})
    question = ""
    if submitted_steps:
        steps = validate_steps(submitted_steps, text)
    else:
        # A free-form answer is a continuation only when the model links it to a pending form.
        pending = None
        if len(body.messages) >= 3 and body.messages[-1] is origin:
            prompt = body.messages[-2]
            if prompt.role == "assistant" and prompt.content.startswith((MOTION_QUESTION, app.WORKFLOW_CONFIRMATION)):
                pending = app.pending_request(body.messages[:-2])
        source, steps = await _semantic_steps(app, body, origin, refs, tasks, project, pending)
        if source is not origin:
            if source.request_id:
                audit.key = source.request_id
            if body.messages[-2].content.startswith(MOTION_QUESTION):
                question = body.messages[-2].content.removeprefix(MOTION_QUESTION).strip().split("\n\n", 1)[0][:500]
                steps = [step.model_copy(update={"request": step.request + "\n补充要求 " + text})
                         if step.action == "motion_selected" else step for step in steps]
            origin = source
            text = request_text(origin.content)
            refs = list(dict.fromkeys([*refs, *_references(origin, {".sldasm", ".sldprt", ".docx", ".dwg", ".xlsx"})]))
    if not steps:
        return await app._plan_chat(body, origin, audit, workflow_action="chat")
    families = [JOINT_FAMILY.get(step.action) for step in steps]
    if len(steps) > 1 and all(families) and len(set(families)) == len(steps):
        return await app._plan_chat(body, origin, audit, joint_steps=steps)
    if len(steps) == 1 and steps[0].action not in SPECIAL:
        step = steps[0]
        return await app._plan_chat(body, origin, audit, workflow_action=step.action, workflow_step=step)
    params = app.STORE.parameters(body.user_id, body.thread_id)
    outputs = {}
    results = [([], [], []) for _ in steps]

    async def plan_step(index):
        step = steps[index]
        batch, replies, metadata = results[index]
        action, request = step.action, step.request
        prior = outputs.get(step.after)
        key = f"flow:{audit.key}:{index}"
        if step.after is not None and prior is None:
            replies.append(_question(f"前置步骤尚未生成任务单，暂缓「{request}」。"))
            return
        if prior and action == "solidworks_inspect" and prior[1] in ("solidworks", "solidworks_mcp"):
            plan = prior[2]
            check = await _check_context(app, body, request, params,
                                         motion_only=bool(plan.get("motionTask") or plan.get("pendingMotion")))
            if original := plan.get("modelCheckRequest"):
                check["stage"] = original.get("stage")
                check["sources"].extend(pair for pair in original["sources"] if pair not in check["sources"])
            plan["modelCheckRequest"] = check
            plan["solidworksRequirementReview"] = True
            outputs[index] = prior
            return
        if prior and action in {"workspace_write", "workspace", "research", "chat", "cad_inspect",
                                "cad_review", "solidworks_inspect", "solidworks_batch_read"}:
            # Immediate tools cannot consume a draft as if its files already existed.
            replies.append(_question(f"「{request}」需要等待前置任务实际完成，请在完成后再发起。"))
            return
        if action == "motion_selected":
            note = request
            if len(note) > 2000:
                replies.append(_question("请将运动工况说明缩短到 2000 字以内，并保留驱动件、基准、方向、初态和范围。"))
                return
            drawing = next((item for item in steps if item.action == "solidworks_drawing" and item.after == index), None)
            subsequent_drawing = drawing is not None
            bom = bool(drawing and drawing.include_bom)
            # Only defer file selection for an assembly explicitly requested in this batch.
            if (prior and steps[step.after].action == "solidworks_assembly"
                    and ".sldasm" not in request.lower() and not any(p.lower().endswith(".sldasm") for p in refs)):
                source_plan = prior[2]
                if not ((source_plan.get("parallelBuild") or {}).get("assembly")
                        or any(name.lower().endswith(".sldasm") for name in source_plan.get("outputNames", ()))):
                    replies.append(_question("前置任务未交付装配体。添加运动需要先规划总装，或引用已有的 .SLDASM 文件。"))
                    return
                planning_context = await _motion_context(app, body)
                payload = {"outputTitle": "基于前置总装规划运动", "pendingMotion": {"note": note, "drawing": subsequent_drawing,
                            "bom": bom, "modelProfile": REQUEST_MODEL.get() if isinstance(REQUEST_MODEL.get(), str) else None,
                            "reasoningEffort": REQUEST_REASONING_EFFORT.get()},
                           **planning_context, "solidworksRequirementReview": False}
            else:
                try:
                    payload = await _motion_plan(app, body, request, refs, tasks, params, question)
                except MotionInputNeeded as exc:
                    replies.insert(0, _question(MOTION_QUESTION + "\n\n" + exc.detail))
                    return
                if payload is None:
                    replies.insert(0, _question(MOTION_QUESTION + "\n\n请选择或引用一个已保存的 SolidWorks 总装文件（.SLDASM）。"))
                    return
                if subsequent_drawing:
                    add_motion_drawing(payload, params, bom)
            if body.solidworks_requirement_review:
                payload["modelCheckRequest"] = await _check_context(app, body, request, params, motion_only=True,
                    context=payload if payload.get("planningConversation") else None)
                if isinstance(profile := REQUEST_MODEL.get(), str):
                    payload["repairProfile"] = profile
            entry = (key, "solidworks_mcp", payload, prior[0] if prior else None)
            batch.append(entry)
            outputs[index] = entry
            return
        if action == "solidworks_drawing" and step.after is not None and steps[step.after].action == "motion_selected" and prior:
            outputs[index] = prior
            return
        if action in {"solidworks_resume", "solidworks_retest", "motion_retest"}:
            target = project
            if action == "motion_retest":
                target = next((task for task in tasks if task["plan"].get("motionTask") and task["status"] == "completed"
                               and not task.get("projectSuccessor")), None)
            if not target:
                replies.append(_question("请先选择要续建或复测的 SolidWorks 任务。"))
                return
            mode = "resume" if action == "solidworks_resume" else "inspect"
            payload = await asyncio.to_thread(recovery_plan, target, params, mode, digest)
            if body.solidworks_requirement_review or action in {"solidworks_retest", "motion_retest"}:
                if not payload.get("modelCheckRequest"):
                    payload["modelCheckRequest"] = await _check_context(app, body, request, params,
                                                                         motion_only=bool(payload.get("motionTask")))
            else:
                payload.pop("modelCheckRequest", None)
            entry = (key, "solidworks_mcp", payload, prior[0] if prior else None)
            batch.append(entry)
            outputs[index] = entry
            return
        if action in {"cad_inspect", "cad_review", "solidworks_inspect"}:
            replies.append(await _read_workflow(app, body, action, request, refs, tasks))
            return
        if action == "wps_template":
            template = await asyncio.to_thread(_source_file, body, request, [p for p in refs if p.lower().endswith(".docx")], tasks, {".docx"})
            if not template:
                replies.append(_question("请引用要填充的 DOCX 模板，或在模板库选中模板后编制。"))
                return
            payload = await _template_plan(app, body, template, request, key)
            entry = (key, "wps", payload, prior[0] if prior else None)
            batch.append(entry)
            outputs[index] = entry
            return
        scoped = origin.model_copy(update={"content": request + origin.content[len(request_text(origin.content)):]})
        messages = [scoped if item is origin else item for item in body.messages]
        drafts = []
        step_context = {"original_request": text, "assigned_step": step.model_dump(exclude_defaults=True)}
        if prior:
            step_context["already_planned"] = [{"kind": prior[1], "title": prior[2].get("outputTitle"),
                                                 "outputs": prior[2].get("outputNames", [])}]
        reply = await app._plan_chat(body.model_copy(update={"messages": messages}), scoped, audit,
                                     workflow_action=action, workflow_step=step, drafts=drafts, step_context=step_context)
        metadata.append(reply)
        has_clarification = bool(reply.get("workflowClarification"))
        if has_clarification:
            replies.append(reply)
        keys = {draft_key: f"{key}:{offset}" for offset, (draft_key, _, _, _) in enumerate(drafts)}
        for draft_key, kind, payload, preceding in drafts:
            entry = (keys[draft_key], kind, payload, keys.get(preceding) if preceding else prior[0] if prior else None)
            batch.append(entry)
            outputs[index] = entry
        if not drafts and not has_clarification:
            replies.append(reply)

    # Isolate planner output from the chat stream. Workspace operations can mutate
    # another planner's inputs, so preserve their order relative to other steps.
    stream = TEXT_STREAM.set(None)
    try:
        if any(step.action == "workspace_write" for step in steps):
            for index in range(len(steps)):
                await plan_step(index)
        else:
            await plan_steps([step.after for step in steps], plan_step)
    finally:
        TEXT_STREAM.reset(stream)
    batch = [entry for drafts, _, _ in results for entry in drafts]
    replies = [row for _, responses, _ in results for row in responses]
    metadata = [row for _, _, records in results for row in records]
    if app.STORE.parameters(body.user_id, body.thread_id) != params:
        raise HTTPException(409, "规划期间工程参数已更新，请重新核对。")
    clarification = _merge_clarifications(replies)
    # Avoid publishing a partial batch that could be replayed as a finished request.
    published = app.STORE.create_batch(body.user_id, body.thread_id, batch, params) if batch and not clarification else []
    if len(published) == 1 and published[0]["plan"].get("motionTask") and not replies:
        return _motion_reply(published)
    if len(replies) == 1 and not published:
        return replies[0]
    messages = [item["text"] for item in replies if item.get("text")]
    if published:
        messages.append(f"已准备 {len(published)} 项工程任务。请核对各任务单和执行顺序。")
    result = {"text": "\n\n".join(messages), "workspaceChanged": any(row.get("workspaceChanged") for row in metadata)}
    for key in ("sources", "webSources"):
        sources = []
        for row in metadata:
            for source in row.get(key, ()):
                if source not in sources:
                    sources.append(source)
        result[key] = sources[:8]
    for key in ("webWarning", "contextUsage", "drawingUnit"):
        if value := next((item[key] for item in reversed(metadata) if item.get(key)), None):
            result[key] = value
    if clarification:
        result["workflowClarification"] = clarification
        if not result["text"].startswith(app.WORKFLOW_CONFIRMATION):
            result["text"] = app.WORKFLOW_CONFIRMATION + "\n" + result["text"]
    if published:
        result.update(engineeringTasks=published, engineeringTask=published[0])
    return result


def _merge_clarifications(replies):
    groups = {}
    notices, attachments = [], []
    for reply in replies:
        clarification = reply.get("workflowClarification") or {}
        for group in clarification.get("groups", ()):
            family = group.get("family")
            if not family:
                continue
            existing = groups.setdefault(family, {"family": family, "title": group.get("title", ""),
                                                    "questions": [], "ready": True})
            existing["ready"] = existing["ready"] and bool(group.get("ready"))
            known = {(item.get("label"), item.get("prompt")) for item in existing["questions"]}
            existing["questions"].extend(item for item in group.get("questions", ())
                                          if (item.get("label"), item.get("prompt")) not in known)
        notices.extend(clarification.get("notices", ()))
        attachments.extend(clarification.get("cadAttachmentIds", ()))
    if not groups:
        return None
    merged = {"groups": list(groups.values())}
    if notices:
        merged["notices"] = list(dict.fromkeys(notices))
    if attachments:
        merged["cadAttachmentIds"] = list(dict.fromkeys(attachments))
    return merged


async def _motion_plan(app, body, request, refs, tasks, params, question):
    from solidworks_motion_task import plan_selected_motion

    suffixes = {".sldasm"}
    assemblies = [p for p in refs if p.lower().endswith(".sldasm")]
    selected = await asyncio.to_thread(
        _source_file, body, request, assemblies, tasks, suffixes, active=body.active_model)
    if not selected and not (assemblies or body.active_model or ".sldasm" in request.lower()):
        # A follow-up may refer to a total assembly selected several turns earlier.
        for message in reversed(body.messages):
            if previous := _references(message, suffixes):
                selected = await asyncio.to_thread(_source_file, body, request, previous, tasks, suffixes)
                break
    if selected:
        path, root, task = selected
        planning_context = await _motion_context(app, body)
        return await plan_selected_motion(path, root, params, request, question, app.service, app.tool,
                                          source_id=task["id"] if task else None, planning_context=planning_context)
    return None


def add_motion_drawing(plan, params, bom):
    from solidworks_project import revision

    plan["parallelBuild"]["assembly"].update(drawing=True, include_bom=bom)
    plan["nativeDrawingRequested"] = True
    plan["mechanicalProject"]["revision"] = revision(plan, params)


async def _read_workflow(app, body, action, request, refs, tasks):
    if action == "cad_review":
        return _question("请在已验收图纸的任务卡打开「图面复核」，预览要送审的全图或局部，并选择审图模型。")
    if action == "cad_inspect":
        dwg = [r for r in refs if r.lower().endswith(".dwg")]
        if len(dwg) > 1:
            return _question("请只引用一张要分析的 DWG。")
        source = dwg[0] if dwg else body.active_dwg
        if not source:
            return _question("请先打开或引用要分析的 DWG。")
        result = await app.cad_analysis(app.CadAnalysisRequest(user_id=body.user_id, thread_id=body.thread_id,
            source=source, workspace_path=body.workspace_path or body.project_path))
        report = result["analysis"]
        return _question(f"已分析 {report['sourceName']}。可从图纸画布的「分析图纸」查看或下载 Excel 报告。")
    model = await asyncio.to_thread(_source_file, body, request, [p for p in refs if p.lower().endswith((".sldasm", ".sldprt"))],
                                    tasks, {".sldasm", ".sldprt"}, active=body.active_model)
    if not model:
        return _question("请打开或引用要校核的 SolidWorks 零件或总装。")
    path, _, source = model
    spec = await _check_context(app, body, request, app.STORE.parameters(body.user_id, body.thread_id))
    evidence = (source or {}).get("result") or {}
    files = [path]
    if path.suffix.lower() == ".sldasm":
        files.extend(p["path"] for p in evidence.get("parts", ()))
    try:
        with activity("step", "模型校核智能体 · 只读核对成品参数"):
            result = await run_model_check(spec, files, app.service, app.tool, evidence=evidence)
    except Exception:
        return _question("模型校核未完成，请核对需求资料和模型文件后重试。")
    if not result["rows"]:
        return _question(f"{path.name} 未找到明确的对照规格。请给出目标参数或引用需求文件。")
    lines = [f"**模型校核 · {path.name}**", " · ".join(f"{VERDICTS[k]} {v}" for k, v in result["counts"].items() if v)]
    for kind, label in CAPABILITIES.items():
        group = [r for r in result["rows"] if r["capability"] == kind]
        if group:
            lines.append(f"\n**{label}**")
        for row in group:
            actual = "、".join(f"{c['actual']} {c.get('unit', '')}" for c in row.get('checks', ()) if c.get('actual') is not None)
            detail = row.get('detail') or next((c['detail'] for c in row.get('checks', ()) if c.get('detail')), '')
            lines.append("- " + " · ".join(filter(None, [VERDICTS[row['status']], row['target'], row['parameter'],
                         row['specification'], f"实测 {actual}" if actual else '', detail, row['source']])))
    return _question("\n".join(lines))


async def _template_plan(app, body, template, request, key):
    import shutil
    from wps_document_workflow import plan_template_document

    path, root, _ = template
    task_id = uuid5(NAMESPACE_URL, f"{body.user_id}/{body.thread_id}/{key}")
    copy = app.WPS_ROOT / "tasks" / str(task_id) / "document.docx"
    copy.parent.mkdir(parents=True, exist_ok=True)
    pinned = app.STORE.pin(path)
    await asyncio.to_thread(shutil.copyfile, pinned["snapshot"], copy)
    word = app.WordRequest(task_id=task_id, user_id=body.user_id, thread_id=body.thread_id, instruction=request,
                           template_title=path.name, project_path=str(root), workspace_path=str(root),
                           project_description=body.project_description)
    return await plan_template_document(word, root=app.WPS_ROOT, store=app.STORE, run_react=app.run_react, draft_only=True)
