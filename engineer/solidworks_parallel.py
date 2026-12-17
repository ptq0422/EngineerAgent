"""Plan independent parts concurrently and deliver a verified native assembly."""

import asyncio
import json
import logging
from collections import Counter
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from agent_models import REQUEST_MODEL, REQUEST_REASONING_EFFORT
from agent_outputs import artifact_filename
from agent_react import CONTEXT_USAGE, PLANNING_DEADLINE, TEXT_STREAM, ability, run_react
from engineering_tasks import digest
from solidworks_background import SolidWorksWorkers, parallel_worker_count
from solidworks_graph import compile_graph, group_native_calls
from solidworks_live_preview import LivePartPreview, live_mesh_path
from solidworks_tools import (
    CHECKPOINT_FEATURES, COMMON_PART_TOOLS, GUARDED_BODY_TOOLS, SAVE_TOOLS, SolidWorksOperation, SolidWorksToolQuery,
    catalog_for, capability_index, execute_sequence, is_transport_error, output_name, read_resume, resume_manifest,
    same_document, search_catalog, solidworks_output_paths, stage_checks_passed, tool_definition, validate_arguments,
    validate_guarded_sequence, validate_sequence,
)
from solidworks_trace import CURRENT_TRACE, SolidWorksTrace

logger = logging.getLogger(__name__)
WORKER_COUNT = parallel_worker_count()
WORKERS = SolidWorksWorkers(WORKER_COUNT)
ASSEMBLY_JOB = "_assembly"
ASSEMBLY_TOOLS = {
    "create_assembly", "insert_components", "insert_component", "set_component_state", "set_component_states",
    "list_components", "add_mate", "check_interference", "rebuild_model", "get_model_info", "save_file", "save_as",
}
PART_ONLY_EXCLUSIONS = {
    "open_model", "open_models", "activate_document", "close_model", "verify_model", "new_document",
    "confirm_user_action", "set_system_options", "change_units_global", "render_photorealistic",
}
PART_TOOL_PREFIXES = ("create_", "add_", "list_", "set_", "pattern_", "mirror_", "inspect_", "measure_", "move_")
NON_PART_TOOLS = {"assembly", "component", "components", "drawing", "macro", "document", "documents",
                  "import", "export", "file", "system"}


class ParallelPart(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    filename: str = Field(description="唯一的 .sldprt 文件名，含扩展名。")
    requirements: str = Field(min_length=1, max_length=8000, description="零件材料、尺寸、公差、基准和必需特征。")
    quantity: int = Field(default=1, ge=1, le=40, description="总装中该零件的用量，同一零件文件只建模一次。")


class ParallelDrawingSpec(BaseModel):
    source: str = Field(min_length=1, max_length=100)
    fits: list[str] = Field(default_factory=list, max_length=40)
    instructions: list[str] = Field(default_factory=list, max_length=40)
    section_required: bool = False
    mounting_view: Literal["front", "back", "left", "right", "top", "bottom"] | None = None


class ParallelAssembly(BaseModel):
    filename: str = Field(description="总装 .sldasm 文件名，含扩展名。")
    requirements: str = Field(min_length=1, max_length=10000, description="基准、方向、位置、配合、验收指标和出图要求。")
    drawing: bool = Field(default=True, description="总装通过验收后生成原生装配工程图和 PDF。")
    include_bom: bool = False
    drawing_spec: ParallelDrawingSpec | None = Field(default=None, description="摘录图纸要求及来源，配合等级按原文保留。")


class SolidWorksParallelPlan(BaseModel):
    output_title: str = Field(min_length=1, max_length=120)
    parts: list[ParallelPart] = Field(min_length=2, max_length=32)
    shared_requirements: str = Field(min_length=1, max_length=12000, description="跨零件共用的尺寸、坐标系、接口和资料依据。")
    assembly: ParallelAssembly | None = None


class ParallelUnitOperations(BaseModel):
    operations: list[SolidWorksOperation] = Field(min_length=2, max_length=180)


class ParallelAssemblyOperations(ParallelUnitOperations):
    final_verification: dict = Field(default_factory=dict, description="总装的 verify_model 数值验收项。")


class ParallelRecoveryOperations(ParallelUnitOperations):
    use_checkpoint: bool = Field(default=False, description="从可信保存点的独立副本续建；首步核对已有实体或特征。")


def parallel_plan_manifest(plan):
    ids, filenames = set(), set()
    for part in plan.parts:
        filename = output_name(part.filename)
        if Path(filename).suffix.casefold() != ".sldprt" or filename.casefold() in filenames or part.id.casefold() in ids:
            raise HTTPException(422, "零件 ID 和 SLDPRT 文件名必须唯一。")
        ids.add(part.id.casefold())
        filenames.add(filename.casefold())
    if plan.assembly and Path(output_name(plan.assembly.filename)).suffix.casefold() != ".sldasm":
        raise HTTPException(422, "总装文件名须以 .sldasm 结尾。")
    return plan.model_dump()


def scoped_catalog(catalog, assembly):
    def allowed(name):
        if assembly:
            return name in ASSEMBLY_TOOLS
        if name in {"save_file", "save_as", "save_part"}:
            return True
        if name in PART_ONLY_EXCLUSIONS or NON_PART_TOOLS.intersection(name.split("_")):
            return False
        return (name in COMMON_PART_TOOLS or name.startswith(PART_TOOL_PREFIXES)
                or name in {"delete_feature", "suppress_feature", "combine_bodies", "split_body", "knit_surfaces"})

    return {name: schema for name, schema in catalog.items() if allowed(name) and not schema.get("blocked")}


def validate_unit(draft, native_catalog, scope, filename, component_files, *, checkpoint=None):
    rows = [row.model_dump(exclude_none=True) for row in draft.operations]
    assembly = bool(component_files)
    start = "create_assembly" if assembly else "create_part"
    if checkpoint:
        if assembly or any(row["tool"] in {"create_part", "create_assembly"} for row in rows):
            raise HTTPException(422, "续建工作单只能编辑已恢复的零件副本。")
        if rows[0]["tool"] not in {"list_features", "list_bodies", "get_model_info"}:
            raise HTTPException(422, "从保存点续建时，首个节点须读取当前副本的特征或实体。")
    elif rows[0]["tool"] != start or sum(row["tool"] == start for row in rows) != 1:
        raise HTTPException(422, f"任务须从 {start} 开始，且只新建一个目标文档。")
    outside_scope = sorted({row["tool"] for row in rows if row["tool"] not in scope})
    if outside_scope:
        raise HTTPException(422, "以下工具不在当前工作单的目录中：" + "、".join(outside_scope))
    rows, _ = compile_graph(rows)
    saved = [row for row in rows if row["tool"] in SAVE_TOOLS]
    if (len(saved) != 1 or rows[-1] is not saved[0]
            or saved[0]["arguments"].get("input_data", saved[0]["arguments"]).get("file_path") != {"$output": filename}):
        raise HTTPException(422, f"最后一个节点必须将当前文档保存为 $output {filename}，只保存一次。")
    inserted = []
    for row in rows:
        if row["tool"] in {"create_part", "create_assembly"}:
            if row["tool"] != start:
                raise HTTPException(422, f"该工作单只能创建一个 {start} 文档。")
        arguments = row["arguments"]
        inputs = arguments.get("input_data", arguments)
        if row["tool"] in {"add_fillet", "add_chamfer"} and not inputs.get("edge_names"):
            raise HTTPException(422, "圆角和倒角须指定清晰的目标边。")
        if row["tool"] in {"insert_components", "insert_component"}:
            components = inputs.get("components") if row["tool"] == "insert_components" else [inputs]
            if not isinstance(components, list) or any(not isinstance(item, dict) or
                    not isinstance(item.get("file_path"), str) for item in components):
                raise HTTPException(422, "请用已保存零件的完整文件路径插入每个实例。")
            inserted.extend(PureWindowsPath(item["file_path"]) for item in components)
        elif row["tool"] not in SAVE_TOOLS and any(key in json.dumps(arguments) for key in ('"$workspace"', '"$output"')):
            raise HTTPException(422, "零件工作单须自包含，外部零件路径只用于总装插入节点。")
    counts = Counter({PureWindowsPath(item["path"]): item["quantity"] for item in component_files})
    if Counter(inserted) != counts:
        raise HTTPException(422, "总装必须按用量引用每个已保存的零件文件。")
    outputs = validate_sequence(rows, native_catalog, prepare_loft_splines=True)
    if outputs != [filename]:
        raise HTTPException(422, "工作单只能声明自己的原生成果文件。")
    if assembly:
        step_ids = {row["id"] for row in rows}
        inventory = next(f"savedInventory{i}" for i in range(len(rows) + 1) if f"savedInventory{i}" not in step_ids)
        rows.append({"id": inventory, "tool": "list_components", "arguments": {}})
    rows, graph = compile_graph(group_native_calls(rows, native_catalog))
    validate_sequence(rows, native_catalog, prepare_loft_splines=True)
    guarded = any(row["tool"] in GUARDED_BODY_TOOLS for row in rows)
    if guarded:
        validate_guarded_sequence(rows)
    plan = {"operations": rows, "taskGraph": graph, "outputNames": outputs,
            "geometryGuard": guarded}
    if not assembly:
        return {**plan, **({"inputCheckpoint": checkpoint} if checkpoint else {})}
    checks = {**draft.final_verification, "component_count": sum(counts.values()), "no_interference": True}
    if "verify_model" not in native_catalog:
        raise HTTPException(503, "当前 SolidWorks MCP 缺少模型验收工具。")
    validate_arguments(native_catalog["verify_model"], {"input_data": checks})
    return {**plan, "finalVerification": checks, "assemblyInventory": inventory}


async def plan_unit(job, manifest, catalog, *, components=(), recovery=None):
    scope = scoped_catalog(catalog, bool(components))
    checkpoint = (recovery or {}).get("model")
    schema = (ParallelAssemblyOperations if components else
              ParallelRecoveryOperations if checkpoint else ParallelUnitOperations)
    accepted = None

    async def find_solidworks_tools(query="", names=None, queries=None):
        return search_catalog(scope, query, names, queries)

    async def submit_solidworks_unit(operations, final_verification=None, use_checkpoint=False):
        nonlocal accepted
        try:
            draft = schema.model_validate({"operations": operations, "final_verification": final_verification or {},
                                           "use_checkpoint": use_checkpoint})
            accepted = validate_unit(draft, catalog, scope, job["filename"], components,
                                     checkpoint=checkpoint if use_checkpoint else None)
        except HTTPException as exc:
            return {"error": exc.detail, **({"node": exc.step} if hasattr(exc, "step") else {})}
        except ValueError as exc:
            return {"error": str(exc)[:700]}
        return {"status": "planned"}

    initial_tools = ASSEMBLY_TOOLS if components else (
        "create_part", "save_file", "create_extruded_profile", "create_cut_profile", "create_hole_group",
        "create_sketch", "add_sketch_entities", "exit_sketch", "list_bodies", "transform_points",
    )
    query = json.dumps({"job": job, "shared_requirements": manifest["shared_requirements"],
                        "engineering_parameters": manifest.get("engineering_parameters", []),
                        **({"retry_evidence": {key: value for key, value in recovery.items() if key != "model"},
                            "checkpoint_available": bool(checkpoint)} if recovery else {}),
                        "saved_components": [{"file_path": item["path"], "quantity": item["quantity"]} for item in components],
                        "available_tools": capability_index(scope),
                        "schemas": [tool_definition(scope[name]) for name in sorted(initial_tools) if name in scope]},
                       ensure_ascii=False)
    await run_react(query, (
        "为当前 SolidWorks 工作单先整理尺寸、基准和接口，再选用实际工具，提交完整操作。尺寸统一用毫米。"
        "共享要求约束当前工作单。仅对本单所需的设计做决策，保留确定的尺寸与材料。"
        "未提供的工具参数先查询。将本单保存为指定的 $output 文件名，保存节点放在最后。"
        "零件单只调用 create_part 新建自身文档；不得打开、改写或依赖其他零件。"
        "总装单只调用 create_assembly 新建自身文档；按完整路径、数量、接口和位置插入已保存零件。"
        "insert_components 的 XYZ 是零件原点毫米坐标，配合引用实测实例名。"
        "用 $result 引用本工作单之前的节点，依赖不能跨工作单。圆角须明确目标边。"
        + ("将可用 verify_model 表达的总装验收项提交到 final_verification。" if components else
           "零件任务在原生文件成功保存后结束。")
        + ("本次是失败后的重规划。结合实际错误修改失败处，保留设计要求和输出文件名。"
           "如已有可用保存点，可提交 use_checkpoint=true。后端会打开独立副本，首步核对已有实体或特征，"
           "随后只创建缺少的特征，禁止引用上一工作单节点 ID。若保存点不适合，则从 create_part 开始重建该零件。"
           if recovery else "")
        + "调用 submit_solidworks_unit 后结束。"
    ), ability(find_solidworks_tools, "查询本工作单可用的 SolidWorks 工具参数。", SolidWorksToolQuery),
        ability(submit_solidworks_unit, "提交总装操作和验收项。" if components else "提交零件建模及保存操作。", schema),
        completed=lambda: accepted is not None)
    if accepted is None:
        raise HTTPException(422, "模型未提交通过校验的工作单。")
    return accepted


def require_verified(result):
    checks = [entry["result"] for entry in result.get("modelChecks", ())]
    if not checks or not stage_checks_passed(checks) or any(check.get("verdict") != "pass" for check in checks):
        message = next((check.get("message") for check in checks if check.get("message")), "未返回明确的模型验收结果。")
        raise HTTPException(422, f"模型验收未通过：{message}")


def saved_output(plan, filename, result):
    path = solidworks_output_paths(plan)[filename]
    root = Path(plan["outputFolder"]).resolve()
    if (not any(same_document(value, str(path)) for value in result.get("files", ()))
            or not path.resolve().is_relative_to(root) or path.is_symlink() or not path.is_file() or not path.stat().st_size):
        raise HTTPException(409, f"未取得可用的已保存成果：{filename}。")
    return {"path": str(path.resolve()), "digest": digest(path)}


def verify_saved_files(files):
    for item in files:
        path = Path(item["path"])
        if path.is_symlink() or not path.is_file() or digest(path) != item["digest"]:
            raise HTTPException(409, f"已保存的 SolidWorks 文件发生变化：{path.name}。")


def verify_assembly_references(report_file, node, assembly_path, components):
    report = json.loads(report_file.read_text(encoding="utf-8"))
    receipt = next((row["result"] for row in report["steps"] if row["id"] == node), {})
    paths = Counter(PureWindowsPath(item.get("file_path") or "") for item in receipt.get("instances") or ())
    expected = Counter({PureWindowsPath(item["path"]): item["quantity"] for item in components})
    if not same_document(receipt.get("assembly_path"), assembly_path) or paths != expected:
        raise HTTPException(422, "保存后的总装引用与已保存零件或预期用量不一致。")


def unit_recovery(plan, report_file, trace, failure, *, use_checkpoint):
    rows = plan["operations"]
    index = next((i for i, row in enumerate(rows) if row["id"] == failure["node"]), 0)
    evidence = {"failed_node": rows[index], "error": failure["error"],
                "nearby_operations": rows[max(0, index - 5):index + 7]}
    try:
        evidence.update(trace.failure_details(rows[index]["id"], rows[index]["tool"]))
        if use_checkpoint and (reference := resume_manifest(report_file)):
            state = read_resume(reference, rows)
            anchor = rows[state["completed"] - 1]
            model = state["model"]
            if (anchor["tool"] in CHECKPOINT_FEATURES - {"create_section_profiles"}
                    and Path(model["path"]).resolve().is_relative_to(report_file.with_suffix(".resume").resolve())):
                evidence.update(model=model, saved_through=anchor["id"],
                                saved_steps=rows[max(0, state["completed"] - 7):state["completed"]])
    except (HTTPException, OSError, ValueError, KeyError):
        logger.info("Saved repair evidence was unavailable for %s", report_file.name, exc_info=True)
    return evidence


async def execute_parallel_build(task, artifact, service, tool, phase, update, *, repair_callback=None):
    manifest = {**task["plan"]["parallelBuild"], "engineering_parameters": task.get("parameters", [])}
    root = Path(task["plan"]["outputFolder"]).resolve()
    title = artifact_filename(manifest["output_title"], "SolidWorks", "")[:55].rstrip(" .")
    folder = root / f"{title}-{task['id'][:8]}"
    folder.mkdir(parents=True, exist_ok=False)
    report_folder = artifact.with_suffix(".units")
    report_folder.mkdir(parents=True, exist_ok=False)
    tokens = (
        (TEXT_STREAM, TEXT_STREAM.set(None)), (PLANNING_DEADLINE, PLANNING_DEADLINE.set(None)),
        (CONTEXT_USAGE, CONTEXT_USAGE.set(None)),
        (REQUEST_MODEL, REQUEST_MODEL.set(task["plan"].get("repairProfile"))),
        (REQUEST_REASONING_EFFORT, REQUEST_REASONING_EFFORT.set(task["plan"].get("reasoningEffort"))),
    )
    preparation = asyncio.Semaphore(max(2, WORKERS.limit))

    async def ignore_phase(_status):
        pass

    async def build(job, key, *, components=()):
        trace = SolidWorksTrace(report_folder / f"{key}.trace")
        token = CURRENT_TRACE.set(trace)
        repair_calls = 0
        propose = repair_callback(task["plan"].get("repairProfile"), trace) if repair_callback else None

        async def propose_repair(context):
            nonlocal repair_calls
            repair_calls += 1
            return await propose(context)

        try:
            recovery = None
            previous_steps = None
            for attempt in (1, 2):
                async with preparation:
                    update(key, status="repairing" if recovery else "planning", attempt=attempt)
                    draft = await plan_unit(job, manifest, catalog, components=components,
                                            **({"recovery": recovery} if recovery else {}))
                plan = {**draft, "outputFolder": str(folder), "organizeOutputs": True, "verifyFinalModel": bool(components)}
                steps = [(row["tool"], row.get("arguments", {})) for row in plan["operations"]]
                if recovery and not plan.get("inputCheckpoint") and steps == previous_steps:
                    raise HTTPException(422, "续建未修改失败的建模方案。已保留执行记录。")
                plan_file = report_folder / (f"{key}.plan.json" if attempt == 1 else f"{key}.retry.plan.json")
                report_file = report_folder / (f"{key}.json" if attempt == 1 else f"{key}.retry.json")
                done, failure = set(), {}

                def track_plan():
                    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
                    update(key, operations=[{"id": row["id"], "tool": row["tool"], "description": row.get("description")}
                                            for row in plan["operations"]], total=len(plan["operations"]))

                track_plan()
                update(key, status="queued", operation=None, done=0, verification=plan.get("finalVerification"))

                def on_node(node, status, detail):
                    trace.step = node
                    if status == "completed":
                        done.add(node)
                    elif status == "failed":
                        failure.update(node=node, error=str(detail))
                    elif status == "replanned":
                        plan.update(operations=detail["operations"], taskGraph=detail["taskGraph"])
                        track_plan()
                    next_status = "repairing" if status in {"repairing", "replanned"} else "modeling"
                    update(key, operation=node, operationStatus=status, done=len(done), status=next_status)

                async def verification_phase(status):
                    if status == "verifying":
                        update(key, status="verifying")

                try:
                    async with WORKERS.lease(f"{manifest['output_title']} · {job['filename']}") as worker:
                        update(key, status="modeling", worker=worker)
                        worker_service = partial(service, solidworks_worker=worker)
                        if components:
                            await asyncio.to_thread(verify_saved_files, components)
                        preview = None if components else LivePartPreview(live_mesh_path(artifact, key), tool,
                                                                          lambda mesh: update(key, preview=mesh))
                        result = await execute_sequence(
                            plan, report_file, worker_service, tool, verification_phase if components else ignore_phase,
                            on_node=on_node, **({"on_part_preview": preview.snapshot} if preview else {}),
                            **({"propose_repair": propose_repair, "agent_attempts": repair_calls} if propose else {}),
                        )
                except HTTPException as exc:
                    outputs = solidworks_output_paths(plan).values()
                    if (attempt != 1 or not failure or is_transport_error(exc)
                            or any(path.exists() or path.is_symlink() for path in outputs)):
                        raise
                    update(key, status="repairing", error=None)
                    previous_steps = [(row["tool"], row.get("arguments", {})) for row in plan["operations"]]
                    recovery = await asyncio.to_thread(unit_recovery, plan, report_file, trace, failure,
                                                       use_checkpoint=not components)
                    continue
                output = await asyncio.to_thread(saved_output, plan, job["filename"], result)
                if components:
                    require_verified(result)
                    await asyncio.to_thread(verify_assembly_references, report_file, plan["assemblyInventory"], output["path"], components)
                    await asyncio.to_thread(verify_saved_files, components)
                    result["modelChecks"] = [{**item, "document": job["filename"]} for item in result["modelChecks"]]
                update(key, status="completed", filename=job["filename"], savedPath=output["path"], digest=output["digest"])
                return {**output, "quantity": job.get("quantity", 1), "result": result}
        except asyncio.CancelledError:
            update(key, status="interrupted")
            raise
        except Exception as exc:
            logger.warning("SolidWorks parallel unit %s failed in %s", key, task["id"], exc_info=True)
            update(key, status="failed", error=str(exc.detail if isinstance(exc, HTTPException) else exc)[:600])
            return None
        finally:
            CURRENT_TRACE.reset(token)

    async def draw(assembly, output):
        key = "_drawing"
        trace = SolidWorksTrace(report_folder / "_drawing.trace")
        token = CURRENT_TRACE.set(trace)
        try:
            async with WORKERS.lease(f"{manifest['output_title']} · 装配出图") as worker:
                update(key, status="modeling", worker=worker)
                await asyncio.to_thread(verify_saved_files, [output])
                drawing_inputs = {"model_path": output["path"], "write_model_properties": False,
                                  "include_bom": assembly.get("include_bom", False)}
                if specification := assembly.get("drawing_spec"):
                    drawing_inputs["assembly_spec"] = {key: value for key, value in specification.items() if value is not None}
                operations, graph = compile_graph([
                    {"id": "openAssembly", "tool": "open_model", "arguments": {"input_data": {
                        "file_path": output["path"], "read_only": True}}},
                    {"id": "drawingPackage", "tool": "generate_drawing_package", "arguments": {"input_data": drawing_inputs}},
                ])
                validate_sequence(operations, catalog)
                draft = {"operations": operations, "taskGraph": graph, "outputFolder": str(folder), "organizeOutputs": True,
                         "outputNames": [], "verifyFinalModel": False}

                def on_node(node, status, _detail):
                    trace.step = node
                    update(key, operation=node, operationStatus=status)

                result = await execute_sequence(draft, report_folder / "_drawing.json",
                                                partial(service, solidworks_worker=worker), tool, ignore_phase, on_node=on_node)
                if {Path(path).suffix.casefold() for path in result["files"]} != {".slddrw", ".pdf"} or any(
                    not Path(path).resolve().is_relative_to(folder) or not Path(path).is_file() or not Path(path).stat().st_size
                    for path in result["files"]
                ):
                    raise HTTPException(422, "出图未生成完整的装配工程图和 PDF。")
                report = json.loads((report_folder / "_drawing.json").read_text(encoding="utf-8"))
                if not stage_checks_passed([row["result"] for row in report["steps"]]):
                    raise HTTPException(422, "装配工程图检查发现未解决的问题。")
                await asyncio.to_thread(verify_saved_files, [output])
                update(key, status="completed", filename=Path(result["files"][0]).name)
                return result
        except asyncio.CancelledError:
            update(key, status="interrupted")
            raise
        except Exception as exc:
            update(key, status="failed", error=str(exc.detail if isinstance(exc, HTTPException) else exc)[:600])
            raise
        finally:
            CURRENT_TRACE.reset(token)

    assembly = manifest.get("assembly")
    if assembly:
        update(ASSEMBLY_JOB, status="waiting")
        if assembly["drawing"]:
            update("_drawing", status="waiting")
    try:
        catalog = await catalog_for(partial(service, solidworks_worker=1))
        if assembly and assembly["drawing"] and not {"open_model", "generate_drawing_package"} <= catalog.keys():
            raise HTTPException(503, "当前 SolidWorks MCP 缺少总装出图工具。")
        parts = await asyncio.gather(*(build(job, job["id"]) for job in manifest["parts"]))
        if None in parts:
            raise HTTPException(422, "部分零件未能完成建模或保存。已保存的零件保留在本次输出目录。")
        saved_models = list(parts)
        results = [item["result"] for item in parts]
        if assembly:
            finished = await build(assembly, ASSEMBLY_JOB, components=parts)
            if not finished:
                raise HTTPException(422, "总装未通过建模或验收。零件文件已保存。")
            saved_models.append(finished)
            results.append(finished["result"])
            if assembly["drawing"]:
                results.append(await draw(assembly, finished))
        if assembly:
            await phase("verifying")
        await asyncio.to_thread(verify_saved_files, saved_models)
        files = list(dict.fromkeys(file for result in results for file in result["files"]))
        report = {"workflow": "solidworks_mcp", "parallel": True, "files": files,
                  "stepCount": sum(result.get("stepCount", 0) for result in results),
                  "parts": [{"id": job["id"], "path": item["path"], "quantity": job["quantity"]}
                            for job, item in zip(manifest["parts"], parts, strict=True)],
                  "modelChecks": [check for result in results for check in result.get("modelChecks", ())],
                  "drawingChecks": [check for result in results for check in result.get("drawingChecks", ())]}
        if assembly:
            report["assemblyReference"] = {"path": finished["path"], "digest": finished["digest"],
                                           "parts": [item["path"] for item in parts]}
        pending = artifact.with_suffix(".pending")
        pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        pending.replace(artifact)
        return report
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)
