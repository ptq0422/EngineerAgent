"""Resolve explicit parameter references before a plan is confirmed."""
import copy
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from starlette.exceptions import HTTPException

FACTORS = {'mm': 1, '毫米': 1, 'cm': 10, '厘米': 10, 'm': 1000, '米': 1000,
           'in': 25.4, '英寸': 25.4, 'ft': 304.8, '英尺': 304.8}
ParameterUnit = Literal["mm", "cm", "m", "in", "ft", "count", "deg"]
_SOURCE_UNITS = {"毫米": "mm", "厘米": "cm", "米": "m", "英寸": "in", "英尺": "ft",
                 "个": "count", "件": "count", "pcs": "count", "count": "count",
                 "°": "deg", "度": "deg", "deg": "deg",
                 **{unit: unit for unit in ("mm", "cm", "m", "in", "ft")}}


def source_unit(value):
    return _SOURCE_UNITS.get(str(value).strip().casefold())


class ParameterEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: int = Field(ge=1)
    cell: str | None = Field(default=None, pattern=r"^[A-Z]{1,3}[1-9]\d{0,6}$")
    locator: str | None = Field(default=None, max_length=240)
    value: FiniteFloat | None = None
    unit: ParameterUnit | None = None
    qualifier: Literal["exact", "maximum", "minimum", "unread"] = "exact"


class ParameterChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: FiniteFloat = Field(description="采用参数本身的单位，仅限用户授权的范围内设计值")
    reason: str = Field(min_length=1, max_length=240, pattern=r"\S")


class DrawingParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=120)
    unit: ParameterUnit
    evidence: list[ParameterEvidence] = Field(min_length=1, max_length=8)
    design_choice: ParameterChoice | None = None


def resolve_source_parameters(parameters, sources, attachments):
    resolved = {}
    source_by_id = {source["id"]: source for source in sources}
    for parameter in parameters:
        if parameter.id in resolved:
            raise ValueError(f"资料参数 ID 重复：{parameter.id}。")
        facts = []
        for entry in parameter.evidence:
            source = source_by_id.get(entry.source_id)
            if source is None:
                raise ValueError(f"参数 {parameter.id} 引用了不存在的来源编号 {entry.source_id}。")
            candidates = attachments.get(source["path"], {})
            if len(candidates) > 1:
                raise ValueError(f"存在多个同名附件 {source['path']}，请改名后重新添加以区分来源。")
            attachment = next(iter(candidates.values()), {})
            value = entry.value
            unit = entry.unit or parameter.unit
            if source["path"].casefold().endswith(".xlsx"):
                cells = attachment.get("numeric_cells") or {}
                if not entry.cell:
                    raise ValueError(f"参数 {parameter.id} 的 Excel 来源需要具体单元格。")
                value = cells.get(source["location"], {}).get(entry.cell)
                if entry.qualifier != "unread" and value is None:
                    raise ValueError(f"参数 {parameter.id} 的 {source['location']}!{entry.cell} 无可核对的数值。"
                                     "请选择数值单元格。若该值只在文字说明中给出，请在假设中注明来源。")
                if value is not None and entry.value is not None and not math.isclose(value, entry.value, rel_tol=0, abs_tol=1e-7):
                    raise ValueError(f"参数 {parameter.id} 的 {source['location']}!{entry.cell} 实际值为 {value:g}，与提交值 {entry.value:g} 不一致。")
                recorded_unit = (attachment.get("cell_units") or {}).get(source["location"], {}).get(entry.cell)
                if recorded_unit:
                    if entry.unit and entry.unit != recorded_unit:
                        raise ValueError(f"参数 {parameter.id} 的 {source['location']}!{entry.cell} 原单位为 {recorded_unit}。")
                    unit = recorded_unit
                method = "excel_cell"
            else:
                if entry.cell or not entry.locator or not re.fullmatch(r"(?:第 \d+ 页|图片)", source["location"]):
                    raise ValueError(f"参数 {parameter.id} 的图示来源需要可用的页码及视图或引线位置。"
                                     "已选图块的目录规格可直接在 assumptions 注明，无需建立图示来源。")
                if value is None and entry.qualifier != "unread":
                    raise ValueError(f"参数 {parameter.id} 必须提供图示读数，或标为 unread。")
                method = "drawing_reading"
            if unit != parameter.unit and (unit not in FACTORS or parameter.unit not in FACTORS):
                raise ValueError(f"参数 {parameter.id} 的来源单位为 {unit}，请使用同类单位。计数使用 count，角度使用 deg。")
            if unit == "count" and value is not None and (value < 0 or not float(value).is_integer()):
                raise ValueError(f"计数参数 {parameter.id} 必须为非负整数。")
            facts.append({**source, "cell": entry.cell, "locator": entry.locator, "method": method,
                          "qualifier": entry.qualifier, "value": None if entry.qualifier == "unread" else value,
                          "unit": unit,
                          "sha256": attachment.get("sha256")})
        values = [(fact["qualifier"], fact["value"] if parameter.unit in {"count", "deg"}
                   else fact["value"] * FACTORS[fact["unit"]] / FACTORS[parameter.unit])
                  for fact in facts if fact["value"] is not None]
        if any(not math.isfinite(number) for _, number in values):
            raise ValueError(f"参数 {parameter.id} 换算后的数值超出表示范围。")
        exact = [number for qualifier, number in values if qualifier == "exact"]
        lower = max((number for qualifier, number in values if qualifier == "minimum"), default=-math.inf)
        upper = min((number for qualifier, number in values if qualifier == "maximum"), default=math.inf)
        value = exact[0] if exact else None
        # Only numerical round-off, not the drawing tolerance, can collapse a range.
        unique = math.isfinite(lower) and math.isfinite(upper) and math.isclose(
            lower, upper, rel_tol=0, abs_tol=max(math.ulp(lower), math.ulp(upper)))
        conflict = (lower > upper and not unique) or (value is not None and (
            any(not math.isclose(other, value, rel_tol=0, abs_tol=1e-7) for other in exact[1:])
            or value > upper + 1e-7 or value < lower - 1e-7))
        if value is None and unique and not conflict:
            value = lower
        status = "conflict" if conflict else "pending" if value is None else "resolved"
        origin = "exact" if exact else "derived" if unique else "pending"
        bounds = {name: n for name, n in (("minimum", lower), ("maximum", upper)) if math.isfinite(n)}
        resolved[parameter.id] = {"id": parameter.id, "label": parameter.label, "unit": parameter.unit,
                                  "value": value if status == "resolved" else None, "status": status,
                                  "evidence": facts, "bindings": [], "bounds": bounds,
                                  "origin": "conflict" if conflict else origin}
    return resolved


_PLAN_BINDINGS = {
    "features": r"geometry\.(?:radius|diameter|width|height|length|thickness|(?:center|origin)\.[01]|(?:points|centers)\.\d+\.[01]|grid\.[xy]\.\d+)",
    "operations": r"parameters\.(?:thickness|points\.\d+\.[01]|datum\.[01])",
    "annotations": r"parameters\.(?:points\.\d+\.[01]|datum\.[01])",
    "requirements": r"expected\.(?:value|diameter|degrees|count)",
    "hole_patterns": r"(?:pitch_[xy]|count)",
}


def binding_paths(bindings):
    resolved_bindings = {}
    for path, value in bindings.items():
        point_path = re.fullmatch(r"features\..+\.geometry\.(?:(?:center|origin)|(?:points|centers)\.\d+)", path)
        if point_path and isinstance(value, (tuple, list)) and len(value) == 2 and all(isinstance(item, str) for item in value):
            entries = {f"{path}.{axis}": key for axis, key in enumerate(value)}
        elif point_path:
            raise ValueError(f"{path} 是二维点，须提供两个坐标参数 [X 参数 ID, Y 参数 ID]，或绑定单个分量 .0/.1。"
                             "孔距、轴距等长度应绑定验收值，由实际测量点计算。")
        else:
            entries = {path: value}
        for target, key in entries.items():
            if not isinstance(key, str):
                raise ValueError(f"参数绑定 {target} 须给出单个参数 ID。已知的常数可直接填写在几何中。")
            if target in resolved_bindings and resolved_bindings[target] != key:
                raise ValueError(f"参数绑定 {target} 存在两个不同的来源。")
            resolved_bindings[target] = key
    return resolved_bindings


def binding_target(path):
    section, _, full_target = path.partition(".")
    allowed = _PLAN_BINDINGS.get(section)
    match = re.fullmatch(r"(.+)\.(" + allowed + ")", full_target) if allowed else None
    if match is None:
        raise ValueError(f"不支持的二维计划参数绑定位置：{path}。")
    return section, *match.groups()


def bind_plan_parameters(plan, bindings, resolved, shared):
    result = copy.deepcopy(plan)
    if not bindings:
        return result
    approved = {row["name"]: row for row in shared["rows"]}
    for path, key in binding_paths(bindings).items():
        section, identifier, attribute = binding_target(path)
        if key in resolved and key in approved:
            raise ValueError(f"资料参数与已确认共享参数同名：{key}。请给资料参数使用不同 ID。")
        fact = resolved.get(key) or approved.get(key)
        if not fact or fact.get("status", "resolved") != "resolved":
            raise ValueError(f"参数 {key} 缺少明确值或存在来源冲突，无法绑定到 {path}。")
        try:
            matches = [item for item in result[section] if item["id"] == identifier]
            target, = matches
            target_kind = target.get("kind")
            parts = attribute.split(".")
            for part in parts[:-1]:
                target = target[int(part)] if isinstance(target, list) else target[part]
            leaf = int(parts[-1]) if isinstance(target, list) else parts[-1]
            source_unit = fact["unit"].strip() or result["unit"]
            if section == "requirements" and leaf == "count" and target_kind != "feature_count":
                raise ValueError("count")
            target_unit = "count" if section in {"requirements", "hole_patterns"} and leaf == "count" else result["unit"]
            if section == "requirements" and leaf == "degrees" and target_kind == "segment_angle_relation":
                if source_unit != "deg":
                    raise ValueError("angle")
                target_unit = "deg"
                number = float(fact["value"])
            elif target_unit == "count":
                number = float(fact["value"])
                if isinstance(fact["value"], bool) or source_unit != "count" or not number.is_integer() or number < 1:
                    raise ValueError("count")
                number = int(number)
            else:
                number = float(fact["value"]) * FACTORS[source_unit] / FACTORS[target_unit]
            if not math.isfinite(number):
                raise ValueError("number")
            target[leaf] = number
        except (KeyError, IndexError, TypeError, ValueError):
            raise ValueError(f"参数 {key} 无法写入 {path}，请检查特征 ID、单位及坐标位置。") from None
        if key in resolved:
            fact["bindings"].append({"path": path, "value": number, "unit": target_unit})
    return result


def bind_geometry(payload, bindings, snapshot, unit):
    result = copy.deepcopy(payload)
    parameters = {row['name']: row for row in snapshot['rows']}
    for path, name in (bindings or {}).items():
        if not re.fullmatch(r'(?:entities|edits|additions)\.\d+\.(?:radius|points\.\d+\.[01]|delta\.[012])', path):
            raise HTTPException(422, f'不支持的参数绑定位置：{path}')
        if not isinstance(name, str):
            raise HTTPException(422, f"旧版几何入口只支持单一参数名称：{path}")
        row = parameters.get(name)
        if row is None:
            raise HTTPException(422, f'共享参数不存在：{name}')
        try:
            value = float(row['value'])
            source_unit = row['unit'].strip()
            if source_unit:
                if source_unit not in FACTORS or unit not in FACTORS:
                    raise ValueError('unit')
                value *= FACTORS[source_unit] / FACTORS[unit]
            if not math.isfinite(value):
                raise ValueError('number')
            target = result
            parts = path.split('.')
            for part in parts[:-1]:
                target = target[int(part)] if isinstance(target, list) else target[part]
            key = int(parts[-1]) if isinstance(target, list) else parts[-1]
            target[key] = value
        except (ValueError, KeyError, IndexError, TypeError):
            raise HTTPException(422, f'共享参数 {name} 无法用于该尺寸，请检查数值、单位和绑定位置。') from None
    return result


def bind_text(value, snapshot):
    parameters = {row['name']: row for row in snapshot['rows']}
    def replace(match):
        name = match.group(2)
        row = parameters.get(name)
        if row is None:
            if match.group(1):
                raise HTTPException(422, f'共享参数不存在：{name}')
            return match.group(0)
        suffix = value[match.end():].lstrip()
        # A model may already include the confirmed unit immediately after a token.
        explicit_unit = bool(row['unit']) and re.match(re.escape(row['unit']) + r'(?![A-Za-z])', suffix)
        return row['value'] + ((' ' + row['unit']) if row['unit'] and not explicit_unit else '')
    return re.sub(r'\{\{(参数:)?([^{}]+)\}\}', replace, value)
