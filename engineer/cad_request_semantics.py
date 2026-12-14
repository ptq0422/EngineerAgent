"""Ground optional tool proposals in frozen CAD clauses. No model-provided values or verdicts."""
from collections import Counter
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cad_request_contract import unconditional_groups
from cad_request_dimensions import COUNT, LENGTH, NUMBER, UNITS, count_value, compile_dimensions, KIND
from cad_request_decisions import bind_decisions


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    clause: str = Field(max_length=48, description="原始需求条目 ID，例 u1.0")
    subject: str = Field(min_length=1, max_length=48, description="逐字摘录对象名，比较时摘录布局或方案名词")
    attribute: Literal["width", "height", "thickness", "grid", "entry", "route", "compare"]


# Separate the object vocabulary from the property and operator vocabularies.
# Only single, affirmative, fully consumed clauses qualify.
OBJECTS = {
    "板": (("板", "板子", "安装板", "转接板", "底板"), {"width": "width", "height": "height", "thickness": "thickness"}),
    "墙": (("墙", "墙体"), {"thickness": "wall"}),
    "门": (("门", "门洞"), {"width": "door"}),
    "窗": (("窗", "外窗", "窗洞"), {"width": "window"}),
}
LABELS = {"width": "宽", "height": "高", "thickness": "厚"}
ASSIGN = r"(?:设为|定为|取|为|设置为|=|：)?"
COUNT_WORD = r"(?:[123]|一|二|两|三)"


# Sentence context may qualify a complete predicate, never an arbitrary substring.
CONTEXT = re.compile(r"^(?:(?:当前|现有|目前|本次)(?:方案中|方案里|方案)?)(?:希望|要求)?")
GRID_NAMES = ("安装孔", "孔位", "孔阵列")
COMPARISONS = ("布置", "布局", "摆法", "方案", "布置方案", "布局方案")


def ground(p, text):
    """Return typed inputs for the existing geometry and decision operators."""
    name, attr = p.subject, p.attribute
    text = CONTEXT.sub("", text, count=1)
    subject = re.escape(name)
    def match(pattern):
        return re.fullmatch(r"(?:请)?" + pattern, text, re.I)

    if attr in LABELS:
        field = next((fields.get(attr) for names, fields in OBJECTS.values() if name in names), None)
        if field:
            label = LABELS[attr]
            prop = rf"(?:将|把)?{subject}的?{label}度?\s*"
            quantity = rf"\s*({NUMBER})\s*({LENGTH})"
            m = match(prop + ASSIGN + quantity) or match(prop + r"控制在" + quantity + "整")
            if m:
                value = float(m[1]) * UNITS[m[2].lower()]
                if 0 < value < math.inf:
                    return field, (name + label, value)
    if attr == "grid" and name in GRID_NAMES:
        m = match(rf"{subject}(?:按|排成|布置为|排列为)?\s*({COUNT})\s*([行排列])\s*"
                  rf"({COUNT})\s*([行排列])(?:排列|布置)?")
        if m and (m[2] == "列") != (m[4] == "列"):
            pair = [count_value(m[1]), count_value(m[3])]
            return attr, pair if m[2] == "列" else pair[::-1]
    if attr == "compare" and name in COMPARISONS:
        m = match(rf"(?:比较|对比)\s*({COUNT_WORD})\s*[种套个](?:不同)?{subject}")
        if not m:
            m = match(rf"(?:给|对)?({COUNT_WORD})[种套个](?:不同)?{subject}(?:做个|进行)(?:比较|对比)")
        if m:
            return attr, count_value(m[1])
    if attr == "entry":
        arrival = r"(?:先到|直达|就是|直接进入|进入|到)"
        if match(rf"一?(?:入户|进门)后?(?:就)?(?:应当|应|要|必须)?{arrival}{subject}"):
            return attr, name
    if attr == "route":
        path = r"(?:路线|距离|路)"
        route = rf"(?:{subject}的?检修{path}|去检修{subject}的{path}|(?:入口)?到{subject}(?:检修区中心)?的{path})"
        if (match(rf"(?:尽量|尽可能|优先)缩短{route}")
                or match(rf"(?:让|使)?{route}(?:(?:尽量|尽可能)短|越短越好)")):
            return attr, name


def discover(request, domain, report):
    """Only one full interpretation over the declared object inventory qualifies."""
    vocabulary = set()
    if domain == "equipmentComparison":
        vocabulary.update((d["name"], "route") for d in report["site"]["devices"])
    if domain == "layoutComparison":
        for row in report["candidates"]:
            vocabulary.update((zone["name"], "entry") for zone in row["layout"]["zones"])
    if domain in ("layoutComparison", "equipmentComparison"):
        vocabulary.update((name, "compare") for name in COMPARISONS)
    if domain != "equipmentComparison":
        vocabulary.update((name, attr) for names, fields in OBJECTS.values()
                          for name in names for attr in fields)
        if domain != "layoutComparison":
            vocabulary.update((name, "grid") for name in GRID_NAMES)
    for group in unconditional_groups(request):
        for row in group:
            if (row["kind"] not in ("明确要求", "给定数值", "待核对")
                    or row.get("withdrawnBy") or row.get("needsReview") or row.get("withdraws")):
                continue
            matches = []
            for name, attr in vocabulary:
                if name not in row["text"] or not 0 < len(name) <= 48:
                    continue
                p = Proposal(clause=row["id"],subject=name,attribute=attr)
                if value := ground(p, row["text"]):
                    matches.append((p, value))
            if len(matches) == 1:
                yield row, *matches[0]


def bind_proposals(plan, proposals, *, complete=False):
    """Extend already-bound native rules. Missing or invalid proposals cannot remove them."""
    contract = plan.get("requestContract") or {}
    requests = contract.get("requests", [])
    if not isinstance(proposals, list) or len(proposals) > 32:
        proposals = []
    if (plan.get("revisionBase")
            or contract.get("inheritedMissing") or len(requests) != 1 or len(requests[0]["turns"]) != 1
            or (plan.get("planV2") or {}).get("unit") != "mm"):
        return
    native = {r["expected"]["clause"] for r in plan["requirements"] if r["kind"] == KIND}
    rows = {r["id"]: r for group in unconditional_groups(requests[0]) for r in group
            if not (r.get("withdrawnBy") or r.get("needsReview") or r.get("withdraws"))
            and r["kind"] in ("明确要求", "给定数值", "待核对")}
    valid = []
    for raw in proposals:
        try:
            valid.append(Proposal.model_validate(raw))
        except ValidationError:
            continue
    inferred = set()
    audit = []
    if complete:
        submitted = {}
        for p in valid:
            submitted.setdefault(p.clause, []).append(p)
        domains = [key for key in ("equipmentComparison","layoutComparison","plateComparison") if plan.get(key)]
        domain = domains[0] if len(domains)==1 else None
        for row, p, _ in discover(requests[0], domain, plan.get(domain, {})):
            if p.clause in native or submitted.get(p.clause) == [p]:
                continue
            if p.clause in submitted:
                valid = [item for item in valid if item.clause != p.clause]
                audit.extend(dict(**item.model_dump(), origin="模型提交", status="未采纳",
                                  reason="提交重复或与原文独立识别结果不符")
                             for item in submitted[p.clause])
            valid.append(p)
            inferred.add(p.clause)
    counts = Counter(p.clause for p in valid)
    dimensions, grids, decisions = [], [], {}
    for p in valid:
        key = p.clause
        row = rows.get(key)
        if key in native:
            continue
        record = dict(**p.model_dump(), status="未采纳", origin="原文独立识别" if key in inferred else "模型提交")
        audit.append(record)
        if row is None or counts[key] != 1:
            record["reason"] = "条目不在可验证范围内" if row is None else "同一条目有多个候选"
            continue
        if p.subject not in row["text"]:
            record["reason"] = "候选对象未逐字出现在该条原文中"
            continue
        parsed = ground(p, row["text"])
        if not parsed:
            record["reason"] = "原文无法独立确认完整的对象、属性与约束"
            continue
        field, value = parsed
        if field == "grid":
            grids.append((row, field, value))
        elif field in ("entry", "route", "compare"):
            decisions[key] = parsed
        else:
            label, target = value
            dimensions.append((row, [(field, label, target)], 0, row["text"]))
    rules = compile_dimensions(plan, dimensions, grids)
    if decisions:
        rules.extend(bind_decisions(plan, proposals=decisions))
    by_clause = {rule["expected"]["clause"]: rule["id"] for rule in rules}
    for record in audit:
        if "reason" not in record and record["clause"] in by_clause:
            record.update(status="已绑定", rule=by_clause[record["clause"]])
        else:
            record.setdefault("reason", "缺少唯一的图形对象或可复核的比较结果")
    if audit:
        plan["semanticReview"] = audit
    plan["requirements"].extend(rules)
