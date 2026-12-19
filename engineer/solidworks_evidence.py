"""Expected values from the task and measurements from a saved SolidWorks copy."""

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from engineering_parameters import FACTORS, source_unit


class SolidWorksAcceptanceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule: str = Field(min_length=1, max_length=180, description="验收依据 ID，例如 parameter:板厚 或 cad:overall_width。")
    output: str | None = Field(default=None, max_length=150, description="目标原生文件名。多件任务须指定。")
    measure: Literal["bbox_x", "bbox_y", "bbox_z", "dimension", "solid_body_count", "component_count"]
    dimension: str | None = Field(default=None, min_length=3, max_length=250, description="测量方式为 dimension 时填写尺寸全名，例如 D1@Sketch1。")

    @model_validator(mode="after")
    def require_dimension_name(self):
        if (self.measure == "dimension") != bool(self.dimension):
            raise ValueError("dimension 测量必须指定尺寸全名，其他测量方式无需填写 dimension。")
        return self


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def acceptance_sources(parameters, workbook, cad_plan):
    """Expose scalar physical expectations, with their original unit and provenance."""
    rules = {}
    for row in parameters.get("rows", []):
        try:
            value = float(row["value"])
        except (TypeError, ValueError, OverflowError):
            continue
        unit = source_unit(row["unit"])
        if not unit or not math.isfinite(value):
            continue
        key = f"parameter:{row['name']}"
        rules[key] = {"id": key, "label": row["name"], "expected": value, "unit": unit,
                      "source": row.get("source") or "已确认工程参数", "parameterVersion": parameters["version"]}
    candidates = [(f"excel:{index}", row) for index, row in enumerate(workbook, 1)]
    candidates.extend((f"cad:{row['id']}", row) for row in (cad_plan or {}).get("requirements", []) if row.get("id"))
    for key, row in candidates:
        if row.get("severity") in {"warning", "warn"}:
            continue
        expected = row.get("source_expected") or row.get("expected") or {}
        kind = row.get("kind")
        if kind in {"feature_dimension", "feature_diameter", "linear_dimension_relation"}:
            value, unit = expected.get("value"), source_unit(expected.get("unit"))
            if unit not in FACTORS:
                continue
        elif kind == "feature_count":
            value, unit = expected.get("count"), "count"
        else:
            continue
        if finite_number(value):
            rules[key] = {"id": key, "label": row.get("label") or row.get("target") or key,
                          "kind": kind, "expected": value, "unit": unit,
                          "tolerance": expected.get("tolerance"),
                          "source": row.get("source") or f"二维任务单 · {row.get('view') or '全图'} · {key}",
                          **({"sourceDigest": row["source_sha256"]} if row.get("source_sha256") else {})}
    return rules


def pin_acceptance(bindings, rules):
    """Attach numeric expectations without checking plan geometry or coverage."""
    pinned = []
    for binding in bindings:
        rule = rules.get(binding["rule"])
        if rule is None:
            pinned.append({**binding, "unresolved": "未找到可用的规格规则。"})
            continue
        unit = rule["unit"]
        supported_units = {"count"} if binding["measure"].endswith("_count") else (
            {*FACTORS, "deg"} if binding["measure"] == "dimension" else set(FACTORS))
        if unit not in supported_units:
            pinned.append({**binding, "basis": rule, "unresolved": "测量方式与规格单位不一致。"})
            continue
        factor = FACTORS.get(unit, 1)
        tolerance = rule.get("tolerance")
        pinned.append({**binding, "basis": rule, "expected": rule["expected"] * factor,
                       "unit": "mm" if unit in FACTORS else unit,
                       "tolerance": tolerance * factor if finite_number(tolerance) and tolerance >= 0
                       else (0 if unit == "count" else 0.1)})
    return pinned


def expectation_result(rule, actual=None, detail=None):
    expected, tolerance = rule.get("expected"), rule.get("tolerance")
    return {"name": rule["rule"], "expected": expected, "tolerance": tolerance,
            "unit": rule.get("unit"), "actual": actual, "basis": rule.get("basis"),
            "measure": rule["measure"], "dimension": rule.get("dimension"),
            "passed": abs(actual - expected) <= tolerance if finite_number(actual) and finite_number(expected) else None,
            **({"detail": detail} if detail else {})}


async def read_bound_expectations(rules, call, measured):
    dimensions = []
    if any(rule["measure"] == "dimension" and not rule.get("unresolved") for rule in rules):
        dimensions = (await call("list_model_dimensions", {})).get("data") or []
    box = (measured.get("bounding_box_mm") or {}).get("size") or []
    rows = []
    for rule in rules:
        if detail := rule.get("unresolved"):
            rows.append(expectation_result(rule, detail=detail))
            continue
        measure = rule["measure"]
        if measure.startswith("bbox_"):
            axis = "xyz".index(measure[-1])
            actual = box[axis] if len(box) == 3 else None
        elif measure == "dimension":
            name = rule["dimension"].casefold()
            matches = [row for row in dimensions if str(row.get("full_name", "")).casefold() == name]
            field = "value_deg" if rule["unit"] == "deg" else "value_mm"
            actual = matches[0].get(field) if len(matches) == 1 else None
        else:
            actual = measured.get(measure)
        rows.append(expectation_result(rule, actual if finite_number(actual) else None,
                                       detail=None if finite_number(actual) else "副本中未取得唯一实测值。"))
    return rows


def acceptance_verdict(checks, default="report_only"):
    if any(row.get("passed") is False for row in checks):
        return "fail"
    if any(row.get("passed") is not True for row in checks):
        return "inconclusive"
    return "pass" if checks else default
