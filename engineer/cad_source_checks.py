"""Compile acceptance rules supplied by a drawing source, independently of the draft."""

import math

from cad_geometry_checks import DRAWING_ID, LINEAR_AXES, compiled_geometry, parse_anchor
from cad_relations import bind_reference_rule, evaluate_relation, relation_outputs
from engineering_parameters import FACTORS, source_unit


SHEET_NAME = "CAD 验收"
REQUIRED_HEADERS = ("要求类型", "视图 ID", "对象 ID")
DIMENSION_HEADERS = ("起点", "终点", "方向", "数值", "单位")


def read_sheet_rules(sheet):
    rows = enumerate(sheet.iter_rows(), 1)
    _, header = next(rows, (1, []))
    names = [cell.value.strip() if isinstance(cell.value, str) else None for cell in header]
    present = [name for name in names if name]
    if not set(REQUIRED_HEADERS) <= set(present) or len(set(present)) != len(present):
        raise ValueError(f"首行必须包含互不重复的列名 {'、'.join(REQUIRED_HEADERS)}。")
    columns = {name: index for index, name in enumerate(names) if name}
    rules = []
    for row_number, row in rows:
        if all(cell.value is None for cell in row):
            continue
        values = {name: row[index].value for name, index in columns.items()}
        fields = {name: value.strip() if isinstance(value, str) else value for name, value in values.items()}
        kind, view, target = (fields[name] for name in REQUIRED_HEADERS)
        origin = f"{SHEET_NAME}!{row[columns['要求类型']].coordinate}" if kind else f"{SHEET_NAME}!第 {row_number} 行"
        try:
            if any(not isinstance(value, str) or not DRAWING_ID.fullmatch(value) for value in (view, target)):
                raise ValueError("视图 ID 和对象 ID 必须是有效的图纸标识。")
            if kind == "必画图元":
                entity_type = fields.get("图元类型")
                if entity_type not in ("line", "polyline", "circle"):
                    raise ValueError("图元类型必须填写 line、polyline 或 circle。")
                rule_kind = "feature_presence_relation"
                expected = {"entity_type": entity_type}
            elif kind == "线性尺寸":
                start, end, axis, value, unit_text = (fields.get(name) for name in DIMENSION_HEADERS)
                for ref in (start, end):
                    parse_anchor(ref)
                unit = source_unit(unit_text)
                if axis not in LINEAR_AXES:
                    raise ValueError("方向必须填写 x、y 或 aligned。")
                if type(value) not in (float, int) or not math.isfinite(value) or value <= 0 or unit not in FACTORS:
                    raise ValueError("数值须为正数且填写长度单位。公式单元格需要已保存的计算结果。")
                rule_kind = "linear_dimension_relation"
                origin = f"{SHEET_NAME}!{row[columns['数值']].coordinate}"
                expected = {"anchors": [start, end], "axis": axis, "value": value, "unit": unit}
            else:
                raise ValueError("要求类型必须填写必画图元或线性尺寸。")
            if len(rules) >= 300:
                raise ValueError("单个验收表最多包含 300 项要求。")
        except ValueError as exc:
            raise ValueError(f"{origin} {exc}") from exc
        rules.append({"kind": rule_kind, "view": view, "target": target, "expected": expected,
                      "cell": origin, "label": str(fields.get("名称") or target)[:120]})
    return rules


def source_rules(attachments):
    rules, errors = [], []
    for path, candidates in attachments.items():
        supplied = [item for item in candidates.values() if item.get("drawing_acceptance") or item.get("acceptance_error")]
        if len(candidates) > 1 and supplied:
            errors.append(f"{path} 有多个不同内容的同名附件，请改名后再提交。")
            continue
        for item in supplied:
            if error := item.get("acceptance_error"):
                errors.append(f"{path} {error}")
            for row in item.get("drawing_acceptance") or []:
                rules.append({**row, "source": f"{path} · {row['cell']} · {row['label']}",
                              "source_sha256": item["sha256"]})
    return rules, errors


def compile_source_rules(rules, plan, compiled):
    if not rules:
        return []
    views = {view.id: view for view in plan.views}
    owners = dict(zip(compiled["call_outputs"], compiled["call_views"]))
    facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
    result, errors = [], []
    for index, row in enumerate(rules, 1):
        expected = row["expected"]
        rule = {**row, "id": f"source_acceptance:{index}", "severity": "error"}
        view_id = rule["view"]
        if view_id not in views:
            errors.append(f"{row['source']} 缺少视图 {view_id}")
            continue
        missing = [output for output in relation_outputs(rule) if owners.get(output) != view_id]
        if missing:
            errors.append(f"{row['source']} 视图 {view_id} 缺少对象 {'、'.join(dict.fromkeys(missing))}")
            continue
        try:
            rule = bind_reference_rule(rule, owners, views, plan.unit)
        except ValueError as exc:
            errors.append(f"{row['source']} {exc}")
            continue
        rule["source_expected"] = expected
        passed, actual = evaluate_relation(rule, facts)
        if not passed:
            errors.append(f"{row['source']} {actual}")
        result.append(rule)
    if errors:
        raise ValueError("来源验收未通过：\n" + "\n".join(errors))
    return result
