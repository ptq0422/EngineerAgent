"""Build a scoped repair order from the immutable static delivery and its inspection."""

from pathlib import PureWindowsPath

from starlette.exceptions import HTTPException

from solidworks_measurement_engine import HOLE_PATTERNS, compile_rule, hole_pattern_operation, magnitude_parameter
from solidworks_requirement_plan import is_condition
from solidworks_project import recovery_plan, revision, verify_receipts


def inspection_issues(result, filename):
    for row in result.get("requirementAcceptance", []):
        if (row.get("criteria") or row.get("status") in ("criteria", "passed") or row.get("passed") is True
                or is_condition(row)):
            continue
        if magnitude_parameter(row.get("parameter", "")) and not (row.get("rule") or {}).get("magnitude"):
            yield {**row, "detail": "旧记录按带符号数值比较，先按幅值复测。"}, False
            continue
        yield row, row.get("passed") is False or row.get("status") == "failed"
    for i, native in enumerate(result.get("modelChecks", [])):
        check = native.get("result") or {}
        failures = [c for c in check.get("checks") or [] if c.get("passed") is False]
        if not failures and check.get("verdict") in ("failed", "fail", "inconclusive", "error"):
            failures = [{"name": native.get("tool"), "detail": check.get("message")}]
        for j, item in enumerate(failures):
            yield {**item, "id": f"native-{i+1}-{j+1}", "parameter": item.get("name"),
                   "specification": item.get("expected"), "document": native.get("document") or filename}, (
                       item.get("passed") is False)


def part_repair_order(source, params):
    plan = source["plan"]
    files = plan.get("outputNames") or []
    if (source["kind"] != "solidworks_mcp" or source["status"] != "completed" or plan.get("motionTask")
            or plan.get("parallelBuild") or not plan.get("operations") or len(files) != 1
            or not files[0].lower().endswith(".sldprt") or params["version"] != source["parameterVersion"]
            or params["rows"] != source["parameters"]):
        raise HTTPException(409, "请从当前参数版本的独立零件验收记录发起修复。")
    issues = []
    for row, failed in inspection_issues(source["result"], files[0]):
        if hole_pattern_operation(row.get("parameter") or "") and (row.get("rule") or {}).get("op") not in HOLE_PATTERNS:
            failed = False
        issues.append({**{k: row[k] for k in ("id", "parameter", "specification", "actual", "unit", "detail") if k in row},
                       "document": files[0], "action": "rebuild" if failed else "recheck"})
    if not issues:
        raise HTTPException(409, "没有待修复的验收项。")
    rebuild = any(issue["action"] == "rebuild" for issue in issues)
    return {"sourceId": source["id"], "issues": issues, "rebuild": files if rebuild else [],
            "reuse": [] if rebuild else files}


def static_repair_plan(source, params, checksum):
    result = source.get("result") or {}
    manifest = source["plan"].get("parallelBuild") or {}
    assembly = manifest.get("assembly")
    blocked = source.get("projectBlock") if source["status"] in ("failed", "interrupted") else None
    if (source["kind"] != "solidworks_mcp" or not assembly or assembly.get("motions")
            or source["plan"].get("motionTask") or not blocked and (
                source["status"] != "completed" or not result.get("assemblyReference"))):
        raise HTTPException(409, "请从静态工程的验收或中断记录生成修复工单。")
    if not blocked:
        verify_receipts(source["plan"], result, checksum)
    plan = recovery_plan(source, params, "repair" if blocked else "inspect", checksum)
    project = plan["mechanicalProject"]
    inputs = project["inputs"]
    versions = ({p["id"]: p["digest"] for p in blocked["parts"]} if blocked
                else {**result["componentVersions"], "_assembly": result["assemblyReference"]["digest"]})
    if any(ref["changed"] or ref["digest"] != versions.get(key)
           for key, ref in inputs.items() if not blocked or key != "_assembly"):
        raise HTTPException(409, "文件与验收时的版本不一致，请先重新验收。")

    jobs = {p["id"]: p for p in manifest["parts"]}
    jobs["_assembly"] = assembly
    interfaces = {item["requirement"] for item in assembly.get("interfaces", [])}
    parameters = plan.get("modelRequirements", {}).get("parameters", [])
    by_id = {p["id"]: p for p in parameters}
    issues, rebuild = [], set()

    def target(row):
        if row.get("frame") == "assembly" or row.get("id") in interfaces:
            return "_assembly"
        for name in (row.get("document"), row.get("target")):
            if not name:
                continue
            matches = [key for key, job in jobs.items() if any(
                PureWindowsPath(name).name.casefold() == alias.casefold()
                for alias in (key, job["filename"], PureWindowsPath(job["filename"]).stem,
                              *job.get("targets", []), PureWindowsPath(inputs.get(key, {}).get("path", "")).name))]
            if len(matches) == 1:
                return matches[0]
        matches = [key for key, ref in inputs.items() if any(
            row.get("id") in f.get("requirements", []) for f in ref.get("featureLocators", []))]
        return matches[0] if len(matches) == 1 else None

    def record(row, failed):
        key = target(row)
        detail = row.get("detail", "")
        spec = by_id.get(row.get("id"))
        if (failed and (row.get("rule") or {}).get("op") == "component_group_count"
                and len(row.get("evidence", [])) > 1 and any(
                    len(job.get("instance_groups", [])) > 1 and job["id"] in {i.get("part") for i in row["evidence"]}
                    for job in manifest["parts"])):
            failed = False
            detail = "同一零件有多个实例组，先按已保存的原点和组别复核数量。"
        if spec and not spec.get("checklist") and hole_pattern_operation(spec["parameter"]):
            rule = compile_rule(spec, parameters)
            if rule["op"] in HOLE_PATTERNS and rule["op"] != (row.get("rule") or spec.get("rule", {})).get("op"):
                # Legacy reports compared individual bore diameters or point lists to pattern dimensions.
                spec["rule"] = rule
                failed = False
                detail = "旧读数未测量孔阵列，按孔轴心重新计算，保留原规格。"
        if failed and key:
            rebuild.add(key)
        elif failed:
            detail = "未唯一定位问题文件，先复测。" + (detail or "")
        issues.append({**{k: row[k] for k in ("id", "parameter", "specification", "actual", "unit", "target")
                          if k in row},
                       "document": jobs[key]["filename"] if key else row.get("document"),
                       "part": key, "action": "rebuild" if failed and key else "recheck", "detail": detail,
                       "features": [f["feature"] for f in inputs.get(key, {}).get("featureLocators", [])
                                    if row.get("id") in f.get("requirements", [])]})

    if blocked:
        for key, job in jobs.items():
            if key not in inputs:
                state = source.get("parallelProgress", {}).get(key, {})
                record({"id": key, "document": job["filename"], "parameter": "补建未交付模型",
                        "detail": state.get("error") or blocked.get("detail") or source.get("error")}, True)
        if not rebuild:
            record({"id": "_assembly", "document": assembly["filename"], "parameter": "恢复总装验收",
                    "detail": source.get("error")}, False)
    report = {"requirementAcceptance": blocked["rows"]} if blocked else result
    for row, failed in inspection_issues(report, assembly["filename"]):
        record(row, failed)
    if not issues:
        raise HTTPException(409, "未找到未通过或待复测的验收项。")
    if rebuild:
        rebuild.add("_assembly")
        project["mode"] = "repair"
    else:
        project["mode"] = "inspect"
    for key in rebuild:
        inputs.pop(key, None)
    for ref in inputs.values():
        ref.pop("inspectionDigest", None)
        ref.pop("inspection", None)
    plan["staticRepair"] = {"sourceId": source["id"], "issues": issues,
                            "rebuild": [job["filename"] for key, job in jobs.items() if key in rebuild],
                            "reuse": [job["filename"] for key, job in jobs.items() if key in inputs]}
    plan["outputTitle"] = "静态修复 · " + manifest["output_title"]
    project["revision"] = revision(plan, params)
    return plan
