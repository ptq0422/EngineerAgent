"""Extract candidate clauses. Only compare bounds within the same explicit scope."""

from collections import defaultdict
from decimal import Decimal
import re
import unicodedata

STANDARD = re.compile(
    r"(?<![A-Za-z])((?:GB|JB|HG|DL|NB|JG|JT|YY|QC|Q|DB\d{2}|ISO|IEC)(?:\s*/\s*[A-Z]+)?)[ +]*(\d+(?:\.\d+)*)(?:\s*[-—–一:]\s*(\d{4}))?",
    re.I,
)
NUMBER = re.compile(r"^(?:第)?(\d+(?:\.\d+){0,6})(?:条|章|节|[、\s]+|(?=[一-龥]))")
REQUIRE = re.compile(
    r"不应|不得|严禁|禁止|必须|不宜|宜|应当|(?<![适对反感响供])应(?!用|力|变|急|答|有的)|推荐|允许|可采用|不小于|不大于|不少于|不超过|[≥≤<>]|同轴|平行|垂直|干涉"
)
OBJECT = re.compile(
    r"安装板|轴承座|轴承|轴肩|传动轴|螺栓|法兰|齿轮|轴颈|轴孔|安装孔|钢板|防护装置|生产设备|输送机|联轴器|自动导引车|支架|零件|设备|轴"
)
PARAMETER = re.compile(
    r"孔中心距板边缘的?距离|孔中心边距|孔边距|边距|圆角半径|轴径|板厚|孔径|直径|半径|厚度|距离|间距|宽度|长度|高度|角度|转速|温度|压力|载荷|间隙|公差|速度|粗糙度"
)
OPS = {
    "不得小于": "≥",
    "不得低于": "≥",
    "不应小于": "≥",
    "不小于": "≥",
    "不少于": "≥",
    "不低于": "≥",
    "至少": "≥",
    "大于或等于": "≥",
    "大于等于": "≥",
    "不得大于": "≤",
    "不得超过": "≤",
    "不应超过": "≤",
    "不应大于": "≤",
    "小于或等于": "≤",
    "小于等于": "≤",
    "不大于": "≤",
    "不超过": "≤",
    "不高于": "≤",
    "至多": "≤",
    "大于": ">",
    "小于": "<",
    ">=": "≥",
    "<=": "≤",
    "≥": "≥",
    "≤": "≤",
    ">": ">",
    "<": "<",
    "等于": "=",
    "为": "=",
    "=": "=",
}
NUM = r"(-?\d+(?:\.\d+)?)"
UNIT = r"(mm|cm|μm|m/s|m|°C|°|MPa|kPa|Pa|kN|N|%|r/min|毫米|厘米|米|微米|度)"
OP = "(" + "|".join(sorted(OPS, key=len, reverse=True)) + ")"
BOUND = re.compile(OP + r"\s*" + NUM + r"\s*" + UNIT + r"(?![a-zA-Z/²³])")
RANGE = re.compile(
    NUM + r"\s*" + UNIT + r"?\s*[~～至—]\s*" + NUM + r"\s*" + UNIT + r"(?![a-zA-Z/²³])"
)
SCALE = {
    "mm": 1,
    "毫米": 1,
    "cm": 10,
    "厘米": 10,
    "m": 1000,
    "米": 1000,
    "μm": 0.001,
    "微米": 0.001,
}
INF = Decimal("Infinity")


def codes(text):
    text = re.sub(r"\bGBT(?=[ +\d])", "GB/T", text, flags=re.I)
    for m in STANDARD.finditer(text):
        yield (
            re.sub(r"\s", "", m[1]).upper() + " " + m[2] + ("-" + m[3] if m[3] else "")
        )


def normalized(text):
    return (
        unicodedata.normalize("NFKC", text)
        .replace("犌犅/犜", "GB/T")
        .replace("犌犅", "GB")
        .strip("# \t")
    )


def bound(text):
    if m := RANGE.search(text):
        if m[2] and m[2] != m[4]:
            return None
        return ["区间", m[1], m[3], m[4]]
    if re.search(r"\d\s*(?:mm|cm|m)?\s*[~～至—]\s*\d", text):
        return None
    matches = list(BOUND.finditer(text))
    if len(matches) == 1:
        m = matches[0]
        return [OPS[m[1]], m[2], m[2], m[3]]
    return None


def interval(b):
    op, low, high, unit = b
    factor = Decimal(str(SCALE.get(unit, 1)))
    return (
        Decimal(low) * factor if op not in ("≤", "<") else -INF,
        op == ">",
        Decimal(high) * factor if op not in ("≥", ">") else INF,
        op == "<",
    )


def disjoint(a, b):
    low, x, h, y = interval(a)
    p, s, q, t = interval(b)
    return h < p or q < low or (h == p and (y or s)) or (q == low and (t or x))


def rule_parts(text, context=""):
    condition = ""
    if match := re.match(
        r"^(?:当|若|如果|在)?(.{1,120}?)(?:时|情况下)\s*[,，:]?\s*(.+)", text
    ):
        condition, text = match.groups()
    subjects = (
        OBJECT.findall(text) or OBJECT.findall(condition) or OBJECT.findall(context)
    )
    params = PARAMETER.findall(text)
    strength = (
        "推荐"
        if re.search("宜|推荐", text)
        else "禁止"
        if re.search("严禁|禁止|不得|不应", text)
        else "许可"
        if re.search("允许|可采用", text)
        else "要求"
    )
    return dict(
        subject=subjects[0] if subjects else "",
        parameter=params[0] if params else "",
        condition=condition,
        expression=text,
        strength=strength,
    )


def extract(db, name):
    doc = dict(
        name=name,
        replaces=[],
        code=next(codes(normalized(name)), ""),
        clauses=[],
        warnings=0,
        ocr=0,
    )
    section = ""
    heading = ""
    last = None
    for block, parent, kind, source, raw in db.execute(
        "SELECT id,parent,kind,source,text FROM blocks ORDER BY id"
    ):
        if kind == "warning":
            doc["warnings"] += 1
            continue
        if "OCR" in source:
            doc["ocr"] += 1
        text = normalized(raw)
        refs = list(dict.fromkeys(codes(text)))
        if not doc["code"] and block <= 10 and refs and STANDARD.fullmatch(text):
            doc["code"] = refs[0]
        refs = [r for r in refs if r != doc["code"]]
        if block < 150 and re.search("代替|替代", text) and refs:
            doc["replaces"].extend(
                r for r in refs if r.split("-")[0] == doc["code"].split("-")[0]
            )
        if not text or STANDARD.fullmatch(text) and not refs:
            continue
        number = NUMBER.match(text)
        if number:
            section = number[1]
            text = text[number.end() :].strip()
        is_title = kind == "heading" or bool(number)
        if is_title:
            heading = text[:100]
            if not number:
                section = heading
        if not re.search("[一-龥A-Za-z0-9]", text) and not refs:
            continue
        # Keep PDF continuation lines together, preserving first and last source blocks.
        if (
            last
            and not is_title
            and not refs
            and "页" in source
            and not last["title"]
            and last["source"].split(" · ")[0] == source.split(" · ")[0]
            and kind == "text"
            and not last["text"].endswith(("。", ";", "：", ":"))
            and len(last["text"]) + len(text) < 450
        ):
            last["text"] += text
            last["original"] += "\n" + raw
            last["end"] = block
            continue
        last = dict(
            block=block,
            end=block,
            source=source,
            section=section,
            heading=heading,
            original=raw[:1200],
            title=is_title and not REQUIRE.search(text),
            text=text[:1200],
            refs=refs,
            parent=parent,
        )
        doc["clauses"].append(last)
    for c in doc["clauses"]:
        c["rules"] = []
        for i, s in enumerate(re.split("[。;]", c["text"])):
            if (
                REQUIRE.search(s)
                and re.search("[一-龥]", s)
                and not re.search(r"\.{5}|构成本文件必不可少|技术变化如下", s)
            ):
                c["rules"].append(
                    dict(key=f"{c['block']}.{i}", **rule_parts(s.strip(), c["heading"]))
                )
    doc["replaces"] = sorted(set(doc["replaces"]))
    return doc


def condition_bound(text):
    # Accept one parameter and two inequalities only when their units agree.
    parts = list(BOUND.finditer(text))
    if len(parts) == 2 and "且" in text and len(PARAMETER.findall(text)) == 1:
        lo, hi = parts
        if lo[3] == hi[3] and OPS[lo[1]] in ("≥", ">") and OPS[hi[1]] in ("≤", "<"):
            return [OPS[lo[1]] + OPS[hi[1]], lo[2], hi[2], lo[3]]
    if re.search(r"且|或(?!等于)|除|以及|,|并|非|不适用", text):
        return None
    return bound(text)


def annotate(doc, reviews):
    for clause in doc["clauses"]:
        for r in clause["rules"]:
            review = reviews.get(r["key"])
            r.update(status="待审核", revision=0)
            if review:
                if any(
                    review.get(field) != r[field]
                    for field in ("subject", "parameter", "condition", "expression")
                ):
                    r.pop("tableId", None)
                    r.pop("group", None)
                r.update(review)
            r["bound"] = bound(r["expression"])
            r["when"] = condition_bound(r["condition"])
            factor = re.search(
                OP + r"\s*" + NUM + r"\s*倍(?:的)?(" + PARAMETER.pattern + r")",
                r["expression"],
            )
            r["factor"] = [OPS[factor[1]], factor[2], factor[3]] if factor else None
            r["input"] = next(iter(PARAMETER.findall(r["condition"])), "")
            r["issues"] = []
            if r["bound"] and interval(r["bound"])[0] > interval(r["bound"])[2]:
                r["issues"].append("区间上下限颠倒")
            if (
                not r["subject"]
                or not r["parameter"]
                or not (r["bound"] or r["factor"])
            ):
                r["issues"].append("仅供文字核对")
            if r["condition"] and (not r["when"] or not r["input"]):
                r["issues"].append("适用条件待确认")


def conflicts(docs):
    groups = defaultdict(list)
    for doc in docs:
        for clause in doc["clauses"]:
            for r in clause["rules"]:
                if (
                    not r["bound"]
                    or r["issues"]
                    or r["status"] == "已驳回"
                    or r["strength"] in ("推荐", "许可")
                ):
                    continue
                unit = r["bound"][3]
                key = (
                    r["subject"],
                    r["parameter"],
                    r["condition"],
                    "长度" if unit in SCALE else unit,
                )
                groups[key].append((r, doc["name"], clause["block"]))
    for group in groups.values():
        if len(group) < 2:
            continue
        strongest = [
            max(group, key=lambda t: interval(t[0]["bound"])[:2]),
            min(
                group,
                key=lambda t: (
                    interval(t[0]["bound"])[2],
                    not interval(t[0]["bound"])[3],
                ),
            ),
        ]
        for rule, _, _ in group:
            for other, name, block in strongest:
                if other is not rule and disjoint(rule["bound"], other["bound"]):
                    rule["issues"].append(f"潜在冲突 · {name} #{block}")
                    break
