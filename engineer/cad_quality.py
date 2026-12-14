"""Score a dedicated regression database against a predeclared request manifest."""
import argparse
import asyncio
import math
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_plan_audit import request_rows, verify_dwg
from cad_coverage import read_saved_geometry
from engineering_tasks import digest


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    route: Literal["create", "report", "revision", "excel"]
    expect: Literal["deliver", "blocked", "rejected"]
    source: str | None = None
    sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    stage: str | None = None
    http: int | None = Field(default=None, ge=400, le=499)
    cells: list[str] = Field(default_factory=list)
    measurements: dict[str, float] = Field(default_factory=dict)
    radii: dict[str, float] = Field(default_factory=dict)
    circles: dict[str, tuple[float, float, float]] = Field(default_factory=dict)
    contains: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check(self):
        if self.contains and (self.route != "report" or self.expect != "deliver"):
            raise ValueError("正文检查仅适用于报告交付")
        if (self.measurements or self.radii or self.circles) and (self.route == "report" or self.expect != "deliver"):
            raise ValueError("几何检查仅适用于图纸交付")
        if self.expect == "deliver":
            if self.stage or self.http or self.cells:
                raise ValueError("交付用例不应填写拒绝条件")
        elif not self.stage or not self.http or bool(self.cells) != (self.expect == "blocked"):
            raise ValueError("拒绝须指定阶段和状态码，绑定拦截还须列明单元格")
        return self


def verdict(case, rows, tasks, source_id=None):
    """A later rejection must never conceal a previous unsafe acceptance."""
    positive = case.expect == "deliver"
    if not positive and (tasks or any(r.get("tasks") or r["outcome"] in ("planned", "delivered") for r in rows)):
        return "漏拦截"
    if not rows:
        return "缺少请求记录"
    if positive and any(r["outcome"] in ("blocked", "rejected") for r in rows):
        return "误拒绝"
    if any(r["outcome"] in ("error", "cancelled", "running") for r in rows):
        return "系统异常或未完成"
    if len(rows) != 1:
        return "多轮请求需复核"
    row = rows[0]
    if row["route"] != case.route:
        return "路由错误"
    if case.source and (not source_id or row.get("sourceTask") != source_id):
        return "来源版本错误"
    if case.sha256 and (row.get("sha256") != [case.sha256] or row.get("attachmentCount") != 1):
        return "附件不匹配"
    if not positive:
        if (row["outcome"] != case.expect or row.get("stage") != case.stage or row.get("http") != case.http
                or sorted(row.get("cells", [])) != sorted(case.cells)):
            return "拦截原因不符"
        return "正确拦截"
    if row["outcome"] != "planned" or len(tasks) != 1 or row.get("tasks") != [tasks[0]["id"]]:
        return "建单异常"
    task = tasks[0]
    if task["kind"] != ("wps" if case.route == "report" else "create"):
        return "任务类型错误"
    if case.source:
        link = "cadReportSource" if case.route == "report" else "revisionBase"
        if (task["plan"].get(link) or {}).get("taskId") != source_id:
            return "来源版本错误"
    if not (task["status"] == "completed" and task.get("confirmedAt") and task.get("attempt") == 1
            and (task.get("result") or {}).get("verified") is True):
        return "执行或验收异常"
    return "交付通过"


def verified_digest(database, task):
    try:
        record = json.loads((database.parent / (task["id"] + ".result.json")).read_text(encoding="utf8"))
        output = Path(task["result"]["savedPath"])
        archive = Path(record["file"])
        if output.is_symlink() or archive.is_symlink() or not output.is_file() or not archive.is_file():
            return None
        if digest(output) == record["digest"] == digest(archive):
            return record["digest"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


async def check_content(case, task):
    path = Path(task["result"]["savedPath"])
    if case.contains:
        from docx import Document
        paragraphs = [p.text for p in Document(path).paragraphs]
        source = task["plan"]["cadReportSource"]["sha256"]
        for phrase in [*case.contains, source[:16]]:
            if not any(phrase in line for line in paragraphs):
                return "报告缺少预期内容 " + phrase
    if case.measurements or case.radii or case.circles:
        state, detail = await verify_dwg(task)
        if state != "passed":
            return "图纸复核失败 " + detail
        handles = dict(task["result"]["geometryHandles"])
        saved = await read_saved_geometry(path, set(handles.values()))
        for field, checks in (("measurement", case.measurements), ("radius", case.radii)):
            for key, expected in checks.items():
                value = saved.get(handles.get(key), {}).get(field)
                if value is None or not math.isclose(value, expected, abs_tol=1e-6, rel_tol=0):
                    return f"{key} 的 {field} 不符，预期 {expected:g}，实测 {value}"
        for key, expected in case.circles.items():
            circle = saved.get(handles.get(key), {})
            values = [*circle.get("center", [])[:2], circle.get("radius")]
            if len(values) != 3 or any(v is None or not math.isclose(v, e, abs_tol=1e-6, rel_tol=0)
                                       for v, e in zip(values, expected)):
                return f"圆心或半径不符 {key}，预期 {expected}，实测 {values}"
    return "交付通过"


async def evaluate(database, manifest):
    cases = [Case.model_validate(item) for item in json.loads(manifest.read_text(encoding="utf8"))]
    ids = set()
    for case in cases:
        if case.id in ids or (case.source and case.source not in ids):
            raise ValueError("用例 ID 须唯一，来源须引用前面的用例")
        ids.add(case.id)
    if not cases:
        raise ValueError("基准不能为空")
    rows, tasks = defaultdict(list), defaultdict(list)
    scopes = set()
    for row in request_rows(database):
        owner, thread, key = row["group"]
        scopes.add((owner, thread))
        rows[key].append(row)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        # Look up actual tasks independently, even if a rejection didn't return a task ID.
        for owner, thread, key, raw in db.execute("SELECT owner,thread,request_key,document FROM tasks"):
            scopes.add((owner, thread))
            tasks[key.partition(":")[2]].append(json.loads(raw))
    if len(scopes) > 1:
        raise ValueError("请使用单一用户、单一对话的隔离回归库")
    results, hashes, paths = {}, {}, set()
    for case in cases:
        key = case.id
        parent = tasks.get(case.source, [])
        source_id = parent[0]["id"] if len(parent) == 1 else None
        status = verdict(case, rows[key], tasks[key], source_id)
        if status == "交付通过":
            task = tasks[key][0]
            checksum = verified_digest(database, task)
            link = task["plan"].get("cadReportSource") or task["plan"].get("revisionBase") or {}
            if not checksum:
                status = "文件缺失或摘要不符"
            elif case.source and (case.source not in hashes or link.get("sha256") != hashes[case.source]):
                status = "来源摘要不符"
            else:
                path = Path(task["result"]["savedPath"]).resolve()
                if path in paths:
                    status = "复用了交付路径"
                else:
                    paths.add(path)
                    hashes[key] = checksum
                    try:
                        status = await check_content(case, task)
                    except Exception as exc:
                        status = f"无法读取交付内容 {type(exc).__name__}"
        results[key] = status
    for extra in sorted((rows.keys() | tasks.keys()) - ids):
        results[extra] = "计划外记录"
    return cases, results


def summarize(cases, results):
    for key, status in results.items():
        print(key, status)
    counts = Counter(results.values())
    positive = sum(c.expect == "deliver" for c in cases)
    negative = len(cases) - positive
    if positive:
        print(f"应交付 {positive}，通过 {counts['交付通过']}，误拒绝 {counts['误拒绝']}/{positive}")
    if negative:
        print(f"应拦截 {negative}，正确拦截 {counts['正确拦截']}，漏拦截 {counts['漏拦截']}/{negative}")
    return counts["交付通过"] + counts["正确拦截"] == len(results) == len(cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        passed = summarize(*asyncio.run(evaluate(args.database, args.manifest)))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    raise SystemExit(0 if passed else 1)
