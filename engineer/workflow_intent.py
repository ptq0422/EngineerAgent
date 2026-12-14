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
# When both the CAD application and a drawing instruction are explicit, routing
# does not depend on the classifier used for the object being drawn.
_CAD_IMPERATIVE = re.compile(
    r"^\s*(?:请\s*)?(?:(?:帮|给)我\s*)?(?:用|使用)\s*AutoCAD\s*"
    r"(?:新画|另画|画|绘制|设计)(?!法|图方法|图步骤|原理|教程|技巧|说明|标准|规范|怎么|如何)"
    r"\s*[^\s，。！？?]", re.I,
)
_NEW_DRAWING = re.compile(
    r"^\s*(?:请\s*)?(?:(?:帮|给)我\s*)?(?:用\s*AutoCAD\s*)?"
    r"(?:新建|新画|另画|重新(?:画|绘制)|画|绘制|生成|创建)\s*(?:一\s*[张幅个份套]|新的)",
    re.I,
)
_DRAWING_REFERENCE = re.compile(r"当前(?:的)?(?:图纸|DWG|图档)|这张图|原图|上一[张份]|在.{0,20}基础上|继续(?:画|绘制)", re.I)
_NON_CAD_DRAWING = re.compile(r"流程图|统计图|柱状图|插画|海报|\b(?:SVG|PNG)\b", re.I)
_EXPLICIT_CAD_OUTPUT = re.compile(
    r"(?<!如何)(?<!怎么)(?<!怎样)(?:生成|新建|创建|绘制|输出|交付)\s*(?:一[张幅份套]\s*)?(?:新的\s*)?(?:可编辑的?\s*)?"
    r"(?:(?:二维|2\s*D)\s*)?(?:AutoCAD\s*)?(?:DWG\b|图纸|工程图)", re.I,
)
_CAD_SCHEME_OUTPUT = re.compile(
    r"(?:出|绘制|生成|新建|创建)\s*(?:一\s*[张幅份套]\s*)?(?:可编辑的?\s*)?"
    r"(?:(?:二维|2\s*D)\s*)?AutoCAD\s*(?:二维\s*)?(?:建筑\s*)?(?:方案|平面图|图集|DWG|图纸)",
    re.I,
)
_NAMED_CAD_OUTPUT = re.compile(
    r"^(?:请|帮我|给我|按(?:照)?附件|根据附件|用\s*AutoCAD|[\s，,])*(?:新建|绘制|创建|生成|画)"
    r"[^。！？；\r\n]{1,80}?(?:二维(?:工程)?图(?:纸)?|工程图|零件图|DWG\b)", re.I,
)
_NAMED_CAD_DRAFT = re.compile(
    r"(?<!如何)(?<!怎么)(?<!怎样)(?:生成|新建|创建|绘制)[^。！？；\r\n]{1,90}"
    r"(?:AutoCAD\s*DWG|二维(?:工程)?图纸)\s*(?:的\s*)?(?:待确认\s*)?任务单", re.I,
)
_EXPLICIT_CAD_EDIT = re.compile(
    r"(?:修改|(?<!可)编辑|调整|更改|更新|修补|补画)\s*(?:这张图|原图|现有|已有|当前|上一|DWG)"
    r"|在.{0,20}(?:图纸|原图|DWG|图档)(?:的)?基础上"
    r"|(?:原图|现有图纸|已有图纸|当前图纸|当前.?DWG).{0,8}(?:上|中)(?:补|加|改|调整|删除)",
    re.I,
)
_ASSEMBLY_DRAWING = r"(?:装配图|装配示意(?:图)?|安装示意(?:图)?)"
_ASSEMBLY_OUTPUT = re.compile(rf"(?:给(?:我)?|出|画|绘制|生成|新建|另做)\s*(?:一张|一份|一版|一幅)?[^。！？；\r\n]{{0,50}}{_ASSEMBLY_DRAWING}")


def catalog_assembly_request(text):
    """Identify installed views for which the requester wants a catalog component."""
    if re.search(r"(?:不用|不需要|无需|不要)\s*(?:使用|用|查|插入)?\s*(?:组件库|图块库)", text):
        return False
    return bool(re.search(_ASSEMBLY_DRAWING, text) and re.search(r"组件库|图块库", text))


def separate_catalog_assembly(text):
    return bool(catalog_assembly_request(text) and _ASSEMBLY_OUTPUT.search(text)
                and not _EXPLICIT_CAD_EDIT.search(text))


def standalone_cad_creation(text, document_requested):
    """Require a fresh CAD plan for direct requests to draw a new object."""
    if document_requested or _NON_CAD_DRAWING.search(text) or re.search(_OUTPUTS["solidworks"], text, re.I):
        return False
    if separate_catalog_assembly(text):
        return True
    if (_EXPLICIT_CAD_OUTPUT.search(text) or _CAD_SCHEME_OUTPUT.search(text)
            or _NAMED_CAD_DRAFT.search(text) or _NAMED_CAD_OUTPUT.search(text)) and not _EXPLICIT_CAD_EDIT.search(text):
        return True
    if _DRAWING_REFERENCE.search(text) or _EXPLICIT_CAD_EDIT.search(text):
        return False
    return bool(_NEW_DRAWING.search(text) or (
        _CAD_IMPERATIVE.search(text) and not re.search(r"怎么|如何|为什么|[?？]",text)))


def existing_cad_edit(text):
    return bool(_EXPLICIT_CAD_EDIT.search(text))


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
            if (family == "cad" and document_requested
                    and re.search(r"(?:当前|这张)(?:的)?\s*$", prefix)
                    and not re.search(r"(?:修改|绘制|更新|调整|编辑)\s*(?:当前|这张)(?:的)?\s*$", prefix)):
                continue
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
