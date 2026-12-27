"""Mechanical projects are immutable design revisions with per-run manufacturing receipts."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

from starlette.exceptions import HTTPException


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def revision(plan, params):
    return fingerprint(
        [
            params,
            *([plan["staticRepair"]] if plan.get("staticRepair") else []),
            *([plan.get("stageKind"), plan.get("motionIntent"), plan.get("motionTask")]
              if plan.get("motionIntent") is not None or plan.get("motionTask") else []),
            *(
                plan.get(k)
                for k in (
                    "parallelBuild",
                    "modelRequirements",
                    "acceptanceRules",
                    "acceptanceSources",
                    "dwgReferences",
                )
            ),
        ]
    )


def attach_project(task, params):
    plan = task["plan"]
    if not (plan.get("parallelBuild") or {}).get("assembly"):
        return
    stamp = revision(plan, params)
    project = plan.get("mechanicalProject")
    if project:
        if project["revision"] != stamp:
            raise HTTPException(409, "工程规格或参数版本已改变，请重新规划后再执行。")
    else:
        task["plan"] = {
            **plan,
            "mechanicalProject": {
                "id": task["id"],
                "revision": stamp,
                "generation": 1,
                "mode": "build",
                "history": [],
                "inputs": {},
                "failures": [],
            },
        }


def project_source(tasks):
    # Older clients emitted ordinary operation tasks after a failed assembly.
    for row in tasks:
        if row.get("kind") != "solidworks_mcp":
            return None
        plan = row["plan"]
        if plan.get("motionTask"):
            continue
        if manifest := plan.get("parallelBuild"):
            return row if manifest.get("assembly") else None
        if any(op.get("tool") == "create_part" for op in plan.get("operations", ())):
            break
        if any(str(path).lower().endswith(".sldasm") for path in (row.get("result") or {}).get("files", ())):
            break
    return None


def resume_intent(text):
    value = re.sub(r"[，。！、,！!\s]", "", text)
    if (
        not value
        or len(value) > 90
        or re.search(
            r"为什么|原因|分析|解释|建议|如何|怎么|是否|能否|不要|取消|停止|新建|更改|修改|改为|[?？0-9]",
            value,
        )
    ):
        return None
    if re.fullmatch(
        r"(?:请|帮我|请帮我)?(?:重新|再次|仅|只|补做|补充|复查|重跑)+(?:检查|执行|进行)?(?:本次|当前|原|该)?(?:工程|模型|机构|总装|装配|运动|行程|的|和|及)*(?:验收|复测|检查)",
        value,
    ):
        return "inspect"
    if re.fullmatch(
        r"(?:请|帮我|请帮我)?(?:基于|使用|复用|用|沿用)?(?:已有|已保存|保存的|上次的|原有|现有)?(?:的?零件)?(?:继续|重试|续建|接着|修复|重建|恢复|重新|完成|补齐){1,3}(?:之前|上次|失败|未完成|刚才|剩余|的|进行|构建|完成|建模|实现|修复|创建|工程|任务|组装|总装|装配|并|和|与|及|运动|机构|行程|检查|验收|部分|工作|模型|流程|一下|吧)*",
        value,
    ):
        return "resume"
    return None


def matches_output(actual, expected):
    actual, expected = Path(actual), Path(expected)
    return actual.name.casefold() == expected.name.casefold() or bool(
        actual.suffix.casefold() == expected.suffix.casefold()
        and re.fullmatch(re.escape(expected.stem[:185]) + r"_[a-f0-9]{8}", actual.stem, re.I)
    )


def pin(state, job, root, checksum):
    if not state.get("savedPath") or not state.get("digest"):
        return None
    path = Path(state["savedPath"])
    if (
        not matches_output(path, job["filename"])
        or path.is_symlink()
        or not path.resolve().is_relative_to(root)
    ):
        raise HTTPException(409, f"工程文件路径不匹配，已拒绝复用 {job['filename']}。")
    if not path.is_file() or not path.stat().st_size:
        return None
    current = checksum(path)
    entry = {"path": str(path.resolve()), "digest": current, "changed": current != state["digest"]}
    if not entry["changed"]:
        for k in (
            "preview",
            "inspection",
            "inspectionDigest",
            "featureLocators",
            "assemblyPlacement",
            "verification",
        ):
            if k in state:
                entry[k] = state[k]
    return entry


def retry_targets(task):
    """Expose only failed scopes. A linked output must be retried on its latest card."""
    if (task["kind"] not in {"solidworks", "solidworks_mcp"} or task.get("outdated")
            or task.get("projectSuccessor") or task.get("staticRepairChild")
            or task.get("confirmedRevision") != task["revision"]):
        return []
    continuation = task.get("continuation") or {}
    if continuation.get("status") in {"planning", "queued"} or continuation.get("taskId"):
        return []
    plan = task["plan"]
    result = task.get("result") or {}
    build = plan.get("parallelBuild")
    states = task.get("parallelProgress", {})
    if task["status"] == "executing" and build and not plan.get("motionTask") and not task.get("stopRequestedAt"):
        return [p["id"] for p in build["parts"] if states.get(p["id"], {}).get("status") == "failed"]
    if task["status"] == "completed":
        if continuation.get("status") in {"failed", "stopped"} and plan.get("operations"):
            return ["_model"]
        if not (task.get("error") or result.get("saveError")
                or any((result.get(k) or {}).get("status") == "failed"
                       for k in ("projectAcceptance", "motionAcceptance"))
                or any(r.get("passed") is False or r.get("status") == "failed"
                       for r in result.get("requirementAcceptance", []))
                or any((r.get("result") or {}).get("verdict") in {"error", "fail", "failed"}
                       for r in result.get("modelChecks", []))):
            return []
    elif task["status"] not in {"failed", "interrupted"}:
        return []
    if not build:
        return ["_model"] if plan.get("operations") or plan.get("radialPart") else []
    if plan.get("motionTask"):
        return ["_assembly"]
    parts = [p["id"] for p in build["parts"]]
    unfinished = [key for key in parts if states.get(key, {}).get("status") != "completed"]
    if unfinished:
        return unfinished
    if not build.get("assembly"):
        return parts
    return [*parts, "_assembly"] if task["status"] == "completed" else ["_assembly"]


def retry_evidence(source, unit):
    states = source.get("parallelProgress", {})
    previous = states.get(unit, {})
    failed = previous.get("operation")
    return {
        "error": (previous.get("error") or source.get("error") or "")[:1000],
        "failed_node": next((op for op in previous.get("operations", []) if op["id"] == failed), None),
        "detail": previous.get("nodeStates", {}).get(failed, {}).get("detail"),
        "attempt": previous.get("attempt", 1),
        "failed_checks": [row for row in (source.get("result") or {}).get("requirementAcceptance", [])
                          if row.get("passed") is False][:12],
    }


def initialize_retry(task, source):
    request = source["continuation"]
    unit = request["retryUnit"]
    task["manualRetry"] = {"unit": unit, "sourceId": source["id"],
                           "number": source.get("manualRetry", {}).get("number", 0) + request["generation"]}
    build = task["plan"].get("parallelBuild")
    if not build:
        return
    states = source.get("parallelProgress", {})
    task["manualRetry"]["evidence"] = retry_evidence(source, unit)
    progress = task["parallelProgress"] = {unit: {"status": "queued"}}
    for part in build["parts"]:
        key = part["id"]
        if key == unit:
            continue
        prior = states.get(key, {})
        if prior.get("status") == "completed":
            progress[key] = {k: prior[k] for k in ("status", "filename", "savedPath", "digest",
                             "inspection", "inspectionDigest", "featureLocators") if k in prior}
            progress[key]["reused"] = True
        elif task["plan"].get("motionTask"):
            progress[key] = {"status": "queued", "reused": True}
        else:
            progress[key] = {**prior, "status": "failed" if prior.get("error") else "interrupted"}
            progress[key].pop("preview", None)


def parallel_retry_plan(source, params, unit, checksum):
    """Preserve the confirmed manifest and replan only the chosen execution unit."""
    plan = deepcopy(source["plan"])
    build = plan["parallelBuild"]
    progress = source.get("parallelProgress", {})
    old = plan.get("mechanicalProject") or {}
    root = Path(plan["outputFolder"]).resolve()
    inputs = {}
    for part in build["parts"]:
        key = part["id"]
        if key == unit:
            continue
        state = progress.get(key, {})
        prior = old.get("inputs", {}).get(key) or plan.get("retryInputs", {}).get(key)
        if plan.get("motionTask") and prior:
            # The confirmed input is authoritative. Only carry a receipt from the
            # completed run for this exact file and version, never repin a changed part.
            completed = state
            state = {"savedPath": prior["path"], "digest": prior["digest"]}
            if (completed.get("status") == "completed" and completed.get("digest") == prior["digest"]
                    and PureWindowsPath(completed.get("savedPath") or "") == PureWindowsPath(prior["path"])
                    and completed.get("inspectionDigest")):
                state["inspectionDigest"] = completed["inspectionDigest"]
        elif state.get("status") != "completed":
            if unit == "_assembly":
                raise HTTPException(409, "请先完成所有零件，再重试总装。")
            continue
        ref = pin(state, part, root, checksum)
        if not ref or ref["changed"]:
            raise HTTPException(409, f"{part['filename']} 已变化或丢失，无法复用。请核对工作区文件。")
        inputs[key] = ref
    plan["continuationFrom"] = source["id"]
    if build.get("assembly"):
        attach_project({"id": source["id"], "plan": plan}, params)
        assembly = progress.get("_assembly", {})
        history = {"taskId": source["id"], "status": source["status"], "saved": len(inputs),
                   "stage": assembly.get("status", "waiting"), "reason": (source.get("error") or "")[:300]}
        plan["mechanicalProject"] = {
            "id": old.get("id", source["id"]), "revision": revision(plan, params),
            "generation": old.get("generation", 1) + 1, "parent": source["id"], "mode": "resume",
            "inputs": inputs, "history": [*old.get("history", []), history][-12:],
            "failures": [*old.get("failures", []), *assembly.get("faults", [])][-12:],
        }
    else:
        plan["retryInputs"] = inputs
    return plan


def recovery_plan(source, params, mode, checksum):
    if (source.get("continuation") or {}).get("status") == "planning":
        raise HTTPException(409, "续建正在规划，请等待任务单更新。")
    if source["status"] not in {
        "completed",
        "failed",
        "interrupted",
        "cancelled",
        "stopped",
        "uncertain",
        "partial",
    }:
        raise HTTPException(409, "原工程仍在执行或等待确认，请先处理当前任务单。")
    if params["version"] != source["parameterVersion"] or params["rows"] != source["parameters"]:
        raise HTTPException(409, "工程参数已变更，不能沿用旧版验收规则，请重新规划。")
    plan = deepcopy(source["plan"])
    if plan.get("mechanicalProject"):
        attach_project({"plan": plan, "id": source["id"]}, params)
    if plan.get("stageKind") == "static" and not plan.get("motionTask"):
        from solidworks_requirement_plan import refresh_static_rules

        refresh_static_rules(plan)
    if mode != "resume" and plan.pop("staticRepair", None):
        plan["outputTitle"] = plan["parallelBuild"]["output_title"]
    manifest = plan["parallelBuild"]
    assembly = manifest["assembly"]
    old = plan.get("mechanicalProject") or {"id": source["id"], "generation": 1}
    states = source.get("parallelProgress", {})
    root = Path(plan["outputFolder"]).resolve()
    inputs = {}
    for job in manifest["parts"]:
        key = job["id"]
        state = states.get(key, {})
        ref = pin(state, job, root, checksum)
        if ref:
            inputs[key] = ref
        elif key in old.get("inputs", {}):
            prior = old["inputs"][key]
            ref = pin({"savedPath": prior["path"], "digest": prior["digest"]}, job, root, checksum)
            if ref:
                inputs[key] = ref
    unit = states.get("_assembly", {})
    saved = pin(unit, assembly, root, checksum)
    dependencies = {k: v["digest"] for k, v in inputs.items()}
    if plan.get("motionTask") and (len(inputs) != len(manifest["parts"]) or any(v["changed"] for v in inputs.values())):
        raise HTTPException(409, "运动任务引用的零件版本已改变，请重新选择已保存的总装生成运动任务单。")
    if (
        saved
        and not saved["changed"]
        and not (mode == "resume" and (saved.get("assemblyPlacement") or {}).get("staticOnly"))
        and unit.get("verifiedReferences")
        and dependencies == unit.get("componentDigests")
        and len(inputs) == len(manifest["parts"])
    ):
        inputs["_assembly"] = saved
    if mode == "inspect" and "_assembly" not in inputs:
        raise HTTPException(409, "没有通过引用和版本核对的总装，无法仅复测。请先继续总装。")
    history = [
        *old.get("history", []),
        {
            "taskId": source["id"],
            "status": source["status"],
            "saved": len(dependencies),
            "stage": unit.get("status", "waiting"),
            "reason": (unit.get("error") or source.get("error") or "")[:300],
        },
    ]
    plan["mechanicalProject"] = {
        "id": old["id"],
        "revision": revision(plan, params),
        "generation": old["generation"] + 1,
        "parent": source["id"],
        "mode": mode,
        "inputs": inputs,
        "history": history[-12:],
        "failures": [*old.get("failures", []), *unit.get("faults", [])][-12:],
    }
    for key in (
        "dependsOn",
        "deliveryProgress",
        "deliveryId",
        "autoAdvance",
        "continuationFrom",
        "continuationDepth",
    ):
        plan.pop(key, None)
    return plan


def fault_record(operation, detail, parts, probe=None, operations=()):
    """Identify an equivalent failure independently of step names and attempt numbers."""
    structured = {}
    try:
        parsed, _ = json.JSONDecoder().raw_decode(str(detail).split("MATE_FAILURE ", 1)[1])
        if isinstance(parsed, dict):
            structured = parsed
    except (IndexError, ValueError):
        pass
    if probe and probe.get("failure"):
        structured = probe["failure"]
    code = structured.get("code") or ("MOTION_PROBE" if probe else "ASSEMBLY_OPERATION")
    inputs = operation.get("arguments", {}).get("input_data", operation.get("arguments", {}))
    # A changed mate upstream can make the same downstream operation feasible.
    prefix = []
    for step in operations:
        if step.get("id") == operation.get("id"):
            break
        if step.get("tool") in {
            "add_mate",
            "insert_component",
            "insert_components",
            "set_component_states",
            "set_component_state",
        }:
            prefix.append([step["tool"], step["arguments"]])

    def normalized(value):
        if isinstance(value, dict):
            return {k: normalized(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [normalized(v) for v in value]
        if isinstance(value, str) and "#/" in value:
            return value[value.index("#/") :]
        return value

    signature = fingerprint(
        [
            code,
            operation.get("tool"),
            normalized([prefix, inputs]),
            structured.get("field"),
            (probe or {}).get("study"),
            [(row["part_id"], row["digest"]) for row in parts],
        ]
    )
    return {
        **structured,
        "code": code,
        "signature": signature,
        "node": operation.get("id"),
        "failedInputs": inputs,
        "priorConstraints": prefix[-6:],
        "tool": operation.get("tool"),
        "detail": str(detail)[:480],
        "action": "重新规划失败节点并核对约束",
    }


def require_delivery(plan, result):
    files = result.get("files", [])
    assembly = (plan.get("parallelBuild") or {}).get("assembly")
    expected = plan.get("outputNames") or []
    if assembly:
        expected = [assembly["filename"]]
        if not result.get("assemblyReference"):
            raise HTTPException(409, "总装尚未核实零件来源和数量，不能交付。")
    names = {Path(f).name.casefold() for f in files}
    if any(not any(matches_output(n, f) for n in names) for f in expected):
        raise HTTPException(409, "未取得原定的交付文件，已保留诊断记录。")
    if plan.get("stageKind") == "diagnostic" and not files:
        result["diagnosticOnly"] = True


def verify_receipts(plan, result, checksum):
    if not plan.get("mechanicalProject"):
        return
    ref = result.get("assemblyReference") or {}
    versions = result.get("componentVersions", {})
    parts = result.get("parts", [])
    jobs = plan["parallelBuild"]["parts"]
    if (
        {p["id"] for p in parts} != {j["id"] for j in jobs}
        or len(parts) != len(jobs)
        # SolidWorks can capitalize native extensions in its saved-document readback.
        or {PureWindowsPath(path) for path in ref.get("parts", [])} != {PureWindowsPath(p["path"]) for p in parts}
        or not ref.get("path")
        or PureWindowsPath(ref["path"]) not in {PureWindowsPath(path) for path in result.get("files", [])}
    ):
        raise HTTPException(409, "交付引用清单不完整，无法核对工程版本。")
    root = Path(plan["outputFolder"]).resolve()
    receipts = [(ref["path"], ref.get("digest")), *((p["path"], versions.get(p["id"])) for p in parts)]
    if motion := plan.get("motionTask"):
        if motion["componentVersions"] != versions:
            raise HTTPException(409, "运动总装的零件版本与静态交付不一致。")
        receipts.append((motion["sourceAssembly"], motion["digest"]))
    for name, version in receipts:
        path = Path(name)
        if (
            not version
            or not path.resolve().is_relative_to(root)
            or path.is_symlink()
            or not path.is_file()
            or not path.stat().st_size
            or checksum(path) != version
        ):
            raise HTTPException(409, f"{path.name} 已变化，请重新核验工程。")


def motion_summary(plan, result):
    studies = ((plan.get("parallelBuild") or {}).get("assembly") or {}).get("motions", [])
    if not studies:
        return None
    runs = result.get("motionStudies", [])
    failed = any(run.get("status") == "failed" for run in runs)
    task = plan.get("motionTask") or {}
    complete = not (task.get("deferred") or task.get("issues")) and len(runs) == len(studies) and all(
        run.get("status") == "passed"
        and len(run.get("frames", [])) == run.get("total")
        and run.get("total", 0) > 0
        and all(f.get("reached") for f in run["frames"])
        for run in runs
    )
    return {
        "status": "failed" if failed else "passed" if complete else "incomplete",
        "studies": len(studies),
        "recorded": len(runs),
    }


def acceptance_summary(plan, result):
    from solidworks_requirement_plan import is_condition

    studies = ((plan.get("parallelBuild") or {}).get("assembly") or {}).get("motions", [])
    runs = result.get("motionStudies", [])
    reached = sum(sum(bool(f.get("reached")) for f in run.get("frames", [])) for run in runs)
    expected = sum(
        max(s.get("samples", 0), runs[i].get("total", 0), len(runs[i].get("frames", [])))
        if i < len(runs)
        else s.get("samples", 0)
        for i, s in enumerate(studies)
    )
    rows = result.get("requirementAcceptance", [])
    checks = [c.get("result", {}) for c in result.get("modelChecks", [])]
    failed = (
        any(c.get("verdict") in {"fail", "failed"} for c in checks)
        or any(r.get("passed") is False for r in rows)
        or any(r.get("status") == "failed" for r in runs)
    )
    pending = (
        not checks
        or bool((plan.get("modelRequirements") or {}).get("issues"))
        or bool((plan.get("motionTask") or {}).get("issues"))
        or bool((plan.get("motionTask") or {}).get("deferred"))
        or not any(c.get("tool") == "verify_model" for c in result.get("modelChecks", []))
        or len(studies) != len(runs)
        or reached < expected
        or any(r.get("status") != "passed" for r in runs)
        or any(
            r.get("passed") is None and not r.get("criteria") and r.get("status") != "criteria" for r in rows
        )
        or any(c.get("verdict") in ("inconclusive", "error") or c.get("status") == "error" for c in checks)
        or not {
            r["id"]
            for r in plan.get("modelRequirements", {}).get("parameters", [])
            if r.get("id") and not is_condition(r)
        }
        <= {r.get("id") for r in rows}
        or any(c.get("verdict") == "report_only" and not c.get("checks") for c in checks)
    )
    return {
        "status": "failed" if failed else "incomplete" if pending else "passed",
        "measured": reached,
        "expected": expected,
        "studies": len(studies),
        "recorded": len(runs),
    }


def advances_delivery(task):
    request = task.get("continuation") or {}
    return (
        task["status"] == "completed"
        and (not request.get("retryUnit") or request.get("nextStage"))
        and task["plan"].get("stageKind") != "diagnostic"
        and not (task.get("result") or {}).get("diagnosticOnly")
    )


def blocked_project(task, artifact=None):
    """Keep independent part inspections visible if downstream assembly work stops."""
    progress = task.get("parallelProgress", {})
    manifest = task["plan"]["parallelBuild"]
    inspections = []
    for part in manifest["parts"]:
        state = progress.get(part["id"], {})
        if state.get("savedPath"):
            inspections.append(
                {
                    "id": part["id"],
                    "path": state["savedPath"],
                    "digest": state["digest"],
                    "inspectionDigest": state.get("inspectionDigest"),
                    "checks": state.get("inspection") or {},
                }
            )
    rows = []
    if artifact and not task["plan"].get("motionTask"):
        from solidworks_delivery_evidence import load_part_snapshots
        from engineering_tasks import digest

        for snapshot in load_part_snapshots(artifact, inspections).values():
            try:
                path = Path(snapshot["path"])
                if path.is_symlink() or digest(path) != snapshot["digest"]:
                    continue
            except OSError:
                continue
            rows.extend(
                {**r, "document": path.name}
                for r in snapshot.get("checks", [])
                if r.get("passed") is not None
            )
    unit = progress.get("_assembly", {})
    stage = (
        "acceptance"
        if unit.get("verifiedReferences")
        else "assembly"
        if len(inspections) == len(manifest["parts"])
        else "parts"
    )
    return {
        "stage": stage,
        "parts": inspections,
        "rows": rows,
        "status": "blocked",
        "detail": unit.get("error"),
        "interfaces": len(manifest["assembly"].get("interfaces", [])),
        "studies": len(manifest["assembly"].get("motions", [])),
    }


def rule_migration(old_rows, new_rows):
    """Only unique, identical source and meaning may transfer a geometry binding."""

    def index(rows):
        table = {}
        for row in rows:
            if not row.get("id") or not row.get("quote") or not row.get("sourceId"):
                continue
            key = fingerprint(
                [
                    row.get(k)
                    for k in (
                        "sourceId",
                        "quote",
                        "target",
                        "parameter",
                        "specification",
                        "axis",
                        "frame",
                        "comparison",
                        "group",
                        "criteria",
                        "observation",
                        "orders",
                    )
                ]
            )
            table.setdefault(key, []).append(row["id"])
        return table

    old, new = index(old_rows), index(new_rows)
    matched = {
        values[0]: new[key][0]
        for key, values in old.items()
        if len(values) == 1 and len(new.get(key, [])) == 1
    }
    return {
        "matched": matched,
        "retired": [r["id"] for r in old_rows if r.get("id") and r["id"] not in matched],
        "review": [r["id"] for r in new_rows if r.get("id") and r["id"] not in matched.values()],
    }


def revised_project(source, plan, params):
    """Rebind references across an explicit design revision. Never migrate measured values."""
    old = source["plan"]
    prior = old.get("mechanicalProject", {})
    migration = rule_migration(
        old.get("modelRequirements", {}).get("parameters", []),
        plan.get("modelRequirements", {}).get("parameters", []),
    )
    manifest = plan["parallelBuild"]
    assembly = manifest["assembly"]
    old_manifest = old["parallelBuild"]
    old_parts = {p["id"]: p for p in old_manifest["parts"]}
    stable = {p["id"] for p in manifest["parts"] if p == old_parts.get(p["id"])}
    existing = {r["requirement"] for r in assembly.get("interfaces", [])}
    mapping = migration["matched"]
    if manifest.get("shared_requirements") == old_manifest.get("shared_requirements"):
        for raw in old_manifest["assembly"].get("interfaces", []):
            key = mapping.get(raw["requirement"])
            if not key or key in existing:
                continue
            binding = deepcopy(raw)
            sides = [s for s in (binding["left"], binding.get("right")) if s]
            if any(
                s["part"] not in stable or s.get("measurement_id") and s["measurement_id"] not in mapping
                for s in sides
            ):
                continue
            for side in sides:
                if side.get("measurement_id"):
                    side["measurement_id"] = mapping[side["measurement_id"]]
            binding["requirement"] = key
            assembly.setdefault("interfaces", []).append(binding)
            existing.add(key)
    plan["mechanicalProject"] = {
        "id": prior.get("id", source["id"]),
        "revision": revision(plan, params),
        "generation": prior.get("generation", 1) + 1,
        "mode": "revise",
        "parent": source["id"],
        "migration": migration,
        "history": prior.get("history", []),
        "inputs": {},
        "failures": [],
    }
