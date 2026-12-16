"""Read-only local CAD history audit. No model calls, AutoCAD, or file publication."""

import argparse
import asyncio
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from cad_revision_checks import revision_summary, verify_revision
from cad_coverage import read_saved_geometry
from cad_geometry_checks import check_geometry, compiled_geometry
from cad_relations import RELATION_KINDS, evaluate_relation, native_dimension_checks, relation_outputs
from cad_request_trace import trace_rows
from cad_request_evidence import assess_request
from cad_plan import CadPlanV2, normalize_plan


REVISION_TOOLS = {"revise_drawing_plan", "revise_obround_slots", "resize_hosted_opening", "revise_linked_holes"}


def planning_outcome(events, *, revision=False):
    """Classify actual tool submissions independently of the DWG result."""
    tools = REVISION_TOOLS if revision else {"create_drawing", "patch_drawing_draft"}
    attempts = [event for event in events if event.get("name") in tools]
    if any(event.get("name") in {"clarify_cad", "clarify_workflows"} and event.get("status") == "done"
           for event in events):
        return "待澄清"
    if not attempts:
        return "无提交记录"
    if attempts[0].get("status") == "done":
        return "首次通过"
    if any(event.get("status") == "done" for event in attempts[1:]):
        return "修正后通过"
    return "未通过"


def planning_events(task):
    runs = task.get("activityRuns") or {}
    if isinstance(runs, list):
        runs = {run["id"]: run for run in runs}
    return runs.get("planning", {}).get("events", [])


def first_submission(task):
    events = planning_events(task)
    return next((event["status"] for event in events if event.get("name") == "create_drawing"), "unknown")


def linked_checks(task):
    """Count only checks actually present in the submitted task and its saved result."""
    results = {(item["kind"], item.get("id")): item.get("passed")
               for item in (task.get("result") or {}).get("requirements", [])}
    checks = []
    for rule in task["plan"].get("requirements", []):
        name = rule.get("id") or ""
        expected = rule.get("expected", {})
        if rule["kind"] == "generated_geometry" and name.startswith(("design:", "pattern:", "projection:", "section_mark:", "section_profile:")):
            size = len(expected["entities"])
        elif rule["kind"] in {"dimension_chain_relation", "axis_layout_relation", "request_measurement_relation"}:
            size = len(expected["ids"])
        elif rule["kind"] == "detail_diameter_relation":
            size = 2
        elif rule["kind"] == "concentric_relation":
            size = len(expected["circles"])
        elif rule["kind"] in {"feature_diameter", "feature_dimension", "feature_geometry"} and "members" in expected:
            size = len(expected["members"])
        else:
            continue
        passed = results.get((rule["kind"], name))
        status = "通过" if passed is True else "未通过" if passed is False else "未回读"
        checks.append(f"{name or rule['target']}（{size} 个图元，{status}）")
    return checks


async def verify_dwg(task):
    """Re-evaluate recorded geometric relations with the original output-to-handle mapping."""
    result = task.get("result") or {}
    rules = [rule for rule in task["plan"].get("requirements", []) if rule["kind"] in RELATION_KINDS]
    plan = task["plan"]
    geometry_rules = [rule for rule in task["plan"].get("requirements", [])
                      if rule["kind"] == "request_coverage" and "geometry" in rule["expected"]]
    if not result.get("verified"):
        return "unavailable", "无保存记录或无几何关系规则"
    if "geometryHandles" not in result:
        return "unavailable", "旧任务缺少图元句柄映射"
    path = Path(result.get("savedPath") or "")
    if not path.is_file():
        return "unavailable", "找不到已发布的 DWG"
    try:
        mapping = dict(result["geometryHandles"])
        missing = []
        if plan.get("calls") and plan.get("callOutputs"):
            facts = compiled_geometry(plan["calls"], plan["callOutputs"])
            owners = dict(zip(plan["callOutputs"], plan.get("callViews") or []))
            for rule in native_dimension_checks(facts, owners, rules, (plan.get("planV2") or {}).get("unit", "")):
                if rule["target"] in mapping:
                    rules.append(rule)
                else:
                    missing.append(rule["target"])
        contract = plan.get("revisionCheck")
        if not (rules or geometry_rules or missing or contract):
            return "unavailable", "无几何关系规则"
        outputs = {key for rule in rules for key in relation_outputs(rule)
                   if key not in rule.get("reference_geometry", {})}
        outputs.update(key for rule in geometry_rules for key in rule["expected"]["geometry"]["outputs"].values() if key)
        if contract:
            outputs.update(contract["after"])
        handles = {mapping[key] for key in outputs}
        if len(handles) != len(outputs):
            return "failed", "多个几何输出指向同一句柄"
        saved = await read_saved_geometry(path, handles)
        if contract:
            comparison = await verify_revision(contract, plan["revisionBase"], mapping, saved)
        facts = {key: saved.get(mapping[key], {}) for key in outputs}
        failures = []
        for feature in (plan.get("planV2") or {}).get("features", []):
            if feature["kind"].casefold() != "door_opening":
                continue
            count = feature["geometry"].get("leaf_count", feature.get("properties", {}).get("leaf_count", 1))
            if count == 2:
                required = [f"{feature['id']}.{part}" for part in ("leaf", "swing", "leaf_2", "swing_2")]
                if any(not facts.get(key) for key in required):
                    failures.append(f"{feature['id']} 声明双开，缺少两扇门及两条开启弧的完整证据")
        for rule in rules:
            passed, detail = evaluate_relation(rule, facts)
            if not passed:
                failures.append(f"{rule['id']} {detail}")
        for rule in geometry_rules:
            passed, expected, actual = check_geometry(rule["expected"]["geometry"], facts)
            if not passed:
                failures.append(f"{rule['source']} 预期 {expected}，实测 {actual}")
    except (KeyError, IndexError, TypeError, ValueError, OSError, TimeoutError, RuntimeError) as exc:
        return "failed", f"无法复核图元或句柄 {exc}"
    if failures:
        return "failed", "；".join(failures)
    detail = f"{len(rules)} 项几何关系通过"
    if geometry_rules:
        detail += f"，{len(geometry_rules)} 项原始几何要求通过"
    if contract:
        detail += "，" + revision_summary(comparison)
        if comparison["status"] != "passed":
            return "unavailable", detail
    if missing:
        return "unavailable", detail + "，旧任务缺少线性尺寸句柄 " + "、".join(missing)
    return "passed", detail


def print_trace(task):
    trace = task["plan"].get("requestTrace")
    if not trace:
        print("  历史任务未记录完整原文，无法判断遗漏，仅列已绑定规则")
        trace = {"review": [], "inheritedMissing": False}
    labels = {"request": "原始要求", "document": "资料要求", "model": "模型关联", "manual": "人工核对"}
    rows = list(trace_rows(task))
    independent = [r for r in rows if r["origin"] in {"request", "document"}]
    if task["plan"].get("requestTrace"):
        print(f"  需求追踪 · 独立规则 {len(independent)} 项，保存通过 {sum(r['passed'] is True for r in independent)} 项，"
              f"未独立核对原文 {len(trace['review'])} 段")
    if evidence := assess_request(task["plan"], task.get("result")):
        print("  逐条需求核对", evidence["counts"])
    if trace["inheritedMissing"]:
        print("    来源版本缺少原文记录")
    for item in trace["review"]:
        print(f"    待核对 · 第 {item['message']} 次请求 · {item['text']}")
    handles = dict((task.get("result") or {}).get("geometryHandles", []))
    for row in rows:
        state = {True: "规则通过", False: "规则未通过"}.get(row["passed"], "未核实")
        objects = "、".join(f"{key} #{handles[key]}" if key in handles else key for key in row["outputs"])
        print(f"    {labels[row['origin']]} · {row['source']} · {row['id'] or row['kind']} · {state}",
              objects, row["actual"] if row["actual"] is not None else "")


def request_rows(database, after=0, limit=None):
    """Request cursor is independent of tasks. A refused request has no task row."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cad_requests'").fetchone():
            return []
        db.execute("BEGIN")
        rows = db.execute("""SELECT id,owner,thread,request_key,document FROM cad_requests
                             WHERE id>? ORDER BY id DESC LIMIT ?""", (after, limit or -1)).fetchall()
        result = []
        for cursor, owner, thread, key, raw in reversed(rows):
            entry = json.loads(raw)
            tasks = []
            for task_id in entry.get("tasks", []):
                row = db.execute("SELECT document FROM tasks WHERE id=? AND owner=? AND thread=?",
                                 (task_id, owner, thread)).fetchone()
                if row:
                    task = json.loads(row[0])
                    saved = task.get("result") or {}
                    tasks.append(dict(id=task_id, status=task["status"], confirmed=bool(task.get("confirmedAt")),
                                      attempts=task.get("attempt", 0), verified=saved.get("verified"),
                                      file=Path(saved.get("savedPath") or "").name))
            result.append({**entry, "cursor": cursor, "group": (owner, thread, key), "linked": tasks})
        return result


def audit_requests(rows):
    routes = {"excel": "表格修订", "report": "图纸报告", "create": "新建规划", "revision": "关联修订", "cad": "其他制图"}
    labels = {"planned": "已建单", "blocked": "缺少几何绑定，整批拦截", "rejected": "请求被拒，待核对",
              "error": "系统异常", "running": "未结束", "cancelled": "已取消", "clarification": "待澄清",
              "no_plan": "未建单", "delivered": "直接交付"}
    groups = {}
    for row in rows:
        groups.setdefault(row["group"], []).append(row)
        route = row["route"]
        stage = row.get("stage", "")
        detail = " ".join(row.get("cells", []))
        if route in ("create", "revision"):
            detail = planning_outcome(row.get("events", []), revision=route == "revision")
        print(row["cursor"], row["group"][2], routes[route], labels[row["outcome"]], stage, detail,
              row.get("http", ""), row.get("error", ""), " ".join(row.get("sha256", [])),
              "来源任务 " + row["sourceTask"] if row.get("sourceTask") else "")
        for task in row["linked"]:
            print("  ", task["id"], task["status"], "已确认" if task["confirmed"] else "未确认",
                  "执行", task["attempts"], "校验", task["verified"], task["file"])
    print("请求记录", len(rows), "独立请求", len(groups), "各轮结果", dict(Counter(r["outcome"] for r in rows)))
    for route, label in routes.items():
        batch = [items for items in groups.values() if items[0]["route"] == route]
        if not batch:
            continue
        final = [items[-1] for items in batch]
        plans = [r for r in final if r["outcome"] == "planned"]
        completed = sum(bool(r["linked"]) and len(r["linked"]) == len(r["tasks"])
                        and all(t["status"] == "completed" and t["verified"] for t in r["linked"])
                        for r in plans)
        other = Counter(labels[r["outcome"]] for r in final if r["outcome"] != "planned")
        print(label, f"独立请求 {len(batch)}，建单 {len(plans)}",
              f"已建单中完成并校验 {completed}/{len(plans)}" if plans else "", dict(other) if other else "")
        if route in ("create", "revision"):
            counts = Counter(planning_outcome(items[0].get("events", []), revision=route == "revision")
                             for items in batch)
            print(f"  首轮首次提交通过 {counts['首次通过']}/{len(batch)}", dict(counts))


def startup_attempts(task):
    """Count execution runs, not the second connection used to display the published DWG."""
    runs = task.get("activityRuns") or {}
    for run in runs.values() if isinstance(runs, dict) else runs:
        if run.get("id") == "planning":
            continue
        events = [e for e in run.get("events", []) if e.get("kind") == "mcp"]
        start = next((e for e in events if e.get("name") == "acad_start"), None)
        if not start:
            continue
        mode = {"launch": "冷启动", "reuse": "复用", "wait": "等待已有进程"}.get(start.get("cadStartup"), "未知")
        adds = [e for e in events if e.get("name") == "drawing_new"]
        yield mode, start, len(adds), run.get("status")


def checkpoint(database):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT coalesce(max(rowid), 0) FROM tasks").fetchone()[0]


def audit(database, limit, after=None, expected=None, verify=False, report=None):
    sections = []
    startups = Counter()
    current = Counter()
    first, replay, saved = Counter(), Counter(), Counter()
    threads = Counter()
    outcomes = {"新建": Counter(), "关联修订": Counter()}
    query = """SELECT document FROM tasks
               WHERE json_extract(document, '$.kind') = 'create'
                 AND json_extract(document, '$.plan.planV2.plan_version') = 2
               AND rowid > ? ORDER BY rowid DESC LIMIT ?"""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for (document,) in db.execute(query, (after or 0, limit if after is None else -1)):
            task = json.loads(document)
            payload = task["plan"]
            for attempt, (mode, start, count, state) in enumerate(startup_attempts(task), 1):
                startups[(mode, state)] += 1
                if after is not None:
                    print("  AutoCAD", payload.get("outputTitle") or task["id"], f"连接记录 {attempt}", mode,
                          "启动 PID", start.get("cadLaunchPid", "—"), "连接", start.get("status"),
                          "新建调用", count, "执行", state)
            result = task.get("result") or {}
            revision = bool(payload.get("revisionBase"))
            outcome = "表格直接重编译" if payload.get("excelRevision") else planning_outcome(planning_events(task), revision=revision)
            outcomes["关联修订" if revision else "新建"][outcome] += 1
            if not revision:
                status = first_submission(task)
                first[status] += 1
                if task.get("thread"):
                    threads[task["thread"]] += 1
            if after is not None:
                title = payload.get("outputTitle") or task["id"]
                print(title, "关联修订" if revision else f"首次提交 {status}", "任务状态", task["status"])
                if checks := linked_checks(task):
                    print("  关联验收", "、".join(checks))
                print_trace(task)
                layout = next((item for item in result.get("requirements", [])
                               if item.get("id") == "__auto_layout"), {})
                if layout.get("passed") is True:
                    print("  排版验收 通过")
                elif layout.get("passed") is False:
                    print("  排版验收 未通过", layout.get("actual"))
                else:
                    print("  排版验收 无结果")
            if verify:
                outcome, detail = asyncio.run(verify_dwg(task))
                current[outcome] += 1
                print("  当前 DWG", payload.get("outputTitle") or task["id"], outcome, detail)
            if result.get("verified"):
                checks = result.get("requirements", [])
                saved["verified"] += 1
                saved["with_failed_checks"] += any(item.get("passed") is False for item in checks)
                saved["with_pending_checks"] += any(item.get("passed") is None for item in checks)
            if report:
                from cad_trace_report import task_section
                sections.append(task_section(task, (outcome, detail) if verify else None))
            if payload.get("template"):
                replay["skipped_template"] += 1
                continue
            try:
                # Stored V2 already contains generated sheet annotations and expanded patterns.
                plan = CadPlanV2.model_validate(payload["planV2"])
                normalize_plan(None, plan, layout_annotations=True,
                               sheet_layout=bool(payload.get("geometry", {}).get("sheet")))
            except ValueError as error:
                replay["rejected"] += 1
                print(task["id"], str(error).replace("\n", " ")[:180])
            else:
                replay["compiled"] += 1
    if expected is not None:
        total = sum(first.values())
        if total > expected:
            raise ValueError(f"检测到 {total} 份任务单，超过预期的 {expected} 次测试。请核对起点及无关任务。")
        print(f"首稿通过 {first['done']}/{expected}，未找到任务单 {expected - total}，缺少首稿记录 {first['unknown']}")
    if report:
        from cad_trace_report import write_report
        write_report(report, sections)
        print("需求追踪报告", report.resolve())
    if after is not None and threads:
        print(f"新建任务涉及 {len(threads)} 个对话，其中 {sum(n > 1 for n in threads.values())} 个对话含多份新建任务")
    if verify:
        print("当前文件几何复核", dict(current))
    for (mode, state), count in sorted(startups.items(), key=lambda item: str(item[0])):
        print("AutoCAD 执行记录", mode, state, count)
    for category, counts in outcomes.items():
        if counts:
            print(f"{category}规划（仅已建单）", dict(counts))
    print("首次 create_drawing（仅独立新建单）", dict(first))
    print("当前代码重编译已存计划（不执行绘图）", dict(replay))
    print("历史保存验收（同一任务可有多个标记）", dict(saved))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path,
                        default=Path(__file__).parent / ".data" / "engineering" / "tasks.sqlite3")
    parser.add_argument("--limit", type=int, default=100, help="Latest CAD creation tasks")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--checkpoint", action="store_true", help="Print the current task cursor before testing")
    modes.add_argument("--after", type=int, help="Only include new plans after this cursor, without a limit")
    parser.add_argument("--expected", type=int, help="Number of independent test requests sent after the cursor")
    parser.add_argument("--verify-dwg", action="store_true", help="Recheck recorded geometry against published DWGs")
    parser.add_argument("--report", type=Path, help="Write a new local HTML trace report without overwriting files")
    parser.add_argument("--requests", action="store_true", help="Audit CAD requests including rejections, using a separate request cursor")
    args = parser.parse_args()
    if args.requests:
        if args.report or args.verify_dwg or args.expected is not None:
            parser.error("--requests uses its own cursor. Use task mode for --report, --verify-dwg and --expected")
        rows = request_rows(args.database, args.after or 0, 1 if args.checkpoint else args.limit if args.after is None else None)
        if args.checkpoint:
            print(rows[-1]["cursor"] if rows else 0)
        else:
            audit_requests(rows)
        raise SystemExit(0)
    if args.report and (args.checkpoint or args.report.suffix.lower() != ".html"):
        parser.error("--report requires a new .html path and cannot be combined with --checkpoint")
    if args.expected is not None and (args.after is None or args.expected < 1):
        parser.error("--expected requires --after and a positive number of requests")
    if args.checkpoint:
        print(checkpoint(args.database))
    else:
        try:
            audit(args.database, args.limit, args.after, args.expected, verify=args.verify_dwg, report=args.report)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
