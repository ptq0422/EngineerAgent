"""Resolve bound CAD inputs without treating estimates or permissions as measurements."""
from collections import Counter
import math
import re

from cad_request_contract import design_grant
from cad_axis_layout import parameter_axes
from cad_parameter_space import ranges, relation_groups
from engineering_parameters import FACTORS, binding_paths, source_unit


ORIGIN_LABELS = {"relation": "参数关系推导", "exact": "资料给定", "derived": "上下限唯一确定", "confirmed": "用户指定",
                 "design": "授权设计", "pending": "未确定", "conflict": "资料冲突"}


def range_text(fact):
    bounds = fact.get("feasible", fact["bounds"])
    return "，".join(f"{label} {bounds[key]:.12g} {fact['unit']}" + ("（不含）" if key in fact.get("excluded", []) else "") for key, label in
                    (("minimum", "下限"), ("maximum", "上限")) if key in bounds) or "资料缺少可读数值"


def _quantity(text, unit):
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*([a-zA-Z°\u4e00-\u9fff]+)", text.strip())
    if not match:
        return None
    given = source_unit(match[2])
    value = float(match[1])
    if given == unit:
        return value
    if given in FACTORS and unit in FACTORS:
        return value * FACTORS[given] / FACTORS[unit]
    return None


def _question(fact):
    context = fact.get("relationText", "")
    prompt = f"{context}{range_text(fact)}。请填写采用值及单位 {fact['unit']}。"
    return dict(label=fact["label"], prompt=prompt, options=[])


def _instruction(contract, fact):
    """Only accept a scoped instruction or a reply to this exact question."""
    question = _question(fact)
    prefix = f"{question['label']}（{question['prompt']}）："
    label = re.escape(fact["label"])
    for turn, message in reversed(list(enumerate(contract["turns"], 1))):
        answers = [line[len(prefix):] for line in message.splitlines() if line.startswith(prefix)]
        if answers:
            return ("answer", _quantity(answers[0], fact["unit"])) if len(answers) == 1 else ("unclear", None)
        statements = []
        for row in contract["clauses"]:
            if row["turn"] != turn or row.get("withdrawnBy") or row.get("withdraws"):
                continue
            text = row["text"]
            if "lengthEquation" in row:
                continue
            # A different field's generated prompt can mention this label and its numbers.
            if (message.startswith("工程确认单答复") and "。请填写采用值及单位 " in text
                    and "）：" in text and not text.startswith(fact["label"] + "（")):
                continue
            if re.fullmatch(label + r"\s*(?:由你决定|由你自行设计|自行决定|自行设计|由你确定)", text):
                statements.append(("design", None))
            elif match := re.fullmatch(label + r"\s*(?:采用|取|为|=|：|:)\s*(.+)", text):
                statements.append(("answer", _quantity(match[1], fact["unit"])))
            elif fact["label"] in text and (row["kind"] in {"保持", "禁止", "待确认", "待核对"}
                                              or re.search(r"\d", text)):
                statements.append(("unclear", None))
        if statements:
            return statements[0] if len(statements) == 1 else ("unclear", None)
    # Broad delegation can select within documented bounds but cannot displace
    # retained, prohibited or unresolved conditions.
    if design_grant(contract) and not any(
        r["kind"] in {"保持","禁止","待确认","待核对"} and not r.get("withdrawnBy")
        and not contract["turns"][r["turn"]-1].startswith("工程确认单答复")
        for r in contract["clauses"]
    ):
        return "design", None
    return None, None


def _valid(fact, value):
    if value is None or not math.isfinite(value):
        return False
    if fact["unit"] == "count" and (not float(value).is_integer() or value < 0):
        return False
    limits = fact.get("feasible", fact["bounds"])
    if any(value == limits[key] for key in fact.get("excluded", [])):
        return False
    return limits.get("minimum", -math.inf) <= value <= limits.get("maximum", math.inf)


def _solve_group(keys, rows, facts, bound, choices, contract):
    fixed = {}
    context = ("按当前方案，" if any("variables" in r for r in rows) else "") + "、".join(row["equation"] for row in rows) + "。"
    for k in keys:
        fact = facts[k]
        fact.update(relations=rows, relationText=context)
        if fact["status"] == "conflict":
            raise ValueError(f"{fact['label']} 存在来源冲突。")
        if fact["status"] == "resolved":
            fixed[k] = fact["value"]
        if choices[k] and (k not in bound or k in fixed):
            raise ValueError(f"{fact['label']} 不能替换已知值或未绑定项。")

    # Reproject after each decision. Marginal intervals are not independently selectable.
    while True:
        excluded = {}
        space = ranges(keys, rows, facts, fixed, excluded)
        pending = []
        for k in keys:
            if k in fixed:
                continue
            fact = facts[k]
            limits = space[k]
            fact["excluded"] = excluded.get(k, [])
            try:
                fact["feasible"] = {name: float(n) for name, n in limits.items()}
            except OverflowError:
                raise ValueError("参数关系结果超出数值范围。") from None
            if len(limits) == 2 and limits["minimum"] == limits["maximum"]:
                if choices[k]:
                    raise ValueError(f"{fact['label']} 已由参数关系确定，请移除 design_choice。")
                fact.update(status="resolved", origin="relation", value=fact["feasible"]["minimum"])
            elif k in bound:
                pending.append(k)

        instructions = {k: _instruction(contract, facts[k]) for k in keys}
        for k in keys:
            mode, value = instructions[k]
            fact = facts[k]
            if mode == "answer" and fact["status"] == "resolved" and (
                    value is None or not math.isclose(value, fact["value"], rel_tol=1e-12, abs_tol=1e-12)):
                raise ValueError(f"{fact['label']} 指定值与参数关系或资料冲突。")
        answers = [k for k in keys if k not in fixed and facts[k]["status"] == "pending"
                   and instructions[k][0] == "answer"]
        if answers:
            k = answers[0]
            fact = facts[k]
            value = instructions[k][1]
            if choices[k]:
                raise ValueError(f"{fact['label']} 不能替换用户指定值。")
            if not _valid(fact, value):
                return _question(fact)
            fact.update(status="resolved", origin="confirmed", value=value)
            fixed[k] = value
            continue
        if not pending:
            return None
        for k in pending:
            fact = facts[k]
            choice = choices[k]
            authorized = instructions[k][0] == "design" and len(fact["bounds"]) == 2
            if choice and not authorized:
                raise ValueError(f"{fact['label']} 的设计取值需要明确授权和完整的上下限。")
            if authorized:
                if not choice or not _valid(fact, choice.value):
                    raise ValueError(f"{fact['label']} 请在{range_text(fact)}内提交 design_choice 及理由。")
                fact.update(status="resolved", origin="design", value=choice.value, reason=choice.reason)
                fixed[k] = choice.value
                break
        else:
            return _question(facts[pending[0]])


def decide_bound_parameters(parameters, facts, bindings, contract, plan=None):
    """Return only blocking questions. A bad design proposal goes back to the planner."""
    keys = set(binding_paths(bindings).values())
    labels = Counter(f["label"] for f in facts.values())
    questions = []
    linked = set()
    choices = {p.id: p.design_choice for p in parameters}
    structures = parameter_axes(plan, binding_paths(bindings), facts)
    for group, rows in relation_groups(contract, facts, keys, structures):
        if any(labels[facts[k]["label"]] != 1 for k in group):
            raise ValueError("联立参数需要唯一名称。")
        linked.update(group)
        if question := _solve_group(group, rows, facts, keys, choices, contract):
            if len(question["prompt"]) > 240:
                raise ValueError("参数关系超出确认单长度，请简化名称或拆分约束组。")
            questions.append(question)
    for parameter in parameters:
        if parameter.id in linked:
            continue
        fact = facts[parameter.id]
        choice = parameter.design_choice
        if choice and (parameter.id not in keys or fact["status"] != "pending"):
            raise ValueError(f"{parameter.label} 不能用设计值替换已知值、冲突值或未绑定项。")
        if parameter.id not in keys:
            continue
        if fact["status"] == "conflict":
            raise ValueError(f"参数 {parameter.label} 存在来源冲突，请核对原资料。")
        if fact["status"] == "resolved":
            continue
        if labels[parameter.label] != 1:
            raise ValueError(f"资料参数 {parameter.label} 有多个同名对象，请用不同名称区分。")
        mode, value = _instruction(contract, fact)
        if choice:
            if mode != "design" or len(fact["bounds"]) != 2:
                raise ValueError(f"{parameter.label} 的设计取值需要明确授权和完整的上下限。")
            value = choice.value
            if not _valid(fact, value):
                raise ValueError(f"{parameter.label} 设计取值越界，{range_text(fact)}。")
            fact.update(status="resolved", origin="design", value=value, reason=choice.reason)
        elif mode == "design" and len(fact["bounds"]) == 2:
            raise ValueError(f"{parameter.label} 已获授权，请在{range_text(fact)}内提交 design_choice 的 value 和 reason。")
        elif mode == "answer" and _valid(fact, value):
            fact.update(status="resolved", origin="confirmed", value=value)
        else:
            questions.append(_question(fact))
    for fact in facts.values():
        if context := fact.get("relationText"):
            fact["reason"] = context + (range_text(fact) + "。" if fact.get("feasible") else "") + fact.get("reason", "")
        fact["originLabel"] = ORIGIN_LABELS[fact["origin"]]
        if fact["origin"] == "relation" and any("variables" in r for r in fact.get("relations", [])):
            fact["originLabel"] = "按本方案推导"
    return questions
