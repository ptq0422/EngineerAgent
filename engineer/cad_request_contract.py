"""Capture CAD inputs before planning. Classification is guidance, never proof."""
from copy import deepcopy
from dataclasses import asdict
import re


# Only explicit wording can confer design freedom or revoke a constraint.
_CUES = (
    ("撤销", r"^(?:请)?(?:撤销|取消)"),
    ("待核对", r"不要保留|不再保留|无需保持|不必保持|无需自行|不必自行|不要求"),
    ("保持", r"保持|维持|不变|保留|不得改变|不要改"),
    ("禁止", r"严禁|禁止|不得|不允许|不要|不准"),
    ("待确认", r"待确认|待定|尚未确定|不确定|[?？]"),
    ("自主决定", r"自行(?:决定|确定|设计|安排|选择)|自由设计|由你决定"),
    ("可推导", r"推算|反算|推导|计算得出"),
    ("明确要求", r"^画|必须|务必|要求|需要|应当|请|绘制|新建|生成|修改|更新|标注|关联|绑定"),
    ("给定数值", r"(?<![A-Za-z_])\b\d|[\u4e00-\u9fff]\d|[ØΦφ⌀=]\s*\d"),
)
_PAIRS = {"(": ")", "（": "）", "[": "]", "【": "】", "“": "”", "「": "」"}
_QUANTITY = r"[+-]?\d+(?:\.\d+)?(?:mm|cm|m|毫米|厘米|米|°)"
_REVOKE = re.compile(rf"(?:请)?(?:撤销|取消)({_QUANTITY})的([\u4e00-\u9fff]+?)要求", re.I)


def _parts(text):
    stack = []
    start = 0
    for pos, char in enumerate(text + "\n"):
        if char == "\n" or (not stack and char in "，,；;。"):
            raw = text[start:pos]
            if part := raw.strip():
                yield start + len(raw) - len(raw.lstrip()), part
            start = pos + 1
            stack.clear()
        elif char in _PAIRS:
            stack.append(_PAIRS[char])
        elif stack and char == stack[-1]:
            stack.pop()


def _compact(text):
    return re.sub(r"\s+", "", text).casefold()


def _withdraw(row, earlier):
    text = _compact(row["text"])
    target = re.sub(r"^(?:请)?(?:撤销|取消)", "", text)
    alternatives = {target}
    if match := _REVOKE.fullmatch(text):
        value, subject = match.groups()
        alternatives.update(subject + word + value for word in ("", "为"))
    hits = []
    ambiguous = False
    for previous in earlier:
        if previous["turn"] == row["turn"] or previous["kind"] == "撤销" or "withdrawnBy" in previous:
            continue
        clause = re.sub(r"^(?:同时)?(?:要求|必须|请)?", "", _compact(previous["text"]))
        if clause in alternatives:
            hits.append(previous)
        elif match and value in clause and subject in clause:
            ambiguous = True
    if len(hits) == 1 and not ambiguous:
        hits[0]["withdrawnBy"] = row["id"]
        row["withdraws"] = hits[0]["id"]
    else:
        row["needsReview"] = True


def capture_request(turns, documents=(), criteria=()):
    """No generated feature, drawing call or model assertion is accepted as input."""
    turns = list(turns)
    rows = []
    for number, message in enumerate(turns, 1):
        for offset, text in _parts(message):
            kind = next((label for label, pattern in _CUES if re.search(pattern, text)), "待核对")
            row = dict(id=f"u{number}.{offset}", turn=number, offset=offset, text=text, kind=kind)
            if equation := re.fullmatch(r"参数关系\s*[:：]\s*(.*)", text):
                row["lengthEquation"] = equation[1]
                row["kind"] = "参数关系"
            if kind == "明确要求" and (action := re.fullmatch(r"(?:请)?(?:画出|画|绘制|新建|生成)\s*(.+)", text)):
                row["subject"] = action[1]
            if kind == "撤销":
                _withdraw(row, rows)
            rows.append(row)
    return dict(version=1, turns=list(turns), clauses=rows,
                criteria=[asdict(c) for c in criteria],
                documents=deepcopy(list(documents)))


_CONDITION = re.compile(r"若(?!干)|^如(?:有|无|需|遇|能|要|可)|如果|假如|假设|除非|否则|仅当|当.+时|在.+情况下|一旦")


def unconditional_groups(request):
    """Keep adjacent clauses together. A condition scopes over subsequent commas.

    Leave the original contract intact for review and historical replay.
    """
    group = []
    guarded = False
    for row in request["clauses"]:
        if group:
            last = group[-1]
            message = request["turns"][last["turn"] - 1]
            gap = message[last["offset"] + len(last["text"]):row["offset"]]
            if row["turn"] != last["turn"] or re.search(r"[。；;\n]", gap):
                if not guarded:
                    yield group
                group = []
                guarded = False
        if not guarded and _CONDITION.search(row["text"]):
            if group:
                yield group
            group = []
            guarded = True
        group.append(row)
    if group and not guarded:
        yield group


def design_grant(contract):
    """Only a standalone delegation applies to the whole design."""
    grant = None
    for row in contract["clauses"]:
        if row.get("withdrawnBy") or row.get("withdraws"):
            continue
        text = _compact(row["text"])
        if re.fullmatch(r"(?:请)?(?:你|由你)?(?:自行设计|自由设计|自主设计)", text):
            grant = row["id"]
        if (row.get("needsReview") or
                re.search(r"(?:不允许|不要|禁止|不得|无需|不能|不准|取消|撤销).*(?:设计|自行|自定|决定)", text)):
            return None
    return grant


def planning_brief(contract):
    return {"整体设计授权条目": design_grant(contract), "说明": "以下是本次用户原文分段，分类仅供参考。结合完整上下文核对禁止和保留要求。"
                  "已明确撤销的条件不再使用。撤销对象不清时先澄清。整体设计授权允许补全未规定的布局与尺寸，保留明确目标、禁止和待确认项。概念方案可声明可调整的假设及计算口径，避免逐项追问。自主选择的参数、造型和用途写入 assumptions，不能当作用户要求。",
            "条目": [[r["id"], "撤销对象待确认" if r.get("needsReview") else r["kind"], r["text"]]
                    for r in contract["clauses"] if not r.get("withdrawnBy") and not r.get("withdraws")]}


def attach_contract(plan, contract, parent=None):
    """Keep history separate from current directives, including through Excel revisions."""
    previous = (parent or {}).get("requestContract")
    history = previous["requests"] if previous else []
    plan["requestContract"] = dict(version=1, requests=[*history, contract],
                                   inheritedMissing=bool(parent is not None and
                                                         (not previous or previous["inheritedMissing"])))
