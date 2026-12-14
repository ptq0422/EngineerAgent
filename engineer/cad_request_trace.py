"""Trace user text to the bound CAD checks without inferring coverage from a successful DWG."""
from collections import Counter
import re

from cad_coverage import _ACCEPTANCE_LINE, _BULLET
from cad_plan_contract import PENDING_REQUIREMENT_KINDS
from cad_relations import RELATION_KINDS, relation_outputs


def _outputs(rule):
    expected = rule.get("expected", {})
    if rule["kind"] == "request_coverage":
        if "geometry" in expected:
            keys = expected["geometry"]["outputs"].values()
        else:
            keys = (p["output"] for group in expected["groups"] for p in group)
    elif rule["kind"] in RELATION_KINDS:
        keys = relation_outputs(rule)
    else:
        keys = [rule.get("target")]
    return list(dict.fromkeys(key for key in keys if key))


def _unbound_text(message, sources):
    """Only consume literal, parser-backed spans. Leave surrounding qualifiers visible."""
    spans = []
    for source in sources:
        for part in source.split("；"):
            if part and message.count(part) == 1:
                start = message.index(part)
                spans.append((start, start + len(part)))
    remaining = list(message)
    for start, end in spans:
        remaining[start:end] = " " * (end - start)
    for line in "".join(remaining).splitlines():
        if re.fullmatch(r"\s*(?:[-*+]|\d+[.、)]|[（(]\d+[）)])\s*", line):
            continue
        if heading := _ACCEPTANCE_LINE.fullmatch(line):
            line = heading[1]
        elif bullet := _BULLET.fullmatch(line):
            line = bullet[1]
        for text in re.split(r"[。；;]", line):
            text = text.strip(" \t，,、.：:*#")
            if text and not re.fullmatch(r"(?:请)?(?:绘制|画|生成|必须包含|需要|和|以及|及|\d+[)）])", text):
                yield text


def build_trace(plan, messages, *, inherited_missing=False):
    """Use compiled output IDs. Model-proposed links never erase unverified user text."""
    rules = plan.get("requirements", [])
    counts = Counter((rule["kind"], rule.get("id")) for rule in rules)
    links, sources, confirmations = [], [], set()
    for index, rule in enumerate(rules):
        kind, name = rule["kind"], rule.get("id")
        if kind in {"request_coverage", "request_measurement_relation"}:
            origin, source = "request", rule["source"]
            sources.append(source)
        elif rule.get("source_sha256") and rule.get("source"):
            origin, source = "document", rule["source"]
            for clause in rule.get("matched_clauses", []):
                if messages and clause in messages[0]:
                    sources.append(clause)
                    source += f" · 原文「{clause}」"
            for decision in rule.get("confirmed_clauses", []):
                source += f" · 原文「{decision['original']}」已确认{decision['answer']}"
                if messages and decision.get("line") in messages[0].splitlines():
                    confirmations.add(decision["line"])
                    sources.append(decision["original"])
        elif kind in PENDING_REQUIREMENT_KINDS:
            origin, source = "manual", rule.get("source") or name or kind
        elif quote := (rule.get("request_quote") or "").strip():
            if not any(quote in text for text in messages):
                continue
            origin, source = "model", quote
        else:
            continue
        links.append({"index": index, "kind": kind, "id": name, "origin": origin, "source": source,
                      "outputs": _outputs(rule), "ambiguous": counts[kind, name] != 1})
    review = []
    for number, text in enumerate(messages, 1):
        # Only the initial request was parsed into drawingCriteria. A revision is a separate request.
        if number == 1 and confirmations and not inherited_missing:
            lines = text.splitlines()
            if confirmations.issubset(lines):
                text = "\n".join(line for line in lines if line not in confirmations
                                 and line not in {"工程确认单答复", "AutoCAD 二维图纸"})
        for part in _unbound_text(text, sources if number == 1 and not inherited_missing else []):
            review.append({"message": number, "text": part})
    return {"messages": messages, "links": links, "review": review, "inheritedMissing": inherited_missing}


def attach_trace(plan, message, parent=None):
    previous = (parent or {}).get("requestTrace", {})
    messages = [*previous.get("messages", []), message]
    missing = bool(parent is not None and (not previous or previous.get("inheritedMissing")))
    plan["requestTrace"] = build_trace(plan, messages, inherited_missing=missing)


def trace_rows(task):
    plan = task["plan"]
    trace = plan.get("requestTrace") or build_trace(plan, [], inherited_missing=True)
    results = (task.get("result") or {}).get("requirements", [])
    for link in trace.get("links", []):
        matches = [row for row in results if (row["kind"], row.get("id")) == (link["kind"], link["id"])]
        result = matches[0] if len(matches) == 1 and not link["ambiguous"] else {}
        passed = result.get("passed") if link["kind"] not in PENDING_REQUIREMENT_KINDS else None
        yield {**link, "passed": passed, "actual": result.get("actual")}
