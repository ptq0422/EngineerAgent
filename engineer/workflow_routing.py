"""Structured plans shared by the model router and the main chat tools."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


WORKFLOW_NAMES = {"cad": "AutoCAD 二维图纸", "solidworks": "SolidWorks 三维模型", "wps": "WPS 文档"}

SubmissionAction = Literal[
    "cad_create", "cad_edit", "cad_revision",
    "solidworks_part", "solidworks_parallel", "solidworks_assembly", "solidworks_edit", "solidworks_drawing",
    "solidworks_resume", "solidworks_retest",
    "motion_selected", "motion_retest",
    "wps_document", "wps_report", "wps_template",
]
WorkflowAction = Literal[SubmissionAction, "cad_inspect", "cad_review", "solidworks_batch_read",
                         "workspace", "workspace_write", "research", "chat"]
MAX_WORKFLOW_STEPS = 8
JOINT_FAMILY = {
    "cad_create": "cad", "solidworks_part": "solidworks", "solidworks_parallel": "solidworks",
    "solidworks_assembly": "solidworks", "wps_document": "wps", "wps_report": "wps",
}


class WorkflowStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: WorkflowAction
    request: str = Field(min_length=1, max_length=16000, description="用户为这一步给出的完整原文及其规格")
    after: int | None = Field(default=None, ge=0, strict=True, description="依赖某个在先步骤时填它的零起始下标，独立步骤留空")
    native_drawing: bool = Field(default=False, description="明确要同时交付 SolidWorks 原生工程图")
    include_bom: bool = Field(default=False, description="明确要求出物料清单")
    use_active_dwg: bool = Field(default=False, description="明确以当前打开的 DWG 作为输入")
    catalog_assembly: bool = Field(default=False, description="用组件库生成 AutoCAD 安装示意图")
    require_dimensions: bool = Field(default=False, description="CAD 工程图、零件图需要原生尺寸标注，用户明确免标时为假")
    staged_delivery: bool | None = Field(default=None, description="SolidWorks 明确要求分阶段交付时为真，明确仅做当前阶段时为假，未指定则省略")
    part_ids: list[str] = Field(default_factory=list, max_length=100, description="批量建模时原文中指定的零件代号，保持原顺序和大小写")
    confirm_first: bool = Field(default=False, description="用户要求先确认再执行")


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


MODELING_GUIDANCE = (
    "solidworks_part 表示单任务建模，一张有序操作图可以创建一个或多个零件，明确单任务或分阶段交付时可用。"
    "明确并行、批量创建独立零件或附件含多种待建零件时用 solidworks_parallel。按原文列出本轮指定的 part_ids。"
    "明确要求总装或本轮超过10种待建零件时用 solidworks_assembly，按静态总装处理，不添加运动。"
    "按不同零件型号计数，不累计重复实例、孔数和特征数。明确只交付零件或不要总装时尊重该要求。"
)

_NO_ASSEMBLY = re.compile(
    r"(?:不需要|不要|无需|不用|不要求|不含|不涉及|禁止|不|免)\s*(?:创建|生成|进行|做|出|建)?\s*(?:总装|装配)"
    r"|(?:仅|只)(?:交付|建模|创建|做)零件")
_PART_COUNT = re.compile(
    r"(?<![\d.])(\d{1,4}|[一二两三四五六七八九十百]+)\s*(?:个|种|款|件)?\s*(?:不同的?|独立的?)?零件")


def large_build(request, parts):
    if _NO_ASSEMBLY.search(request):
        return False
    return len({p.strip().casefold().removesuffix(".sldprt") for p in parts}) > 10


def _over_ten(request):
    for match in _PART_COUNT.finditer(request):
        prefix = request[:match.start()].rstrip()
        if prefix.endswith(("不超过", "最多", "至多", "少于", "不足", "不多于")):
            continue
        count = match[1]
        if count in {"10", "十", "一十"} and prefix.endswith(("超过", "多于", "大于")):
            return True
        if count.isdecimal():
            if int(count) > 10:
                return True
        elif "百" in count or ("十" in count and count not in {"十", "一十"}):
            return True
    return False


def modeling_action(action, request, part_ids=()):
    if action not in {"solidworks_part", "solidworks_parallel", "solidworks_assembly"}:
        return action
    if not _NO_ASSEMBLY.search(request):
        if action == "solidworks_assembly" or _over_ten(request) or large_build(request, part_ids or named_parts(request)):
            return "solidworks_assembly"
    if re.search(r"单任务|单零件建模|(?:一次|一个|同一|单个)任务|一张任务单", request):
        return "solidworks_part"
    if action == "solidworks_assembly":
        return "solidworks_parallel"
    return action


def validate_steps(steps, request):
    seen = set()
    for index, step in enumerate(steps):
        if not step.request.strip() or step.request not in request:
            raise ValueError("每个步骤必须引用本轮用户原文。")
        if step.after is not None and step.after >= index:
            raise ValueError("after 只能引用排在本步骤之前的步骤，序号从 0 开始。")
        if any(not name.strip() or name not in request for name in step.part_ids):
            raise ValueError("零件代号必须来自本轮原文。")
        step.action = modeling_action(step.action, step.request, step.part_ids)
        key = (step.action, step.request.strip(), step.after)
        if key in seen:
            raise ValueError("请合并重复步骤，或分别引用对应的不同原文。")
        seen.add(key)
    return steps


class WorkflowRouting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    continue_previous: bool = Field(default=False, description="仅当用户在回答 pendingRequest 的待确认问题时为真")
    steps: list[WorkflowStep] = Field(min_length=1, max_length=MAX_WORKFLOW_STEPS)


class SubmissionStep(WorkflowStep):
    action: SubmissionAction


class WorkflowBatchSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_request: str = Field(min_length=1, max_length=16000, description="本轮用户请求完整原文")
    steps: list[SubmissionStep] = Field(min_length=1, max_length=MAX_WORKFLOW_STEPS)
    selected_files: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def check_steps(self):
        validate_steps(self.steps, self.user_request)
        return self


SOLIDWORKS_EDIT_GUIDANCE = (
    "用户要求改动已有 SolidWorks 模型、零件或装配体时优先用 solidworks_edit，包括改尺寸、增删特征、"
    "调整组件位置或配合、消除干涉、修正建模错误和根据校核结果改错。即使原规格不变或用户说“继续修复”，"
    "只要要求改动已有模型，仍用 solidworks_edit。仅按原规格继续未完成或中断的工程用 solidworks_resume，"
    "只复测静态结果用 solidworks_retest。仅询问原因、方法或明确不修改时保持只读。"
)


ROUTING_PROMPT = (
    "你是工程工作台的意图路由器。输出 JSON，遵守 schema。只识别当前消息明确要执行的工作，不执行工具。"
    "默认返回一个 chat 步骤。解释、建议、比较、查阅文件内容或模型尺寸只读回答。单纯检索用 research，只读文件管理用 workspace，只有用户明确要求写入、移动、复制或删除工作区文件才用 workspace_write。"
    "若用户正在回答 pendingRequest 的问题，置 continue_previous 为真，并按 pendingRequest 原文列出待规划的步骤。否则仅 request 是本轮指令。最近对话、文件、任务状态仅帮助理解指代，不得从中恢复未要求的操作。"
    "根据目标产物判断，参考资料、已打开的文件、否定和举例都不是交付要求。先查资料再建模等查询是规划的输入，合成一步并保留完整原文。"
    f"批量只读盘点多个已存模型用 solidworks_batch_read。建模任务包含参数验收。{MODELING_GUIDANCE}"
    "只有交付文档才用 WPS，参数文档作为建模依据时不得生成 WPS 任务。"
    "CAD 新建用 cad_create，修改已有 DWG 用 cad_edit，按新版 Excel 修订用 cad_revision，只读分析用 cad_inspect，图面复核用 cad_review。"
    f"{SOLIDWORKS_EDIT_GUIDANCE}"
    "motion_selected 以用户选中、引用或指定的已保存 SLDASM 文件为来源添加运动。不得自动选用本对话的静态总装交付记录。"
    "未选模型但确实要求给机构添加运动，也用 motion_selected，后端会询问来源。复测已有运动用 motion_retest。"
    "静态建模、总装和静态验收均不添加运动效果。行程、转角、可动方向等仅作设计条件。"
    "仅当本轮明确要求实际添加运动或求解时才另列 motion_selected，不能从附件、历史任务或否定表述推断。"
    "编制工程设计说明书、工程验收报告、参考已有文档仿写或局部修订文档统一用 wps_template，不必显式提到模板。"
    "明确不用模板或只对当前打开 DWG 做专项核对时仍按原文档或报告路径。"
    "用户明确按模板编写、填充工程文档时用 wps_template。根据历史任务、模型验收结果写报告是文档交付，不要重新验收或修改模型。"
    "仅选择模板、询问写法或拿文档作为建模依据时不得提交文档任务。"
    "讨论运动原理、可行性或获取建议属于 chat。WPS 区分新文档、核对报告、模板填充。使用当前 DWG 时设置 use_active_dwg。"
    "用户选中的文件只用于判断来源。明确指定先后次序或需要前面产物时填 after，互不相关的任务留空。"
    "不同交付物逐项列出，例如同时交付 DWG、三维模型和说明书是三个独立步骤。"
    "零件或静态装配及其原生工程图合并为一步并设置 native_drawing，明确要求物料清单时设置 include_bom。总装、添加运动、运动后的出图要依次列出并绑定 after。明确要给本轮新建的总装添加运动时，用 motion_selected 并以 after 指向生成该总装文件的步骤。"
    "多个属于同一软件的任务也要逐项列出，但一个工作流的内在步骤合并，如新建静态总装包含所需零件。"
    "除非必要，不要输出有默认值的字段。请求只读讨论、明确拒绝执行、举例或询问操作方法时返回 chat。"
    "每项 request 必须逐字摘录本轮的连续原文，保留尺寸、单位、名称和版本。无法拆分共享条件时可引用完整请求。不要添加用户未要求的工作。"
)
