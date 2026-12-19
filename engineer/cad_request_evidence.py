"""Join frozen user inputs to independent evidence. Never score design quality by rule count."""
from collections import Counter, defaultdict
import re
import math

from cad_clause_measurements import measure_clauses
from cad_request_contract import unconditional_groups
from cad_request_trace import trace_rows


def _source_key(row):
    return tuple(row.get(k) for k in ("source", "cell", "source_sha256", "kind", "view", "target"))


def _status(links, saved, complete):
    if not links:
        return "无独立证据"
    if any(link["passed"] is False for link in links):
        return "冲突"
    if any(link.get("missing") for link in links):
        return "缺少验收规则"
    if not complete:
        return "部分关联"
    if not saved:
        return "待实测"
    return "已核实" if all(link["passed"] is True for link in links) else "缺实测证据"


def _literal_spans(message, sources):
    # A repeated phrase does not establish which occurrence a rule is about.
    spans = []
    for source, link in sources:
        for part in source.split("；"):
            if part and message.count(part) == 1:
                start = message.index(part)
                spans.append((start, start + len(part), link))
    return spans


def _clause(row, spans, saved):
    if row.get("withdraws"):
        return "撤销指令", [], []
    if row.get("withdrawnBy"):
        return "已撤销", [], []
    if row.get("needsReview") or row["kind"] == "待确认":
        return "待确认", [], []
    if row["kind"] == "自主决定":
        return "设计自由度", [], []
    text, start = row["text"], row["offset"]
    end = start + len(text)
    # Partition at proof boundaries. Overlaps require every covering rule to pass.
    overlaps = [(max(left,start), min(right,end), link) for left,right,link in spans
                if left < end and right > start]
    if not overlaps:
        return "无独立证据", [], []
    cuts = sorted({start, end} | {p for a,b,_ in overlaps for p in (a,b)})
    links = [link for _,_,link in overlaps]
    parts = []
    rest = list(text)
    for a,b in zip(cuts,cuts[1:]):
        fragment = text[a-start:b-start]
        proofs = [link for left,right,link in overlaps if left <= a and right >= b]
        if proofs:
            rest[a-start:b-start] = " " * (b-a)
        elif re.fullmatch(r"\s*(?:并且|以及|同时|且|并|、)?\s*", fragment) and start < a < b < end:
            rest[a-start:b-start] = " " * (b-a)
            continue
        parts.append(dict(text=fragment, offset=a-start, status=_status(proofs,saved,True),
                          rules=[link["id"] for link in proofs if link.get("id")]))
    explicit_decision = any(link.get("decision") and left == start and right == end
                            for left,right,link in overlaps)
    complete = (explicit_decision or row["kind"] not in ("禁止", "保持")) and bool(re.fullmatch(
        r"\s*(?:验收(?:要求|条件)?\s*[:：]|(?:请)?(?:绘制|画|生成|必须包含|需要))?\s*", "".join(rest)))
    return _status(links, saved, complete), links, parts if not complete or len(parts)>1 else []


def _clause_evidence(plan, result, saved):
    check = plan.get("revisionCheck") or {}
    bindings = check.get("clauses", [])
    if not bindings:
        return {}
    planned = measure_clauses(bindings, check["before"], check["after"], check["unit"])
    recorded = (result or {}).get("revisionComparison", {}).get("clauseMeasurements", [])
    evidence = {}
    for row in planned:
        key = row["clause"]
        expected = row["details"]
        matches = [item["details"] for item in recorded if item["clause"] == key]
        details = matches[0] if saved and len(matches) == 1 else expected
        if saved and (len(matches) != 1 or [(d["name"], d["ids"]) for d in details] !=
                      [(d["name"], d["ids"]) for d in expected]):
            evidence[key] = ("缺实测证据", [])
            continue
        status = ("冲突" if any(d["passed"] is False for d in details) else
                  "缺实测证据" if any(d["passed"] is None for d in details) else
                  "已核实" if saved else "待实测")
        evidence[key] = (status, details)
    return evidence


def _saved_facts(plan, result):
    """Index document bindings against physical DWG measurements by output ID."""
    from cad_plan_contract import pattern_members

    raw = result.get("drawingReadback", {})
    handles = dict(result.get("geometryHandles", []))
    dimensions = [k for k in raw.get("dimensions", []) if k in handles]
    views = Counter(view for key, view in zip(plan.get("callOutputs", []), plan.get("callViews", []))
                    if view and key in handles)
    model = plan.get("planV2") or {}
    groups = pattern_members(model.get("features", []))
    scales = {v["id"]: v.get("scale", 1) for v in model.get("views", [])}
    frames = {f["id"]: scales.get(f.get("view"), 1) for f in model.get("features", [])}
    by_cell = defaultdict(list)
    for fact in plan.get("drawingParameters", []):
        sources = fact.get("evidence", [])
        if len(sources) != 1 or fact.get("status") != "resolved":
            continue
        source = sources[0]
        table = plan.get("parameterTables", {}).get(source.get("path"))
        if (not table or source.get("method") != "excel_cell" or source.get("qualifier") != "exact"
                or not source.get("sha256") or source["sha256"] != table["sha256"]
                or table["numbers"].get(source["location"], {}).get(source["cell"]) != source.get("value")):
            continue
        for binding in fact.get("bindings", []):
            match = re.fullmatch(r"features\.(.+)\.geometry\.diameter", binding["path"])
            if not match or binding["unit"] != model.get("unit"):
                continue
            key = match[1]
            ids = groups.get(key, [key])
            if len({handles.get(k) for k in ids if k in handles}) != len(ids):
                continue
            values = raw.get("diameters", {})
            if any(k not in values or k not in frames for k in ids):
                continue
            measured = [values[k] / frames[k] for k in ids]
            passed = all(math.isclose(v, binding["value"], abs_tol=1e-6, rel_tol=0) for v in measured)
            address = f"{source['location']}!{source['cell']}"
            by_cell[address].append((passed, f"{address} → {key} 组，{len(ids)} 个直径实测 "
                                     + "、".join(f"{v:g}" for v in sorted(set(measured))) + " " + binding["unit"]))
    return dimensions, views, by_cell


def _support_clause(row, facts, result, *, current=True):
    if row["status"] != "无独立证据":
        return
    dimensions, views, by_cell = facts
    text = row["text"].strip()
    proof = []
    if current and re.fullmatch(r"(?:请)?先(?:给我|让我)?确认(?:方案|图纸|任务单)?(?:再执行)?", text) and result.get("manualConfirmation"):
        row.update(status="已核实", records=["执行前人工确认记录 " + result["manualConfirmation"]])
        return
    if dimensions and "原生尺寸" in text:
        proof.append(f"已回读 {len(dimensions)} 个原生尺寸对象")
    if views and any(word in text for word in ("主视图", "剖视图", "放大图", "俯视图")):
        proof.append("各视图已索引图元数 " + "、".join(f"{v} {n} 个" for v, n in views.items()))
    for address, items in by_cell.items():
        if len(items) == 1 and re.search(re.escape(address) + r"(?![A-Za-z0-9])", text):
            passed, note = items[0]
            proof.append(note)
            if not passed:
                row["status"] = "冲突"
    if proof:
        row["records"] = proof if current else ["当前版本回读　" + note for note in proof]
        if row["status"] != "冲突":
            row["status"] = "部分关联"


_REFERENCE = re.compile(r"组件「([^」\n]+)」\s*ID\s*([a-f0-9]{24})")
_TASK_FIRST = re.compile(r"(?:请)?先(?:给我|出|生成|提交|展示|发给我)(?:一份|一个)?(?:工程)?任务单(?:给我)?(?:确认)?")
_USE_REFERENCE = re.compile(r"(?:请)?(?:使用|采用|用|插入)(?:上述|以上|这些|该|这个)组件(完成装配|进行装配|装配)?")


def _component_proof(plan, result, name, cid):
    """Join the pinned library entry to unique saved block references, never by display name alone."""
    resources = [r for r in plan.get("componentResources") or [] if r.get("component_id") == cid]
    if (len(resources) != 1 or not resources[0].get("sha256") or not resources[0].get("block_name")
            or resources[0].get("name") != name):
        return None
    calls, outputs = plan.get("calls", []), plan.get("callOutputs") or []
    if len(calls) != len(outputs):
        return None
    keys = [key for (op, args), key in zip(calls, outputs)
            if op == "component_insert" and args.get("component_id") == cid]
    handles = defaultdict(list)
    handle_counts = Counter()
    for key, handle in result.get("geometryHandles", []):
        handles[key].append(handle)
        handle_counts[handle] += 1
    checks = defaultdict(list)
    for check in result.get("requirements", []):
        if check.get("kind") == "component_placement":
            checks[check.get("id")].append(check)
    rules = []
    for key in keys:
        rid = f"component:{key}"
        if (not key or outputs.count(key) != 1 or len(handles[key]) != 1 or not handles[key][0]
                or handle_counts[handles[key][0]] != 1 or len(checks[rid]) != 1):
            return None
        check = checks[rid][0]
        if check.get("passed") is False:
            return dict(status="冲突", rules=[rid], records=[f"{name} 的图块放置核验未通过"])
        if check.get("passed") is not True or check.get("actual") != resources[0].get("block_name"):
            return None
        rules.append(rid)
    if not keys:
        return None
    return dict(status="已核实", rules=rules,
                records=[f"{name}（ID 尾号 {cid[-6:]}）· DWG 回读 {len(keys)} 个块引用，图块、位置、旋转及比例与任务单一致"])


def _attachment_records(plan, result):
    """Show exact cell measurements for one unambiguous workbook, never certify the whole file."""
    attachments = plan.get("attachmentDigests") or []
    tables = plan.get("parameterTables") or {}
    if len(attachments) != 1 or len(tables) != 1 or plan.get("revisionBase"):
        return []
    source = attachments[0]
    table = tables.get(source.get("path"))
    if not table or not source.get("sha256") or table.get("sha256") != source["sha256"]:
        return []
    _, _, cells = _saved_facts(plan, result)
    return [item for items in cells.values() for item in items]


def link_delivery_records(plan, result, evidence):
    """Enrich only unbound clauses of the current request, including archived UI snapshots."""
    contract = plan.get("requestContract") or {}
    requests = contract.get("requests")
    if (not requests or not requests[-1].get("turns") or contract.get("inheritedMissing")
            or not result.get("verified") or not evidence):
        return evidence
    rows = {row["id"]: row for row in evidence["rows"]}
    updates = {}
    references = defaultdict(dict)
    for clause in (c for group in unconditional_groups(requests[-1]) for c in group):
        key = f"{len(requests)}/{clause['id']}"
        row = rows.get(key)
        text = clause["text"].strip()
        turn = clause["turn"]
        if (not row or row["text"] != clause["text"] or clause["kind"] in ("禁止", "保持")
                or clause.get("withdrawnBy") or clause.get("needsReview")):
            continue
        if (row["status"] in ("无独立证据", "部分关联") and not row.get("rules")
                and re.match(r"^(?:请)?(?:按|根据|按照)(?:上传的)?(?:附件|Excel)", text, re.I)):
            if measurements := _attachment_records(plan, result):
                notes = [note if passed else "直径与绑定值不符 · " + note for passed, note in measurements]
                records = list(dict.fromkeys([*row.get("records", []), *notes]))
                state = "部分关联" if all(ok for ok, _ in measurements) else "冲突"
                if records != row.get("records") or state != row["status"]:
                    updates[key] = dict(status=state, records=records)
        if ref := _REFERENCE.fullmatch(text):
            proof = _component_proof(plan, result, *ref.groups()) if row["status"] == "无独立证据" else None
            references[turn][ref.groups()] = proof
            if proof:
                updates[key] = proof
            continue
        if row["status"] != "无独立证据":
            continue
        if _TASK_FIRST.fullmatch(text) and result.get("manualConfirmation"):
            updates[key] = dict(status="已核实", records=["任务单经人工确认后执行 · " + result["manualConfirmation"]])
        elif use := _USE_REFERENCE.fullmatch(text):
            proofs = references[turn].values()
            if not proofs or not all(p and p["status"] == "已核实" for p in proofs):
                continue
            records = [p["records"][0] for p in proofs]
            if use[1]:
                records.append("已核对组件放置，装配关系和遮挡仍需复核。")
            updates[key] = dict(status="部分关联" if use[1] else "已核实", records=records,
                                rules=[rule for p in proofs for rule in p["rules"]])
    if not updates:
        return evidence
    linked = [{**row, **updates[row["id"]]} if row["id"] in updates else row for row in evidence["rows"]]
    return {**evidence, "rows": linked, "counts": dict(Counter(r["status"] for r in linked))}


def assess_request(plan, result=None):
    contract = plan.get("requestContract")
    if not contract:
        return None
    saved = bool(result and result.get("verified"))
    rules = plan.get("requirements", [])
    checks, docs = defaultdict(list), defaultdict(list)
    dimensions = defaultdict(list)
    for link in trace_rows({"plan": plan, "result": result}):
        if link["ambiguous"]:
            continue
        rule = rules[link["index"]]
        if rule["kind"] == "request_measurement_relation":
            link["decision"] = "decision" in rule["expected"]
            dimensions[rule["expected"]["clause"]].append((rule, link))
        elif link["origin"] == "request":
            checks[rule["source"]].append(link)
        elif link["origin"] == "document":
            docs[_source_key(rule)].append((rule, link))

    absent = dict(missing=True, passed=None, id=None)
    measurements = _clause_evidence(plan, result, saved)
    requests = contract["requests"]
    facts = _saved_facts(plan, result) if saved else None
    reasons = defaultdict(list)
    if len(requests) == 1 and not plan.get("revisionBase") and not contract["inheritedMissing"]:
        for candidate in plan.get("semanticReview", []):
            if candidate.get("status") == "未采纳" and candidate.get("reason"):
                reasons[candidate["clause"]].append(candidate["reason"])
    latest = {(d["source"], d["cell"]): i for i, req in enumerate(requests, 1) for d in req["documents"]}
    rows = []

    def add(key, category, text, state, links=()):
        rows.append(dict(id=key, category=category, text=text, status=state,
                         rules=list(dict.fromkeys(link["id"] for link in links if link["id"]))))

    for i, req in enumerate(requests, 1):
        # Only the original request was compiled by the independent criteria parser.
        sources = []
        if i == 1 and not contract["inheritedMissing"]:
            sources = [(c["source"], link) for c in req["criteria"] for link in checks[c["source"]] or [absent]]
        for j, doc in enumerate(req["documents"], 1):
            key = f"{i}/d{j}"
            if latest[doc["source"], doc["cell"]] != i:
                add(key, "资料", doc["source"], "历史版本")
                continue
            matches = docs[_source_key(doc)]
            links = []
            if len(matches) == 1:
                rule, link = matches[0]
                if rule.get("source_expected") != doc["expected"]:
                    add(key, "资料", doc["source"], "冲突", [link])
                    continue
                links.append(link)
                sources.extend((part, link) for part in rule.get("matched_clauses", []))
            add(key, "资料", doc["source"], _status(links or [absent], saved, True), links)
        spans = _literal_spans(req["turns"][0], sources) if req["turns"] else []
        for row in req["clauses"]:
            local = list(spans) if row["turn"] == 1 else []
            direct = []
            if len(requests) == 1 and not plan.get("revisionBase") and not contract["inheritedMissing"]:
                for rule, link in dimensions.get(row["id"], []):
                    offset = rule["expected"].get("offset", 0)
                    source = rule["source"]
                    if offset < 0 or not source or not row["text"].startswith(source, offset):
                        continue
                    start = row["offset"] + offset
                    local.append((start, start + len(source), link))
                    direct.append(link)
            status, links, parts = _clause(row, local, saved)
            add(f"{i}/{row['id']}", row["kind"], row["text"], status, links)
            if row["id"] in reasons:
                rows[-1]["proposalNotes"] = list(dict.fromkeys(reasons[row["id"]]))
            if parts:
                rows[-1]["parts"] = parts
                remainder = [part["text"].strip() for part in parts if not part["rules"] and part["text"].strip()]
                if remainder:
                    rows[-1]["uncovered"] = " … ".join(remainder)
            if direct and saved and any(link in links for link in direct):
                if any(link["decision"] for link in direct):
                    rows[-1]["decision"] = True
                rows[-1]["readings"] = [link["actual"] for link in direct if link.get("actual")]
            if i == len(requests) and row["id"] in measurements:
                state, details = measurements[row["id"]]
                if status != "冲突":
                    rows[-1]["status"] = state
                rows[-1]["measurements"] = details
                rows[-1]["measured"] = saved
            if row.get("subject"):
                rows[-1]["subject"] = row["subject"]
            if facts and not contract["inheritedMissing"]:
                _support_clause(rows[-1], facts, result, current=i == len(requests))
                if (i == len(requests) and plan.get("excelRevision") and len(req["clauses"]) == 1
                        and rows[-1]["status"] == "无独立证据"):
                    _excel_proof(rows[-1], plan, result)
    evidence = dict(rows=rows, counts=dict(Counter(row["status"] for row in rows)),
                    assumptions=plan.get("geometry", {}).get("assumptions") or [])
    return link_delivery_records(plan, result or {}, evidence)


def _excel_proof(row, plan, result):
    """Require an exact replacement command, verified version and per-member measurements."""
    from cad_excel_revision import excel_revision_mode
    try:
        if excel_revision_mode(row["text"]) != "direct":
            return
    except ValueError:
        return
    change = plan["excelRevision"]
    comparison = result.get("revisionComparison") or {}
    if (not change.get("ordinary") or comparison.get("status") != "passed" or comparison.get("missing")
            or not change.get("sha256") or change["sha256"] == change.get("previousSha256")
            or plan.get("parameterTables", {}).get(change["path"], {}).get("sha256") != change["sha256"]):
        return
    actual = comparison.get("measures", [])
    proof = []
    for edit in change["changes"]:
        if not edit.get("members") or not edit["path"].endswith(".geometry.diameter"):
            return
        for key in edit["members"]:
            values = [m["actual"] for m in actual if m["id"] == key and m["kind"] == "diameter"]
            if len(values) != 1 or not math.isclose(values[0], edit["after"], rel_tol=0, abs_tol=1e-6):
                return
        proof.append(f"{edit['cell']} 校验了 {len(edit['members'])} 个直径，实测 {edit['after']:g} {edit['unit']}")
    if proof:
        row.update(status="已核实", records=proof)
