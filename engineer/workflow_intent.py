"""Legacy text classifiers retained for standalone callers. Chat routing uses workflow_routing."""

import re

from workflow_routing import MAX_WORKFLOW_STEPS, WorkflowStep


_MOTION_COMMAND = re.compile(
    r"(?:请|帮我|请帮我)?(?:为(?:当前|本次|这个|该)(?:模型|装配|总装))?(?:生成|创建|新建|规划|添加)(?:一个|一份)?"
    r"(?:机构)?运动任务单(?:[，,：:\n]\s*(.{1,16000}))?[。！!]?", re.S)
_MOTION_BUILD = re.compile(
    r"(?:添加|加上|加入|加|配置|设置|建立|定义|实现|安排|生成|做).{0,8}(?:运动|驱动|移动副|转动副|往复)"
    r"|(?:让|使|驱动|带动|控制).{0,100}(?:往复|来回|转动|旋转|平移|滑动|伸出|缩回|移动|走一遍|动起来)"
    r"|(?:滑块|活塞|转轴|齿轮|摇臂|丝杆|丝杠).{0,55}(?:往复|来回|转动|旋转|平移|伸出|缩回)"
    r"|(?:实现|给.+加|给.+做).{0,15}(?:行程限位|角度限位)", re.I)
_BUILD = re.compile(r"(?:建模|建个|建一个|新建|创建|绘制|生成|画|制作|编写|编制|导出|出图|做一份|出一份)")
_EDIT = re.compile(r"(?:修改|改为|改成|更改|更新|调整|加长|缩短|放大|把.{1,30}改)")
_MODEL_CORRECTION = re.compile(r"修复|修正|纠正|改正|改型|消除.{0,12}干涉")
_SEQUENCE = re.compile(r"[，,。；;\n]?\s*(然后|之后|接着|接下来|最后|随后|再(?!次)|并且|并(?!行)|同时|另外|独立(?!零件))\s*(?=[\w\u4e00-\u9fff])")
_QUESTION = re.compile(r"^\s*(?:请问|我想知道|想了解|能否解释|为什么|如何|怎么|是否|对比|比较|what|how|why)", re.I)


def explicit_chat_only(text):
    return bool(re.search(
        r"(?:仅|只)(?:需|要)?(?:回答|讨论|分析|解释|给建议|在对话|说说|查询|查阅)"
        r"|(?:不要|不用|无需|先别|暂不)(?:实际|直接)?(?:执行|操作|建单|创建任务|生成任务|调用工作流)",
        text, re.I))


def conversation_only(text):
    """Discussion, quoted examples and explicit limits take precedence over tool vocabulary."""
    if explicit_chat_only(text) or _QUESTION.search(text) or re.search(r"(?:给我|生成|写|提供).{0,15}(?:代码|脚本|教程|示例代码)", text):
        return True
    asks_for_information = re.search(
        r"^(?:请|给我|帮我|能否|麻烦|先|\s)*(?:看看|查看|查查|查询|查一下|告诉我|说说|讲讲|了解|搜索|检索|查找|读一下|读取|总结一下)"
        r"|(?:的区别|进度如何|需要什么|能做什么|有什么用|可行吗|什么意思|是什么|支持吗|可以吗|吗[？?]?$)", text.strip())
    if asks_for_information and not re.search(
            r"(?:再|然后|并|接着|后|同时|[，,。；;])\s*(?:帮我|给我|用|使用)?[^，,。；;]{0,25}(?:生成|创建|编写|建模|添加运动|修改|绘制|出图)"
            r"|(?:用|使用)\s*Solid\s*Works.{0,20}(?:建模|创建)|(?:生成|导出|编写).{0,12}(?:报告|说明书|文档|任务单)", text, re.I):
        return True
    return bool(re.search(
        r"^(?:请|帮我|给我|请帮我)?(?:介绍|解释|讲解|对比|比较|分析一下.{0,20}工作流|举例|教我|告诉我如何)"
        r"|(?:如何|怎么|怎样|为什么|能否介绍|能不能教我|有哪些|有什么区别|是否支持|支持哪些)"
        r"|(?:查一下|查一查|查询|查找|搜索|了解|说明|讲讲).{0,48}(?:方法|教程|步骤|原理|流程|技巧|原因|功能|历史|记录)"
        r"|(?:示例|例子|比如).{0,12}(?:对话|用户|要求|请求)", text.strip(), re.I))


_DOC_INPUT = re.compile(
    r"(?:参照|参考|依据|根据|基于|读取|按照|按|查阅|来自|(?:给出|提供|上传|选中|指定)的|已有|现有|附件中?的?|从)"
    r"(?:(?!生成|导出|新建|创建|输出|编写|交付|另存|撰写|制作|整理|编制|写一|写份|做成|转成|填充|套用|建模|绘制)"
    r"[^，,。！？；;\n]){0,100}?(?:\.?docx|(?:Word|WPS)\s*(?:参数)?(?:文档|文件|报告|说明书|手册)?|说明书|报告|文档|手册|规格书)"
    r"|(?:不用|不需要|不要|无需|不必|先别|暂不)\s*(?:再|另行)?\s*(?:生成|输出|交付|编写|写|制作|导出)?"
    r"\s*(?:Word|WPS|DOCX|文档|报告|说明书)", re.I)


_EXCLUDED_OUTPUT = re.compile(
    r"(?:不要|不用|无需|不需要|不必|暂不|先别|别|不做|不生成|不画)\s*(?:再|另行)?\s*"
    r"(?:生成|制作|输出|交付|编写|写|导出|创建|做|画|添加)?\s*"
    r"(?:(?:Word|WPS|DOCX|AutoCAD|Solid\s*Works)\s*)?"
    r"(?:文档|报告|说明书|总装(?:图)?|装配体|运动|图纸|工程图|二维图|DWG|建模|出图|BOM)", re.I)


def without_input_documents(text):
    return _DOC_INPUT.sub("参考资料", _EXCLUDED_OUTPUT.sub("", text))


def requests_document(text):
    """Recognize explicit requests to produce a document, without routing Q&A by topic alone."""
    chat_only = r"(?:不用|不要|无需|不必)(?:额外)?(?:生成|导出|创建|给我|提供|出)?(?:文档|文件|Word|WPS|DOCX)|只(?:要|需)在(?:聊天|对话)(?:框)?(?:中|里)|chat only|no file"
    code_request = r"(?:写|给我|生成|用|使用)(?:一段|一个|一份)?[^。！？!?]{0,12}(?:代码|脚本).*(?:生成|导出|创建|保存)"
    if conversation_only(text) or re.search(chat_only, text, re.I) or re.search(code_request, text, re.I):
        return False
    text = without_input_documents(text)
    action = r"写|撰写|编写|起草|整理|编制|制作|创建|新建|生成|输出|导出|发给我|给我|给出(?!的)|提供(?!的)|另存|保存|(?:想要|需要)一(?:份|篇|个)|prepare|draft|create|write|export|save"
    deliverable = (
        r"DOCX|Word|WPS\s*(?:文档|文件)|说明书|报告|总结|纪要|手册|计划书|方案书|技术方案|设计方案|施工方案|"
        r"技术规格书|检验记录|验收记录|复核记录|核验记录|校核记录|核对表|文档|\breport\b|\bminutes\b"
    )
    return bool(re.search(
        rf"(?:{action})[^。！？!?]{{0,60}}(?:{deliverable})"
        rf"|(?:转换|转成|做成|生成|导出|保存|另存)(?:为|成)?\s*(?:WPS|Word|DOCX)"
        rf"|(?:{deliverable})[^。！？!?]{{0,18}}(?:格式|文件)交付", text, re.I,
    ))


_PART_LIST = re.compile(
    r"(?<![A-Za-z0-9_.-])[A-Za-z][A-Za-z0-9_-]{0,31}"
    r"(?:(?:[ \t]+|\s*[,，、和及]\s*)[A-Za-z][A-Za-z0-9_-]{0,31})+(?![A-Za-z0-9_.-])")
_NON_PART = {"solidworks", "solid", "works", "sw", "wps", "word", "excel", "autocad", "dwg", "docx",
             "xlsx", "sldprt", "sldasm", "mm", "cm", "and", "bom"}


def named_parts(text):
    """Keep user-specified identifiers intact, including their order and case."""
    for match in _PART_LIST.finditer(text):
        words = re.findall(r"[A-Za-z][A-Za-z0-9_-]*", match[0])
        names = list(dict.fromkeys(word for word in words if word.casefold() not in _NON_PART))
        if len(names) >= 2 and not re.search(r"\b(?:create|build|model|design|using|please|with|for|the|in)\b", match[0], re.I):
            return names
    return []


def parallel_requested(text):
    if re.search(r"(?:一个|单个|单件|(?<!\d)1个)(?:独立)?零件", text):
        return False
    return bool(named_parts(text) or re.search(
        r"(?:创建|建立|新建|建模|制作|构建|绘制)\s*(?:零件)?[\u4e00-\u9fff]{1,8}(?:、|和|及)[\u4e00-\u9fff]{1,8}"
        r"|分零件建模|并行|批量|分别(?:创建|建立|建模|制作)|(?:多个|多种|多件|多|(?:[两二三四五六七八九十]+|[2-9]|\d{2,})[个种件])零件"
        r"|(?:分\d+次|分批).{0,12}零件", text))


def motion_command(text):
    return _MOTION_COMMAND.fullmatch(text.strip())


def workspace_management(text):
    return bool(re.search(r"工作区|项目文件|项目目录", text) and re.search(
        r"整理|复制|移动(?!副)|改名|重命名|删除|恢复|(?:新建|创建)(?:文件夹|目录|文本)|写入", text))


def template_delivery(text):
    if conversation_only(text) or re.search(r"(?:不要|不用|无需|不套用|跳过).{0,8}(?:模板|报告|文档|说明书)", text):
        return False
    if requests_document(text):
        return True
    if re.search(r"建模|绘制|画图|出图|CAD模板|图框|创建.{0,10}(?:模型|零件|图纸)", text, re.I):
        return False
    return bool(re.search(
        r"(?:生成|编制|编写|撰写|填写|填充|做一份|出一份|出个|写一份|出).{0,28}(?:报告|说明书|文档|验收表)"
        r"|(?:模板|验收结果).{0,15}(?:填充|填写|编制|做一份|出一份|来一份)"
        r"|(?:填写|填充).{0,8}模板", text))


def action_hint(text, *, assembly=False, active_dwg=False, project=False):
    t = text.strip()
    if not t or conversation_only(t):
        return "chat"
    t = _EXCLUDED_OUTPUT.sub("", t).strip(" ，,。；;")
    if not t or re.match(r"^(?:不要|不用|不必|无需|先别|暂不)", t):
        return "chat"
    if workspace_management(t):
        return "workspace"
    if re.search(r"复测|重新验收|再验收|重新检查|再次检查", t):
        if re.search(r"运动|行程|工况", t):
            return "motion_retest"
        if assembly or project or re.search(r"总装|装配体|SolidWorks", t, re.I):
            return "solidworks_retest"
    if motion_command(t):
        return "motion_selected"
    if (_MOTION_BUILD.search(t) and not re.search(r"(?:运动|转动|滑动).{0,10}(?:会不会|能不能|是否|怎么|可行吗)|间隙.{0,10}(?:多少|合适)", t)
            and (not _BUILD.search(t) or re.search(r"添加|加上|实现.{0,5}运动|(?:现有|这个|已经|已保存).{0,8}(?:总装|装配)", t)
                 or t.startswith(("让", "使", "驱动", "现在让")))):
        return "motion_selected"
    if re.search(r"(?:图面|视觉).{0,5}复核|复核.{0,8}图面", t):
        return "cad_review"
    if re.search(r"(?:分析|检查|统计|核对).{0,12}(?:DWG|图纸)", t, re.I) and not _EDIT.search(t) and not re.search(r"哪些|多少|图层|标注|尺寸|几何|图元", t):
        if not _BUILD.search(t) or re.search(r"(?:导出|生成).{0,10}(?:Excel|XLSX|分析报告)", t, re.I):
            return "cad_inspect"
    model_edit = _EDIT.search(t) or _MODEL_CORRECTION.search(t)
    if re.search(r"静态修复|修复.{0,10}(?:静态|未通过的验收)", t):
        return "solidworks_edit"
    if re.search(r"继续.{0,6}(?:总装|装配)", t) and not project and not model_edit:
        return "solidworks_assembly"
    if re.search(r"(?:重新|重试|复用|继续|续建|恢复).{0,12}(?:工程|总装|装配|建模|保存点)|续建", t) and not model_edit:
        return "solidworks_resume"
    if (re.search(r"(?:模板|模版).{0,24}(?:填|编制|替换)|(?:填|套用).{0,20}(?:模板|模版)", t)
            or (re.search(r"(?:模板|模版).{0,24}(?:生成|写)", t) and requests_document(t))) and re.search(
                r"WPS|Word|DOCX|报告|文档|说明书", t, re.I):
        return "wps_template"
    if requests_document(t):
        return "wps_report" if re.search(r"验收|核对表|检验记录|分析报告", t) else "wps_document"
    creates_model = re.search(r"建模|(?:新建|创建|完成|建立).{0,25}(?:零件|三维模型|总装(?!图)|装配体)", t)
    if re.search(r"(?:BOM|物料清单)", t, re.I) and re.search(r"出|生成|导出|做|加|带", t) and not creates_model:
        return "solidworks_drawing"
    if solidworks_drawing_requested(t) and not creates_model:
        return "solidworks_drawing"
    if re.search(r"(?:新版|更新|按).{0,25}(?:Excel|参数表).{0,25}(?:图|DWG)|(?:图纸|DWG).{0,15}(?:按|用).{0,10}(?:Excel|参数表)", t, re.I) and active_dwg and _EDIT.search(t):
        return "cad_revision"
    if existing_cad_edit(t) or (_EDIT.search(t) and re.search(r"DWG|AutoCAD|图纸", t, re.I)):
        return "cad_edit"
    if standalone_cad_creation(without_input_documents(t), False):
        return "cad_create"
    if model_edit and (assembly or project or re.search(r"SolidWorks|\.sld(?:asm|prt)|零件|模型|导轨|滑块|总装|装配体", t, re.I)):
        return "solidworks_edit"
    if re.search(r"分零件(?:静态)?总装建模|(?:新建|创建|生成|完成|做|建|进行|执行|开始|组装|装配|保存|继续|组装成).{0,25}(?:总装|装配体)", t):
        return "solidworks_assembly"
    if (re.search(r"建模|构建|拉伸|挤出|创建|新建|建立|生成|建一个|建个|建一|做一|绘制|制作|设计|画|建成|做个|build|create", t, re.I)
            and re.search(r"Solid\s*Works|(?<![a-z])SW(?![a-z])|三维|SLDPRT|零件|建模", without_input_documents(t), re.I)):
        return "solidworks_parallel" if parallel_requested(t) else "solidworks_part"
    if re.search(r"(?:创建|生成|新建|绘制|画|制作|设计).{0,25}(?:AutoCAD|二维|DWG|图纸|一幅图|总图)|AutoCAD.{0,16}(?:创建|画|绘制)", t, re.I):
        return "cad_create"
    if re.search(r"^(?:create|draw)\b.{0,32}(?:2d|circle|drawing|dwg)|^验收[：:].*(?:视图|圆孔|矩形槽)", t, re.I):
        return "cad_create"
    if re.search(r"下一阶段|继续吧", t):
        return "solidworks_resume" if project else None
    if re.search(r"(?:搜索|检索|查找|查一查|查一下).{0,16}(?:规范|标准|知识库|网页|网上)", t):
        return "research"
    if re.search(r"工作区|项目文件|项目目录", t) and re.search(r"读|找|列|查", t):
        return "workspace"
    return None


def workflow_steps(text, **context):
    """Fast path for explicit operations and ordered clauses. Ambiguity falls through to the router."""
    if conversation_only(text):
        return [WorkflowStep(action="chat", request=text)]
    if motion_command(text):
        return [WorkflowStep(action=action_hint(text, **context), request=text)]
    fragments = _SEQUENCE.split(text)
    if len(fragments) > 1:
        steps = []
        for index, fragment in enumerate(fragments[::2]):
            fragment = fragment.strip(" ，,。；;\n")
            hint = action_hint(fragment, **context)
            if steps and steps[-1].action.startswith(("solidworks_", "motion_")) and not re.search(_CAD_FORMAT, fragment, re.I):
                if re.search(r"出(?:一张)?(?:工程)?图|(?:生成|创建|绘制|导出).{0,8}(?:工程图|BOM|物料清单)", fragment, re.I):
                    hint = "solidworks_drawing"
            if hint is None or hint == "chat" or not fragment:
                break
            link = fragments[index * 2 - 1] if index else ""
            after = len(steps) - 1 if link in {"然后", "之后", "接着", "接下来", "最后", "随后", "再"} else None
            if steps and steps[-1].action == "solidworks_assembly" and hint.startswith("motion_") and not re.search(
                    r"另一个|已有|现有|\.sldasm", fragment, re.I):
                after = len(steps) - 1
            if steps and hint == "solidworks_drawing":
                if steps[-1].action.startswith("motion_"):
                    after = len(steps) - 1
                elif steps[-1].action in {"solidworks_assembly", "solidworks_part", "solidworks_edit"}:
                    start = text.index(steps[-1].request)
                    steps[-1].request = text[start:text.index(fragment, start) + len(fragment)]
                    continue
            steps.append(WorkflowStep(action=hint, request=fragment, after=after))
        else:
            if 1 <= len(steps) <= MAX_WORKFLOW_STEPS:
                # A preparatory lookup is performed by the planner with its read tools.
                if len(steps) > 1 and all(step.action in {"research", "cad_inspect"} for step in steps[:-1]):
                    return [WorkflowStep(action=steps[-1].action, request=text)]
                if all(step.action.startswith("wps_") for step in steps) and re.match(r"导出|保存|另存", steps[-1].request):
                    return [WorkflowStep(action=steps[0].action, request=text)]
                return steps
    if hint := action_hint(text, **context):
        return [WorkflowStep(action=hint, request=text)]
    return []


# CAD extensions are often written next to Chinese text, as in “二维DWG图纸”.
_DWG = r"(?<![a-z0-9_])DWG(?![a-z0-9_])"
_CAD_FORMAT = rf"AutoCAD|{_DWG}"
_OUTPUTS = {
    "cad": _CAD_FORMAT + r"|(?:二维|2\s*[D维])\s*(?:工程)?(?:图纸|图样|图)|工程图|零件图|平面图|装配图|总装图",
    "solidworks": r"Solid\s*Works|\bSLD(?:PRT|ASM|DRW)\b|(?:三维|3\s*[D维])\s*(?:零件|模型|建模)",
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
    r"^(?:请|帮我|给我|按(?:照)?附件|根据附件|用\s*AutoCAD|[\s，,])*(?:新建|绘制|创建|生成|实现|画)"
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
_NATIVE_DRAWING = rf"装配工程图|总装工程图|工程图|零件图|装配图|总装图|(?:二维|2\s*[D维])\s*图(?:纸)?|出图|绘图|\bSLDDRW\b|{_DWG}"
_REQUESTS_OUTPUT = re.compile(r"实现|生成|创建|新建|建模|建一个|建个|绘制|画|出(?:图|一[张份套]|装配图|总装图)|制作|编写|编制|导出|"
                              r"修改|输出|需要|想要|给我一|交付|\b(?:create|generate|draw|want|need)\b", re.I)
_DRAWING_OMITTED = re.compile(r"(?:不要|不需要|不用|无需|不必|不做|取消|跳过|不|暂不)"
                              r"\s*(?:再|另行)?\s*(?:生成|输出|交付|绘制|出|画)?\s*$")


def catalog_assembly_request(text):
    """Identify installed views for which the requester wants a catalog component."""
    if re.search(r"(?:不用|不需要|无需|不要)\s*(?:使用|用|查|插入)?\s*(?:组件库|图块库)", text):
        return False
    return bool(re.search(_ASSEMBLY_DRAWING, text) and re.search(r"组件库|图块库", text))


def separate_catalog_assembly(text):
    return bool(catalog_assembly_request(text) and _ASSEMBLY_OUTPUT.search(text)
                and not _EXPLICIT_CAD_EDIT.search(text))


def solidworks_drawing_requested(text):
    """Identify native drawing deliverables directed to SolidWorks."""
    text = _EXCLUDED_OUTPUT.sub("", text)
    if re.search(r"Solid\s*Works", text, re.I) and not re.search(r"AutoCAD|DWG", text, re.I) and re.search(
            r"(?:再|并|然后|随后|最后)(?:生成|创建|绘制|导出|出)\s*(?:一张)?(?:工程图|图|BOM|物料清单)", text, re.I):
        return True
    for clause in re.split(r"[，,。！？；\r\n]", text):
        if not _REQUESTS_OUTPUT.search(clause):
            continue
        for match in re.finditer(_NATIVE_DRAWING, clause, re.I):
            prefix = clause[:match.start()]
            if _REFERENCE.search(prefix) or _DRAWING_OMITTED.search(prefix):
                continue
            # The nearest named application tells us who should produce the drawing.
            apps = list(re.finditer(rf"Solid\s*Works|{_CAD_FORMAT}", prefix, re.I))
            explicit_app = apps and re.search(r"(?:用|在|通过|交给)\s*$", prefix[:apps[-1].start()])
            native_app = (apps and re.match(r"Solid", apps[-1][0], re.I)
                          and not _REFERENCE.search(prefix[:apps[-1].start()])
                          and (explicit_app or not re.search(r"(?:三维|3\s*[D维]|建模)[^，。]{0,25}(?:和|及|、|并|再)",
                                                             prefix[apps[-1].end():], re.I)))
            if re.search(r"\bSLDDRW\b", match[0], re.I) or native_app:
                return True
            assembly_drawing = match[0] in {"装配图", "总装图", "装配工程图", "总装工程图"} or (
                match[0] in {"工程图", "出图", "绘图"}
                and re.search(r"(?:总装|装配体|整机)\s*(?:的|及|并|和)?\s*$", prefix))
            if assembly_drawing and not re.search(_CAD_FORMAT, clause, re.I) and not catalog_assembly_request(text):
                return True
    return False


def standalone_cad_creation(text, document_requested):
    """Require a fresh CAD plan for direct requests to draw a new object."""
    if document_requested or _NON_CAD_DRAWING.search(text) or solidworks_drawing_requested(text):
        return False
    if re.search(_OUTPUTS["solidworks"], text, re.I):
        return bool(re.search(r"(?:根据|基于|参照|用已有)[^。\r\n]{0,45}(?:Solid\s*Works|三维模型|SLDPRT|SLDASM)",
                              text, re.I) and _EXPLICIT_CAD_OUTPUT.search(text))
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
    if (not _REQUESTS_OUTPUT.search(text)
            or re.search(r"^\s*(?:请\s*)?(?:(?:帮我|给我|先|问)\s*)?(?:对比|比较|想了解|如何|怎么|为什么|compare)",
                         text, re.I)):
        return (), False
    if conversation_only(text):
        return (), False
    text = without_input_documents(text)
    native_drawing = solidworks_drawing_requested(text)
    matches = {}
    for family, pattern in _OUTPUTS.items():
        if family == "cad" and native_drawing:
            pattern = _CAD_FORMAT
        elif family == "solidworks" and native_drawing:
            pattern += r"|装配(?:工程)?图|总装(?:工程)?图"
        if family == "wps" and not document_requested:
            continue
        for match in re.finditer(pattern, text, re.I):
            prefix = text[max(0, match.start() - 14):match.start()]
            if (family == "cad" and native_drawing and match[0].casefold() == "dwg"
                    and solidworks_drawing_requested(re.split(r"[，,。！？；\r\n]", text[:match.end()])[-1])):
                continue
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
        aliases = {"cad": r"|2\s*[D维]|二维", "solidworks": r"|3\s*[D维]|三维", "wps": ""}
        explicit = {family: re.search(_OUTPUTS[family] + aliases[family], clause, re.I) for family in ordered}
        if all(explicit.values()):
            sequence = sorted(ordered, key=lambda family: explicit[family].start())
            if all(_ORDER.search(clause[explicit[a].end():explicit[b].start()]) for a, b in zip(sequence, sequence[1:])):
                return tuple(sequence), True
    gaps = [text[matches[a].end():matches[b].start()] for a, b in zip(ordered, ordered[1:])]
    if not any(_JOIN.search(gap) for gap in gaps):
        return (), False
    return tuple(ordered), all(_ORDER.search(gap) for gap in gaps)
