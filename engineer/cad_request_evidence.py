"""Join frozen user inputs to independent evidence. Never score design quality by rule count."""
from collections import Counter, defaultdict
import re

from cad_clause_measurements import measure_clauses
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
        return "撤销指令", []
    if row.get("withdrawnBy"):
        return "已撤销", []
    if row.get("needsReview") or row["kind"] == "待确认":
        return "待确认", []
    if row["kind"] == "自主决定":
        return "设计自由度", []
    text, start = row["text"], row["offset"]
    end = start + len(text)
    rest = list(text)
    links = []
    for left, right, link in spans:
        a, b = max(left, start), min(right, end)
        if a < b:
            links.append(link)
            rest[a-start:b-start] = " " * (b-a)
    # A positive measurement alone cannot prove a prohibition or preservation.
    complete = row["kind"] not in ("禁止", "保持") and bool(re.fullmatch(
        r"\s*(?:验收(?:要求|条件)?\s*[:：]|(?:请)?(?:绘制|画|生成|必须包含|需要))?\s*", "".join(rest)))
    return _status(links, saved, complete), links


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


def assess_request(plan, result=None):
    contract = plan.get("requestContract")
    if not contract:
        return None
    saved = bool(result and result.get("verified"))
    rules = plan.get("requirements", [])
    checks, docs = defaultdict(list), defaultdict(list)
    for link in trace_rows({"plan": plan, "result": result}):
        if link["ambiguous"]:
            continue
        rule = rules[link["index"]]
        if link["origin"] == "request":
            checks[rule["source"]].append(link)
        elif link["origin"] == "document":
            docs[_source_key(rule)].append((rule, link))

    absent = dict(missing=True, passed=None, id=None)
    measurements = _clause_evidence(plan, result, saved)
    requests = contract["requests"]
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
            status, links = _clause(row, spans if row["turn"] == 1 else [], saved)
            add(f"{i}/{row['id']}", row["kind"], row["text"], status, links)
            if i == len(requests) and row["id"] in measurements:
                state, details = measurements[row["id"]]
                if status != "冲突":
                    rows[-1]["status"] = state
                rows[-1]["measurements"] = details
                rows[-1]["measured"] = saved
            if row.get("subject"):
                rows[-1]["subject"] = row["subject"]
    return dict(rows=rows, counts=dict(Counter(row["status"] for row in rows)),
                assumptions=plan.get("geometry", {}).get("assumptions") or [])
