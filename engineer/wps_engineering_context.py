"""Read-only, conversation-scoped inputs for the WPS planner."""
from collections import Counter
import json
import os
from pathlib import Path
import re

from starlette.exceptions import HTTPException

from engineering_tasks import digest

ENGINEERING = {"create", "modify", "solidworks", "solidworks_mcp"}


def library_template(root, template_id):
    library = Path(os.environ.get("WPS_TEMPLATE_ROOT") or root / "templates").resolve()
    folder = library / str(template_id)
    source, metadata = folder / "source.docx", folder / "metadata.json"
    try:
        for file in (source, metadata):
            if file.resolve(strict=True).parent != folder or file.is_symlink():
                raise ValueError
        info = json.loads(metadata.read_text(encoding="utf8"))
        if info["id"] != str(template_id) or not 0 < source.stat().st_size <= 12_000_000:
            raise ValueError
        return source, str(info["title"])[:100]
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise HTTPException(404, "指定的 WPS 模板不可用，请重新引用。") from exc


def title(task):
    plan, result = task["plan"], task.get("result") or {}
    return plan.get("outputTitle") or result.get("filename") or task["kind"]


def _parent(task):
    plan = task["plan"]
    return ((plan.get("revisionBase") or {}).get("taskId")
            or (plan.get("mechanicalProject") or {}).get("parent")
            or (plan.get("staticRepair") or {}).get("sourceId"))


def select_tasks(body, tasks, request):
    """STORE.list supplies newest-first records. Never follow cross-thread IDs."""
    allowed = [t for t in tasks if t["owner"] == str(body.user_id) and t["thread"] == body.thread_id
               and t["kind"] in ENGINEERING | {"wps"} and t["status"] in {"completed", "failed"}]
    ids = body.wps_context.taskIds if body.wps_context else []
    index = {t["id"]: t for t in allowed}

    def history(selected):
        if not re.search("复验|复测|初验|整改|前后对比", request):
            return selected
        found = {t["id"]: t for t in selected}
        for task in selected:
            while (parent := _parent(task)) in index and parent not in found and len(found) < 8:
                task = index[parent]
                found[parent] = task
        return list(found.values())

    if ids:
        if any(str(i) not in index for i in ids):
            raise HTTPException(404, "引用任务不可用，请从当前对话重新选择。")
        return history([index[str(i)] for i in dict.fromkeys(ids)])
    candidates = [t for t in allowed if t["kind"] in ENGINEERING]
    if re.search(r"SolidWorks|模型|三维|装配体", request, re.I) and not re.search("CAD|图纸", request, re.I):
        candidates = [t for t in candidates if t["kind"].startswith("solidworks")]
    elif re.search(r"AutoCAD|DWG|CAD图纸", request, re.I):
        candidates = [t for t in candidates if t["kind"] in {"create", "modify"}]
    named = [t for t in candidates if title(t).casefold() in request.casefold() or t["id"] in request]
    if not named and not re.search(r"刚才|最近|上次|当前|前面|任务单|验收|模型|工程图|图纸|复验", request):
        return []
    matches = named or candidates
    if re.search("复验|复测|整改", request):
        parents = {_parent(t) for t in matches}
        matches = [t for t in matches if t["id"] not in parents]
    if len(matches) > 1:
        if not named and re.search("刚才|最近一次|上一份", request):
            return history(matches[:1])
        raise HTTPException(409, "有多个可能的工程来源，请在 WPS 文档引用中选择任务：" +
                            "、".join(f"{title(t)} · {t['id'][:8]}" for t in matches[:4]))
    return history(matches)


def _rows(values):
    return (v for v in values if isinstance(v, dict)) if isinstance(values, list) else ()


def _fields(row, names):
    return {k: row[k] for k in names.split() if k in row}


def _facts(task):
    plan, result = task["plan"], task.get("result") or {}
    for key, row in (plan.get("acceptanceSources") or {}).items():
        if isinstance(row, dict):
            yield "验收要求", f"plan.acceptanceSources.{key}", _fields(
                row, "id label kind expected unit tolerance source")
    for field in ("designBasis", "radialPart"):
        if plan.get(field):
            value = plan[field]
            if field == "designBasis" and isinstance(value, dict):
                value = _fields(value, "inputs assumptions")
            yield "设计依据", "plan." + field, value
    for key, values in (("requirements", plan.get("requirements")),
                        ("modelRequirements", (plan.get("modelRequirements") or {}).get("parameters")),
                        ("parameters", task.get("parameters"))):
        for i, row in enumerate(_rows(values)):
            yield "任务要求", f"plan.{key}[{i}]", _fields(row, "id target parameter name value specification expected unit source")
    for key in ("requirements", "requirementAcceptance", "drawingChecks"):
        for i, row in enumerate(_rows(result.get(key))):
            item = _fields(row, "id kind target parameter specification expected actual unit document passed status message source step")
            snapshots = {e["snapshot"] for e in _rows(row.get("evidence")) if e.get("snapshot")}
            if snapshots:
                item["snapshots"] = sorted(snapshots)
            yield "数字验收", f"result.{key}[{i}]", item
    for i, check in enumerate(_rows(result.get("modelChecks"))):
        record = check.get("result") or {}
        if not isinstance(record, dict):
            continue
        data = _fields(record, "verdict status message")
        data.update(step=check.get("step"), document=Path(check.get("document") or "").name,
                    digest=(check.get("evidence") or {}).get("digest"))
        yield "模型校核", f"result.modelChecks[{i}]", data
        for j, row in enumerate(_rows(record.get("checks"))):
            yield "模型校核项", f"result.modelChecks[{i}].checks[{j}]", {**data, **_fields(
                row, "name expected actual tolerance unit passed")}
        if record.get("measured"):
            yield "模型读取", f"result.modelChecks[{i}].measured", record["measured"]
    for key in ("drawingReadback", "volumeMm3", "boundingBoxMm", "measuredProfile",
                "projectAcceptance", "motionAcceptance", "deliveryAcceptance", "verified"):
        if result.get(key) is not None:
            yield "数字结果", "result." + key, {key: result[key]}


def _artifacts(task):
    result = task.get("result") or {}
    folder = task["plan"].get("outputFolder")
    if not folder:
        return
    root = Path(folder).resolve()
    versions = {**(result.get("modelSnapshots") or {}), **(result.get("modelVersions") or {})}
    versions.update({v["path"]: v.get("digest") for v in _rows(result.get("modelAcceptanceFiles")) if v.get("path")})
    for filename in dict.fromkeys([result.get("savedPath"), *(result.get("files") or []), *versions]):
        if not filename:
            continue
        path = Path(filename)
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".pdf", ".docx", ".dwg", ".sldprt", ".sldasm", ".slddrw"}:
            continue
        expected = versions.get(filename)
        if not expected and filename == result.get("savedPath") and path.suffix.lower() in {".sldprt", ".sldasm"}:
            expected = (result.get("modelDelivery") or {}).get("digest")
        item = {"file": path.name, "expectedDigest": expected, "state": "文件不可用"}
        try:
            resolved = path.resolve(strict=True)
            if not path.is_symlink() and resolved.is_relative_to(root) and resolved.is_file():
                actual = digest(resolved)
                state = ("版本一致" if actual == expected else "版本冲突") if expected else "仅当前快照"
                item.update(state=state, digest=actual)
        except OSError:
            pass
        yield item


def _lines(category, locator, value):
    """Keep structured measurements intact, even for large CAD requirement arrays."""
    line = json.dumps([category, locator, value], ensure_ascii=False)
    if len(line) <= 3500:
        yield line
    elif isinstance(value, dict):
        for key, part in value.items():
            yield from _lines(category, f"{locator}.{key}", part)
    elif isinstance(value, list):
        for i, part in enumerate(value):
            yield from _lines(category, f"{locator}[{i}]", part)
    elif isinstance(value, str):
        for start in range(0, len(value), 1200):
            yield json.dumps([category, f"{locator} 字符偏移 {start}", value[start:start+1200]], ensure_ascii=False)
    else:
        yield line


def evidence_sources(tasks):
    sources = []
    for i, task in enumerate(tasks, 1):
        project = task["plan"].get("mechanicalProject") or {}
        data = {"taskId": task["id"], "revision": task["revision"], "kind": task["kind"],
                "status": task["status"], "updatedAt": task.get("updatedAt"),
                "parameterVersion": task.get("parameterVersion"), "outdated": bool(task.get("outdated")),
                "parent": _parent(task), "project": _fields(project, "id mode revision generation"),
                "artifacts": list(_artifacts(task))}
        facts = list(_facts(task))
        if task["kind"] == "wps":
            plan = task["plan"]
            for field in ("documentSections", "reportRows", "replacements"):
                for index, row in enumerate(_rows(plan.get(field))):
                    facts.append(("旧文档参考，非本次事实", f"{field}[{index}]", _fields(
                        row, "heading paragraphs item finding status section new_text")))
        if task["status"] == "failed":
            facts.insert(0, ("任务失败，不可判为合格", "error", str(task.get("error") or "")[:400]))
        pages, lines, size = [], [], 0
        evidence_lines = (line for fact in facts for line in _lines(*fact))
        data["recordCounts"] = dict(Counter(category for category, _, _ in facts))
        for line in evidence_lines:
            if lines and size + len(line) > 3500:
                pages.append(lines)
                lines, size = [], 0
            lines.append(line)
            size += len(line)
        pages.append(lines)
        data["pageIndex"] = [list(dict.fromkeys(json.loads(line)[0] for line in page)) for page in pages]
        for page, lines in enumerate(pages, 1):
            sources.append({"id": f"E{i}.{page}", "path": f"{title(task)} · {task['id'][:8]}",
                            "section": f"任务修订 {task['revision']} · 记录 {page}/{len(pages)}",
                            "text": "\n".join(lines) or "没有可读取的检查记录。",
                            "evidence": data if page == 1 else {"taskId": task["id"], "kind": task["kind"],
                                                                    "revision": task["revision"]}})
    return sources
