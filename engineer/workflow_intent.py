"""Identify the output families and explicit execution order in a chat request."""

import re


WORKFLOW_NAMES = {"cad": "AutoCAD 二维图纸", "solidworks": "SolidWorks 三维模型", "wps": "WPS 文档"}
_OUTPUTS = {
    "cad": r"AutoCAD|\bDWG\b|(?:二维|2\s*D)\s*(?:工程)?(?:图纸|图样|图)|工程图|零件图|平面图",
    "solidworks": r"Solid\s*Works|\bSLD(?:PRT|ASM|DRW)\b|(?:三维|3\s*D)\s*(?:零件|模型|建模)",
    "wps": r"WPS|Word|DOCX|说明书|报告|纪要|文档",
}
_JOIN = re.compile(r"和|及|、|并|同时|同步|再|然后|之后|随后|接着|最后|最终|后|完成|[,，;\n；]|\band\b|\bthen\b", re.I)
_ORDER = re.compile(r"再|然后|之后|随后|接着|最后|最终|(?:完成|做好|画好|保存|出图|验收)后|(?:生成|建模|绘制|制作)后|\bthen\b|\bfollowed by\b", re.I)
_REFERENCE = re.compile(r"(?:已有|现有|上传的|附件中的|参考|根据|基于|从)\s*(?:的|这个|该)?\s*(?:Solid\s*Works|AutoCAD)?\s*$", re.I)
_NEGATED = re.compile(r"(?:不用|不需要|不要|不做|不生成|不画)\s*$")


def workflow_intent(text, document_requested):
    """Return explicit multiple deliverables, plus whether they form a sequence."""
    creation = re.search(r"生成|创建|建模|建一个|建个|绘制|画|出图|制作|编写|编制|导出|create|generate|draw", text, re.I)
    if not creation and (not re.search(r"需要|想要|给我|交付|want|need", text, re.I)
                         or re.search(r"对比|比较|区别|哪个好|怎么|如何|为什么|compare|difference", text, re.I)):
        return (), False
    explicit_solidworks = re.search(r"Solid\s*Works|\bSLD(?:PRT|ASM|DRW)\b", text, re.I)
    explicit_cad = re.search(r"AutoCAD|\bDWG\b|(?:二维|2\s*D)\s*(?:工程)?(?:图纸|图样|图)", text, re.I)
    matches = {}
    for family, pattern in _OUTPUTS.items():
        if family == "cad" and explicit_solidworks and not explicit_cad:
            continue
        if family == "wps" and not document_requested:
            continue
        for match in re.finditer(pattern, text, re.I):
            prefix = text[max(0, match.start() - 14):match.start()]
            if not (_REFERENCE.search(prefix) or _NEGATED.search(prefix)):
                matches[family] = match
                break
    ordered = sorted(matches, key=lambda family: matches[family].start())
    if len(ordered) < 2:
        return (), False
    # A later explicit instruction ("先做 3D，再做 2D") can override
    # the earlier order in which the deliverables were merely listed.
    directive = re.search(r"先(?!确认|核对|说明|列出|了解)(?:做|生成|建|画|出|用|完成|制作)|\bfirst\b", text, re.I)
    if directive:
        clause = text[directive.start():]
        aliases = {"cad": r"|2\s*D|二维", "solidworks": r"|3\s*D|三维", "wps": ""}
        explicit = {family: re.search(_OUTPUTS[family] + aliases[family], clause, re.I) for family in ordered}
        if all(explicit.values()):
            sequence = sorted(ordered, key=lambda family: explicit[family].start())
            if all(_ORDER.search(clause[explicit[a].end():explicit[b].start()]) for a, b in zip(sequence, sequence[1:])):
                return tuple(sequence), True
    gaps = [text[matches[a].end():matches[b].start()] for a, b in zip(ordered, ordered[1:])]
    if not any(_JOIN.search(gap) for gap in gaps):
        return (), False
    return tuple(ordered), all(_ORDER.search(gap) for gap in gaps)
