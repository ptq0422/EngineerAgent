"""Modeling scope and comparison helpers for saved SolidWorks work orders."""

import json
import re
from pathlib import PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

from agent_activity import activity
from agent_react import TEXT_STREAM, run_react
from engineering_parameters import FACTORS, source_unit
from solidworks_inspection_skills import requires_pose
from solidworks_measurement_engine import (COMPONENT_RULES, COUNT_LABEL, boundary_specification, compile_rule,
                                          count_number, excluded_requirement)

REFERENCE_MARKER = "\n\n引用（文件路径与图元句柄）："

_STAGED_REQUEST = re.compile(
    r"分\s*(?:成|为)?\s*(?:[2-9]|[1-9]\d+|[两二三四五六七八九十]+)\s*个?\s*(?:阶段|批次?|次|步(?:骤)?)"
    r"|第\s*(?:\d+|[一二三四五六七八九十]+)\s*(?:个?阶段|批)"
    r"|阶段\s*(?:[1-9]\d*|[一二三四五六七八九十]+)"
    r"|(?:^|本轮|本次|这次|当前|先)\s*(?:仅|只)\s*(?:做|创建|建立|生成|分析|整理|建模|建|处理|完成)"
    r"|\b(?:phase|stage|batch)\s+[1-9]\d*\b|\b(?:first|second|third)\s+(?:phase|stage|batch)\b",
    re.I,
)
_CONTINUE_STAGE = re.compile(r"下一(?:阶段|批|步)|继续(?:建模|建|做|完成|下一批)|\bnext (?:phase|stage|batch)\b", re.I)

SCOPE_PROMPT = (
    "确定本轮 SolidWorks 分批建模的对象，只输出符合 schema 的 JSON。"
    "最新用户要求优先，conversation 用于理解已选范围、更正、此前批次及用户认可的分工。"
    "sources 是参考资料，从中识别零件清单、总装和依赖，不整理尺寸、位置、公差或验收参数。"
    "用户已经指定本阶段的对象、数量或分组时严格遵守。仅给出数量或要求你分批时，按资料中的分组和依赖安排，"
    "每个零件型号只安排一次，不把装配实例数量当作零件数。零件和总装用原文的唯一文件基名或代号，省略扩展名。"
    "要求分成 N 批完成全部建模时，从本轮起返回完整的剩余批次，第一项是本轮，覆盖用户指定的全部建模对象。"
    "用户要求本轮只做某一批、只做指定对象、等待再开始下一批，或只继续下一批时，仅返回当前一项。"
    "instructions 简述当前批的边界或设计依赖。parts 是本阶段要建模的独立零件，assemblies 是本阶段要建的子装或总装。"
    "已保存且本阶段装配仅引用的零件写入 reference_parts。仅为建一个零件而参考后续接口时，在 instructions 说明，不增加建模对象。"
    "只要用户请求建模就必须明确当前对象。缺少零件清单或无法确定边界时返回空 stages，并在 question 中说明具体缺项。"
)

class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_id: str
    quote: str = Field(min_length=1, max_length=800)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    subject: str = Field(min_length=1, max_length=150)
    reading: str = Field(min_length=1, max_length=200)
    kind: Literal["geometry", "property", "relation", "component_count", "component_type_count",
                  "component_group_count", "component_origin", "motion"]
    occurrence: str = Field(default="", max_length=100)


class InstanceOrder(Evidence):
    part: str = Field(min_length=1, max_length=150)
    axis: Literal["X", "Y", "Z"]
    labels: list[str] = Field(min_length=2, max_length=40)


class Condition(Evidence):
    kind: Literal["unit", "tolerance", "context"]
    parameter: str = Field(min_length=1, max_length=120)
    specification: str = Field(min_length=1, max_length=400)
    quantity: Literal["length", "angle"] | None = None
    target: str = Field(default="", max_length=150)


class Parameter(Evidence):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    parameter: str = Field(min_length=1, max_length=120)
    specification: str = Field(min_length=1, max_length=400)
    unit: str = Field(default="", max_length=20)
    quantity: Literal["length", "angle", "count"] | None = None
    unit_basis: Evidence | None = None
    tolerance_basis: Evidence | None = None
    criteria: bool = False
    observation: Observation | None = None
    spatial_relation: bool = False
    frame: Literal["part", "assembly", "motion"] | None = None
    group: str = Field(default="", max_length=100)
    axis: Literal["X", "Y", "Z"] | None = None
    instances: int | None = Field(default=None, ge=1, le=100000)
    count_basis: Evidence | None = None
    whole_model: bool = False
    dimension_name: str = Field(default="", max_length=200)
    target: str = Field(default="", max_length=150)


class ParameterTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parameters: list[Parameter]
    conditions: list[Condition] = Field(default_factory=list)
    orders: list[InstanceOrder] = Field(default_factory=list)


class Measurement(Parameter):
    observation: Observation


class RequirementAnalysis(ParameterTable):
    parameters: list[Measurement]
    conditions: list[Condition]
    orders: list[InstanceOrder]


class ModelingStage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=120)
    parts: list[str] = Field(default_factory=list)
    assemblies: list[str] = Field(default_factory=list)
    reference_parts: list[str] = Field(default_factory=list)
    instructions: str = Field(default="", max_length=1500)


class ModelingScope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stages: list[ModelingStage]
    question: str = Field(default="", max_length=500)


def model_name(value):
    name = PureWindowsPath(value.strip()).name.casefold()
    return name.removesuffix(".sldprt").removesuffix(".sldasm")


def scope_output_error(stage, parts, assemblies):
    differences = []
    for expected, submitted in ((stage["parts"], parts), (stage["assemblies"], assemblies)):
        wanted = {model_name(name): name for name in expected}
        actual = {model_name(name): name for name in submitted}
        if extra := actual.keys() - wanted.keys():
            differences.append("超出本阶段范围：" + "、".join(actual[key] for key in actual if key in extra))
        if missing := wanted.keys() - actual.keys():
            differences.append("缺少本阶段模型：" + "、".join(wanted[key] for key in wanted if key in missing))
    return "。".join(differences)


def current_modeling_stage(scope):
    return scope["stages"][scope["current"] - 1]


def scope_requirements(draft, stage):
    models = {model_name(name) for name in [*stage["parts"], *stage["assemblies"]]}
    assembly = bool(stage["assemblies"])
    assembly_parts = models | {model_name(name) for name in stage["reference_parts"]} if assembly else models

    def applies(row):
        target = model_name(row.target)
        if row.frame in {"assembly", "motion"} or row.observation.kind.startswith("component_") or row.observation.kind == "motion":
            return assembly and target in assembly_parts
        return target in models

    return draft.model_copy(update={
        "parameters": [row for row in draft.parameters if applies(row)],
        "conditions": [row for row in draft.conditions if not row.target or model_name(row.target) in assembly_parts],
        "orders": [row for row in draft.orders if assembly and model_name(row.part) in assembly_parts],
    })


_UNITS = r"(?<![a-zA-Z])(?:mm\^3|mm³|mm|cm|in|ft|m|deg|count|pcs|毫米|厘米|英寸|英尺|米|度|°|个|件|齿|kg)(?![a-zA-Z0-9³^])"
_UNIT = re.compile(_UNITS, re.I)
_TOLERANCE = re.compile(rf"±\s*(\d+(?:\.\d+)?)\s*({_UNITS})?", re.I)
_SCALAR = re.compile(rf"(?:[ΦφØ⌀Rr]\s*)?[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\s*(?:{_UNITS})?", re.I)
_ATTACHED_UNIT = re.compile(rf"\d\s*({_UNITS})", re.I)
_UNIT_HEADER = re.compile(rf"[（(]\s*({_UNITS})\s*[）)]|(?:单位\s*[:：]?|[|｜])\s*({_UNITS})", re.I)
_POINT_OR_BOUNDARY = re.compile(
    rf"[（(]\s*[+-]?[\d.]+(?:\s*[,，]\s*[+-]?[\d.]+){{2}}\s*[）)]|"
    rf"[XYZ]\s*[=＝]\s*(?:±\s*[\d.]+|[+-]?[\d.]+\s*(?:{_UNITS})?\s*(?:至|到|~|～)\s*[+-]?[\d.]+)\s*(?:{_UNITS})?", re.I)
_IDENTITY = re.compile(
    r"(?:(?:当前|目标|本)?(?:零件|总装|装配体|模型|产品|项目|任务|文件|设计对象|图纸|成果))?"
    r"(?:型号及名称|型号与名称|名称及型号|名称与型号|型号|名称|标题|文件名|图号|编号|代号|标识|代称)"
    r"|(?:part|assembly|model|product|file|project)\s*(?:name|number|id|title|model)", re.I,
)
_CRITERIA = re.compile(r"公式|函数定义|(?:曲线|边界|轮廓)函数$|参数关系|默认.*(?:公差|偏差|验收)|(?:长度|尺寸|线性|角度)单位|一般公差")
_DEFAULT = re.compile(r"默认|未注|未标注|一般公差|统一公差")
_TOLERANCE_LABEL = re.compile(
    r"^(?:全局|统一|一般|默认|验收|未注|未标注)?\s*(长度|尺寸|线性|角度)\s*(?:尺寸)?\s*(?:允许偏差|允许误差|公差)$")
_UNIT_DECLARATION = re.compile(r"(?:长度|尺寸|线性|角度)\s*单位|(?:length|angle)\s+units?", re.I)
_QUANTITIES = {"angle": r"角度|压力角|圆心角|角间隔|倾角|斜角|螺旋角|转角",
               "length": r"长度|宽度|板厚|总宽|齿宽|间距|孔距|轴距|直径|孔径|半径|深度|高度|总高|厚度|总长|坐标|位移|(?:中心|孔心|原点|底面|顶面|起点|终点)\s*[XYZ]|[XYZ]\s*(?:起点|终点|向范围|向?边界)"}


def unit_kind(unit):
    return "length" if unit in FACTORS else {"deg": "angle", "count": "count"}.get(unit)


def normalized_unit(value):
    return source_unit(value) or {"mm^3": "mm³", "mm³": "mm³", "kg": "kg", "齿": "count"}.get(str(value).casefold())


_RELATION = re.compile(
    r"贯穿|贯通|穿透|沿\s*[XYZ]\s*穿|两两组合|正负组合|同轴|共轴|同心|平行|垂直|相切|对称|齐平|重合|共面|贴合|轴向固定|轴向锁定|干涉|相交|合并为一体|"
    r"through\s*all|coaxial|concentric|parallel|perpendicular|interference", re.I)
_DIRECTION = re.compile(r"(?:沿|向|朝)?\s*[+＋−-]?\s*[XYZ]\s*(?:轴|方向|侧|向|正向|负向)?", re.I)
_PROPERTY = re.compile(r"材料|材质|牌号|标准件型号|material|grade", re.I)
_PROCESS_NOTE = re.compile(r"^(?:无|不做|不作|无需|不设|不加工|不带|不含|不进行|取消|省略|禁止).*(?:圆角|倒角|变位|修形|磨削|加工|热处理)")
_CONSTRUCTION = re.compile(
    r"(?:第\s*(?:1|一)\s*齿|首齿|初始齿|起始齿|第一轮齿|阵列起始|阵列首项).*(?:方位|方向|朝向|中心线|定位)|"
    r"齿向(?:类型|分类|要求)?$|齿形类型|齿廓类型|过渡线端点|齿根连接轮廓|圆弧端点方位|建模步骤|加工方式|推导|计算过程")
_FORMULA = re.compile(
    r"[a-zα-ω]\w*\s*[(（]\s*[a-zα-ω][a-zα-ω0-9_,，\s]*[)）]\s*[=＝±∓]|"
    r"(?:^|[\s:：])[a-wα-ω]\w*\s*[=＝]\s*(?:[a-zα-ωπ]|.*[*/×÷])", re.I)


def measurable_parameter(name, specification, target=""):
    """Exclude descriptive labels and construction references even when marked spatial."""
    if _IDENTITY.fullmatch(re.sub(r"[\s/／·：:_-]+", "", name)):
        return False
    value = re.sub(r"[，,、\s]", "", specification)
    if _PROCESS_NOTE.search(value) or re.fullmatch(r"(?:无|不需要|无需|不做|不作|不设|不加工)", value):
        return bool(re.search(r"干涉|相交", name))
    if _CONSTRUCTION.search(target + name) or _CONSTRUCTION.search(specification) or "系数" in name:
        return False
    if value in {"直齿", "斜齿", "人字齿", "直齿轮", "斜齿轮"} or re.search(r"[±∓][θαβρ]", value):
        return False
    if _DIRECTION.fullmatch(value):
        return bool(re.search(r"槽|孔|轴线|轴向|基准轴|keyway|bore|axis", target + name, re.I))
    return bool(_PROPERTY.search(name) or re.search("轴向固定|轴向锁定|端面贴合", name) or _RELATION.search(value) or re.search(r"\d", specification)
                or (COUNT_LABEL.search(name) and count_number(value, name) is not None))


def split_constraints(table):
    """Keep the original quote and independent IDs for contact and axial restraint."""
    rows = []
    used = {row["id"] for row in table["parameters"]}
    index = len(used) + 1
    for row in table["parameters"]:
        if row.get("criteria"):
            rows.append(row)
            continue
        label = row["parameter"]
        if (re.search("轴向固定|轴向锁定", label) and re.search("贴合|重合|共面", label)
                and row.get("frame") != "part" and not re.search("全程|运动中|滑动时|伸出|缩回|极限位置", label)):
            while f"P{index:03d}" in used:
                index += 1
            extra = f"P{index:03d}"
            used.add(extra)
            contact = re.sub("轴向(?:固定|锁定)(?:并且|并|与|和|、)?", "", label)
            fixed = re.sub("(?:并且|并|与|和|、)?(?:贴合|重合|共面)", "", label)
            for key, parameter, kind in [(row["id"], contact, "contact"), (extra, fixed, "axial_fixed")]:
                item = {**row, "id": key, "parameter": parameter, "frame": "assembly", "constraint": kind,
                        "constraintGroup": row["id"]}
                item["rule"] = compile_rule(item, table["parameters"])
                rows.append(item)
        elif row.get("frame") == "assembly" and re.search("端面贴合|端面重合|端面共面", label) and not requires_pose(row):
            rows.append({**row, "constraint": "contact"})
        elif row.get("frame") != "part" and re.search("轴向固定|轴向锁定", label) and not requires_pose(row):
            rows.append({**row, "frame": "assembly", "constraint": "axial_fixed"})
        else:
            rows.append(row)
    return {**table, "parameters": rows}


def partition_requirements(table):
    deferred, current = [], []
    for row in table.get("parameters", []):
        (deferred if not row.get("criteria") and requires_pose(row) else current).append(row)
    return {**table, "parameters": current}, {"parameters": deferred}


def _remove_component_interfaces(manifest, rows):
    # Counts and origins use saved occurrences, including when an older plan proposed a face.
    keys = {row["id"] for row in rows if (row.get("rule") or {}).get("op") in COMPONENT_RULES}
    if not keys:
        return
    assembly = manifest["assembly"]
    assembly["interfaces"] = [item for item in assembly.get("interfaces", ()) if item["requirement"] not in keys]
    if deferred := manifest.get("staticDeferred"):
        for key in keys:
            deferred.pop(key, None)
        if not deferred:
            manifest.pop("staticDeferred")


def prepare_static(plan):
    from solidworks_assembly_acceptance import interface_problem

    manifest = plan["parallelBuild"]
    assembly = manifest["assembly"]
    if assembly.get("motions"):
        raise ValueError("请只提交静态总装。运动任务在交付后由用户发起。")
    assembly.pop("motions", None)
    table = plan["modelRequirements"]
    current = table["parameters"]
    _remove_component_interfaces(manifest, current)
    deferred = dict(manifest.get("staticDeferred", {}))
    bindings = {i["requirement"]: i for i in assembly["interfaces"]}
    for row in current:
        if not row.get("constraint") or row.get("criteria") or row["id"] in deferred:
            continue
        key = row["id"]
        item = bindings.get(key)
        if not item and row.get("constraintGroup"):
            item = next((bindings[r["id"]] for r in current if r.get("constraintGroup") == row["constraintGroup"]
                         and r["id"] in bindings), None)
        if not item or not item.get("right") or any(not item[s].get("axis") or
                not item[s]["selector"].startswith("plane_") for s in ("left", "right")):
            deferred[key] = "需要绑定两个零件的端面和局部轴，贴合用 coplanar，轴向固定用 axial_fixed。"
            continue
        bindings[key] = {**item, "requirement": key,
                         "operation": "coplanar" if row["constraint"] == "contact" else "axial_fixed"}

    def endpoints(i):
        return {(i[s]["part"], i[s].get("instance"), i[s].get("axis")) for s in ("left", "right")}

    for row in current:
        key = row["id"]
        if key in deferred or key not in bindings:
            continue
        if problem := interface_problem(row, bindings[key]):
            deferred[key] = problem
            continue
        if row.get("criteria") or not row.get("constraintGroup"):
            continue
        other = bindings.get(row["constraintGroup"])
        if other and row["constraintGroup"] not in deferred and endpoints(bindings[key]) != endpoints(other):
            deferred[key] = "贴合与轴向固定须绑定同一实例对和方向。"
    assembly["interfaces"] = [item for key, item in bindings.items() if key not in deferred]
    if deferred:
        manifest["staticDeferred"] = deferred
    plan["stageKind"] = "static"


def is_condition(row):
    """Keep references out of measurement IDs, including imported pre-schema work orders."""
    if row.get("criteria") or row.get("kind") in {"unit", "tolerance", "context"}:
        return True
    if row.get("directMeasurement"):
        return False
    name, spec = row.get("parameter") or "", str(row.get("specification") or "").strip()
    # A standalone uncertainty has no nominal. Preserve signed pairs and actual boundaries.
    if _TOLERANCE.fullmatch(spec) and not re.search(
            r"边界|两侧|组合|对称|[XYZ]\s*[=＝]\s*±", name + row.get("quote", "")):
        return True
    if row.get("observation"):
        return False
    return bool(_TOLERANCE_LABEL.fullmatch(name) or _CRITERIA.search(name))


def _condition(row):
    item = {k: v for k, v in row.items() if k not in {"id", "criteria", "rule", "comparison", "observation"}}
    if _TOLERANCE.fullmatch(item.get("specification", "")):
        item.setdefault("kind", "tolerance")
    return item


def split_conditions(rows, conditions=()):
    measurements, references = [], list(conditions)
    for row in rows:
        if is_condition(row):
            item = _condition(row)
            if item not in references:
                references.append(item)
        else:
            measurements.append(row)
    return measurements, references


def _applies_to(name, quote, owner, target):
    if not owner or owner == target:
        return True
    # A workbook-wide unit convention may be filed under the assembly's name.
    return bool(_UNIT_DECLARATION.search(name) and re.search(r"全局|全表|统一|通用", name)
                and not re.search(r"仅限|仅用于|仅适用", quote))


def complete_comparison(row, conditions, *, quantity=None):
    """Restore missing comparison metadata on stored rows without changing the quoted specification."""
    if not row.get("parameter") or not row.get("specification"):
        return row
    name, spec = row["parameter"], row["specification"]
    old = row.get("comparison") or {}
    if is_condition(row):
        return row
    if old.get("unit"):
        if old.get("tolerance") is not None or unit_kind(old["unit"]) not in {"length", "angle"}:
            return row
        if not any(c.get("kind") == "tolerance" for c in conditions):
            return row
    origin = {k: row[k] for k in ("source", "sourceId", "quote") if k in row}
    origin.setdefault("quote", spec)
    if COUNT_LABEL.search(name) and (number := count_number(spec, name)) is not None:
        return {**row, "comparison": {**old, "expected": str(number), "unit": "count", "unitSource": origin}}
    declarations = [(c["parameter"], c) for c in conditions if c.get("quote") and c.get("parameter")
                    and c.get("kind") != "context"
                    and (c.get("source") or c.get("sourceId")) == (row.get("source") or row.get("sourceId"))
                    and _applies_to(c["parameter"], c["quote"], c.get("target"), row.get("target"))]
    if not declarations:
        return row
    candidate = Parameter.model_construct(parameter=name, specification=old.get("expected", spec),
                                          axis=row.get("axis"), quantity=quantity)
    inferred = comparison_data(candidate, origin, declarations, {}, known_unit=old.get("unit"))
    merged = {**inferred, **old}
    return {**row, "comparison": merged} if merged != old and merged.get("unit") else row


def complete_comparisons(rows, conditions):
    enriched = [complete_comparison(row, conditions) for row in rows]
    for original, row in zip(rows, enriched):
        if original is not row:
            row["rule"] = compile_rule(row, enriched)
    return enriched


def refresh_static_rules(plan):
    """Upgrade just the affected rules on a copy, preserving IDs referenced by saved features."""
    table = plan.get("modelRequirements", {})
    rows = table.get("parameters", [])
    motion = (plan.get("motionIntent") or {}).get("parameters", [])
    retained, conditions = split_conditions(rows, table.get("conditions", ()))
    pending, conditions = split_conditions(motion, conditions)
    if conditions:
        table["conditions"] = conditions
    rows[:] = complete_comparisons(retained, conditions)
    motion[:] = complete_comparisons(pending, conditions)
    for row in rows:
        if not row.get("parameter") or not row.get("specification"):
            continue
        rule = compile_rule(row, rows)
        if rule.get("magnitude") or rule["op"] in COMPONENT_RULES or rule["op"] == "interval":
            row["rule"] = rule
    if plan.get("parallelBuild"):
        _remove_component_interfaces(plan["parallelBuild"], rows)


def measurement_table(requirements):
    """Keep conditions available to modeling and acceptance without assigning measurement IDs."""
    measurements, conditions = split_conditions(requirements["parameters"], requirements.get("conditions", ()))
    parameters = []
    for row in measurements:
        name, spec = row["parameter"], row["specification"]
        if excluded_requirement(name, spec) or _FORMULA.search(spec):
            continue
        if row.get("directMeasurement"):
            parameters.append(dict(row))
        elif measurable_parameter(name, spec, row.get("target", "")):
            parameters.append(dict(row) if row.get("id") else {**row, "id": f"P{len(parameters) + 1:03d}"})
    parameters = [complete_comparison(row, conditions) for row in parameters]
    for row in parameters:
        row["rule"] = compile_rule(row, parameters)
    return {**requirements, "parameters": parameters, "conditions": conditions}


def evidence(entry, sources):
    if entry and (source := sources.get(entry.source_id)):
        quote = entry.quote
        if quote not in source["text"]:
            quote = quote.removesuffix("。").rstrip()
        if quote and quote in source["text"]:
            return {"source": source["label"], "sourceId": entry.source_id, "quote": quote}
    return None


def scoped_value(candidates):
    # Scope-wide declarations with different values require explicit evidence on the row.
    values = {value for value, _ in candidates}
    return candidates[0] if len(values) == 1 else (None, None)


def _default_applies(name, item, quantity):
    if item.get("kind"):
        return item["kind"] == "tolerance" and item.get("quantity", quantity) == quantity
    if label := _TOLERANCE_LABEL.fullmatch(name):
        return quantity == ("angle" if label[1] == "角度" else "length")
    return bool(_DEFAULT.search(name + item["quote"]))


def _declared_units(name, basis, quantity):
    if basis.get("kind"):
        if basis["kind"] != "unit" or basis.get("quantity", quantity) != quantity:
            return
    elif not _UNIT_DECLARATION.search(name + basis["quote"]):
        return
    # The 度 in 长度 or 角度 is part of the label, not evidence for degrees.
    text = re.sub(r"长度|角度|宽度|高度|厚度|深度|精度", "", basis["quote"])
    for match in _UNIT.finditer(text):
        unit = normalized_unit(match[0])
        if unit_kind(unit) == quantity:
            yield unit, basis


def comparison_data(row, origin, declarations, sources, *, known_unit=None):
    unit_basis = evidence(row.unit_basis, sources)
    unit = known_unit
    nominal, separator, deviation = row.specification.partition("±")
    inline_tolerance = bool(separator and _SCALAR.fullmatch(nominal.strip()) and _TOLERANCE.fullmatch(separator + deviation))
    numeric = bool(re.search(r"\d", row.specification))
    if not numeric:
        return {}
    measured_text = nominal if inline_tolerance else row.specification
    nominal_units = {normalized_unit(match[1]) for match in _ATTACHED_UNIT.finditer(measured_text)}
    if len(nominal_units) == 1:
        unit, unit_basis = next(iter(nominal_units)), origin
    elif row.unit or unit_basis:
        cited_units = set()
        if unit_basis:
            citation = unit_basis["quote"]
            cited_units = {normalized_unit(match[1]) for match in _ATTACHED_UNIT.finditer(citation)}
            cited_units.update(normalized_unit(match[1] or match[2]) for match in _UNIT_HEADER.finditer(citation))
            if _UNIT.fullmatch(citation):
                cited_units.add(normalized_unit(citation))
        wanted = normalized_unit(row.unit) or (next(iter(cited_units)) if len(cited_units) == 1 else None)
        values_with_unit = re.compile(rf"{re.escape(row.specification)}\s*(?:[|｜]\s*)?({_UNITS})", re.I)
        local_units = {normalized_unit(match[1]) for match in values_with_unit.finditer(origin["quote"])}
        if wanted in local_units:
            unit, unit_basis = wanted, origin
        elif unit_basis and wanted in cited_units:
            unit = wanted
        elif wanted and any(normalized_unit(match[1] or match[2]) == wanted for match in _UNIT_HEADER.finditer(origin["quote"])):
            unit, unit_basis = wanted, origin
    if unit is None and inline_tolerance and (inline := _TOLERANCE.fullmatch(separator + deviation)) and inline[2]:
        unit, unit_basis = normalized_unit(inline[2]), origin
    is_count = COUNT_LABEL.search(row.parameter) and _SCALAR.fullmatch(row.specification)
    if unit == "count" and not _SCALAR.fullmatch(row.specification):
        unit, unit_basis = None, None
    declared_quantity = row.quantity if row.quantity != "count" else None
    quantity = unit_kind(unit) or ("count" if is_count else declared_quantity) or next(
        (kind for kind, pattern in _QUANTITIES.items() if re.search(pattern, row.parameter)), None)
    if quantity == "count" and unit is None:
        unit, unit_basis = "count", origin
    elif quantity and unit is None:
        unit, unit_basis = scoped_value([
            value for name, item in declarations for value in _declared_units(name, item, quantity)
        ])

    def tolerances(basis):
        return [((float(match[1]), deviation_unit), basis) for match in _TOLERANCE.finditer(basis["quote"])
                if (deviation_unit := normalized_unit(match[2]) or unit) and
                not basis["quote"][:match.start()].rstrip().endswith(("=", "＝")) and
                (deviation_unit == unit or unit_kind(deviation_unit) == quantity and quantity is not None)]

    tolerance, tolerance_basis = None, None
    if inline_tolerance:
        tolerance, tolerance_basis = scoped_value(tolerances({**origin, "quote": row.specification}))
        tolerance_basis = origin if tolerance is not None else None
    elif (_SCALAR.fullmatch(row.specification)
          or _POINT_OR_BOUNDARY.fullmatch(boundary_specification(row.parameter, row.axis, row.specification))
          or re.fullmatch(rf"[XYZ]\s*[=＝]\s*[+-]?[\d.]+\s*(?:{_UNITS})?", row.specification, re.I)):
        explicit = evidence(row.tolerance_basis, sources)
        if _SCALAR.fullmatch(row.specification) or re.search(r"公差|偏差", origin["quote"]):
            tolerance, tolerance_basis = scoped_value(tolerances(origin))
        if tolerance is None and explicit:
            tolerance, tolerance_basis = scoped_value(tolerances(explicit))
        if tolerance is None and quantity in {"length", "angle"}:
            tolerance, tolerance_basis = scoped_value([
                value for name, item in declarations if _default_applies(name, item, quantity)
                for value in tolerances(item)
            ])
    result = {"unit": unit, "unitSource": unit_basis} if unit else {}
    if tolerance is not None:
        result.update(tolerance=tolerance[0], toleranceUnit=tolerance[1], toleranceSource=tolerance_basis)
    return result


def request_text(turn):
    return turn.partition(REFERENCE_MARKER)[0]


def file_references(turns):
    for turn in turns:
        references = turn.partition(REFERENCE_MARKER)[2]
        if references:
            try:
                entries = json.loads(references)
            except json.JSONDecodeError:
                continue
            if isinstance(entries, list):
                yield from (entry for entry in entries if isinstance(entry, dict))


def conversation_references(messages):
    for row in messages:
        if row.get("role") != "user":
            continue
        yield from row.get("references") or ()
        yield from file_references([row["content"]])


def count_supported(number, text):
    return any(count_number(token) == number for token in re.findall(
        r"(?<![\d.])(?:\d{1,6}|[单一二两三四五六七八九十])(?=[个处条件角孔齿片组]|\s*(?:\t|[|｜]|$))", text))


def supported_requirements(draft, sources):
    valid = []
    rejected = []
    rows = {}
    conditions, orders = [], []
    for order in draft.orders:
        basis = evidence(order, sources)
        if basis and order.axis in basis["quote"] and all(label and label in basis["quote"] for label in order.labels):
            orders.append({**basis, "part": order.part, "axis": order.axis, "labels": order.labels})
        else:
            rejected.append({"parameter": order.part, "sourceId": order.source_id, "reason": "实例方向缺少原文依据"})
    for row in [*draft.conditions, *draft.parameters]:
        criteria = is_condition(row.model_dump())
        if _FORMULA.search(row.specification) or (not criteria and excluded_requirement(row.parameter, row.specification)):
            continue
        origin = evidence(row, sources)
        if not origin:
            rejected.append({"parameter": row.parameter, "sourceId": row.source_id, "reason": "来源文字不匹配"})
            continue
        # A numeric substring inside a different value does not establish the parameter.
        before = r"(?<![0-9.+−-])" if row.specification[0].isdigit() else ""
        after = r"(?![0-9]|\.[0-9])" if row.specification[-1].isdigit() else ""
        if not re.search(before + re.escape(row.specification) + after, origin["quote"]):
            rejected.append({"parameter": row.parameter, "sourceId": row.source_id, "reason": "规格与引用不一致"})
            continue
        if COUNT_LABEL.search(row.parameter) and re.search(r"(?:^|[|｜])\s*[A-Z]+\d+\s*=", row.specification):
            rejected.append({"parameter": row.parameter, "sourceId": row.source_id, "reason": "请引用明确的数量值，不能使用表头或单元格地址。"})
            continue
        if criteria:
            condition = _condition({**row.model_dump(include={"parameter", "specification", "target", "kind", "quantity"},
                                                      exclude_none=True), **origin})
            if condition not in conditions:
                conditions.append(condition)
            continue
        valid.append((row, origin))
    for row, origin in valid:
        source = sources[row.source_id]
        declarations = [(c["parameter"], c) for c in conditions if c.get("kind") != "context"
                        and _applies_to(c["parameter"], c["quote"], c.get("target"), row.target)
                        and c["source"] == source["label"]]
        # Only remove an explicit measurement qualifier, never tolerances or arbitrary parentheses.
        expected = re.sub(r"\s*[（(]含(?:两个半圆端|圆端|两端圆弧)[）)]$", "", row.specification)
        if COUNT_LABEL.search(row.parameter) and (number := count_number(expected, row.parameter)) is not None:
            expected = str(number)
        comparable = row.model_copy(update={"specification": expected})
        comparison = comparison_data(comparable, origin, declarations, sources)
        if expected != row.specification:
            comparison["expected"] = expected
        scope = {}
        if row.group:
            scope["group"] = row.group
        if row.frame:
            scope["frame"] = row.frame
        if row.observation:
            scope["observation"] = row.observation.model_dump()
            if row.observation.kind == "motion":
                scope["frame"] = "motion"
            if row.observation.kind.startswith("component_"):
                scope["frame"] = "assembly"
                scope["orders"] = [order for order in orders if order["source"] == source["label"]
                                   and (row.observation.occurrence in order["labels"] or
                                        order["part"].casefold() == row.target.casefold())]
        if row.axis:
            scope["axis"] = row.axis
        if row.whole_model:
            scope["wholeModel"] = True
        if row.dimension_name and row.dimension_name in origin["quote"]:
            scope["dimension"] = row.dimension_name
        basis = evidence(row.count_basis, sources)
        if row.instances and basis and count_supported(row.instances, basis["quote"]):
            scope.update(instances=row.instances, countSource=basis)
        key = (row.target, row.parameter, row.specification, origin["source"], row.quote)
        rows[key] = {"target": row.target, "parameter": row.parameter, "specification": row.specification, **origin, **scope,
                     **({"spatialRelation": True} if row.spatial_relation else {}),
                     **({"comparison": comparison} if comparison else {})}
    return measurement_table({"parameters": list(rows.values()), "conditions": conditions, "rejected": rejected})


def reference_sources(references):
    return {f"ref{index}": {"label": label, "text": text}
            for index, (label, text) in enumerate(references, 1) if text.strip()}


def json_response(raw):
    raw = raw.strip()
    return raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip() if raw.startswith("```") else raw


async def resolve_modeling_scope(request, conversation, sources, previous_outputs):
    payload = {
        "request": request, "conversation": conversation, "sources": sources,
        "previous_outputs": previous_outputs, "schema": ModelingScope.model_json_schema(),
    }
    token = TEXT_STREAM.set(None)
    try:
        with activity("step", "确定本轮 SolidWorks 建模范围") as event:
            for attempt in range(2):
                raw = await run_react(json.dumps(payload, ensure_ascii=False), SCOPE_PROMPT, max_iterations=1)
                try:
                    scope = ModelingScope.model_validate_json(json_response(raw))
                except ValidationError as exc:
                    if attempt:
                        raise HTTPException(502, "未能确定分阶段建模范围，请重试。") from exc
                    payload["correction"] = "请只输出符合 schema 的完整范围 JSON。"
                    continue
                if not scope.stages:
                    raise HTTPException(422, scope.question or "请明确当前阶段要建模的零件或总装。")
                if all((names := [model_name(name) for name in [*stage.parts, *stage.assemblies]])
                       and all(names) and len(names) == len(set(names)) for stage in scope.stages):
                    current = scope.stages[0]
                    event["detail"] = current.title + " · " + "、".join([*current.parts, *current.assemblies])
                    return {"current": 1, "stages": [stage.model_dump() for stage in scope.stages]}
                payload["correction"] = "每阶段必须列出至少一个确定的模型代号，各代号在本阶段内必须唯一。"
            raise HTTPException(422, "当前建模对象缺失或重复，请明确本阶段模型清单。")
    finally:
        TEXT_STREAM.reset(token)


async def modeling_scope_for(request, conversation, references, previous_outputs):
    """Only explicit staging needs a scope decision. Never extract measurements here."""
    latest = next((request_text(m["content"]) for m in reversed(conversation) if m["role"] == "user"), request)
    if _STAGED_REQUEST.search(request) or _STAGED_REQUEST.search(latest) or _CONTINUE_STAGE.search(latest):
        return await resolve_modeling_scope(request, conversation, reference_sources(references), previous_outputs)
    return None
