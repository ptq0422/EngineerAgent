"""Explain inputs to an axis calculation separately from the measured result."""
import math
import re

from cad_axis_layout import _layouts
from cad_parameter_decisions import _quantity
from cad_request_contract import design_grant
from engineering_parameters import binding_paths


def _direct(rows, label, value, unit):
    """Use complete, unambiguous clauses only. Unmatched prose is not proof."""
    matched = []
    for row in rows:
        text = re.sub(r"\s+", "", row["text"])
        if unit == "列":
            match = re.fullmatch(r"(?:孔阵列)?(\d+)列", text)
            actual = int(match[1]) if match else None
        elif unit == "居中":
            if re.fullmatch(r"(?:孔阵列|窗洞|门洞)?(?:沿墙|横向)?居中", text):
                actual = True
            elif re.fullmatch(r"(?:孔阵列|窗洞|门洞)?(?:禁止|不要|不得|不)(?:沿墙|横向)?居中", text):
                actual = False
            else:
                continue
        else:
            names = [label]
            if label in ("左孔心边距", "右孔心边距"):
                names.append("左右孔心边距各")
            if label == "洞宽":
                names.extend(["窗宽", "门宽"])
            match = re.fullmatch("(?:"+"|".join(names)+r")(?:为|取|=|采用)?(.+)", text)
            actual = _quantity(match[1], unit) if match else None
        if actual is None:
            continue
        if not math.isclose(actual, value, abs_tol=1e-8, rel_tol=0):
            raise ValueError(f"{label}与用户原文「{row['text']}」冲突，请调整方案。")
        matched.append(row["id"])
    return matched


def design_basis(plan, bindings, facts, contract, checks, assumptions):
    grant = design_grant(contract)
    basis = dict(grant=grant, inputs=[], assumptions=list(assumptions))
    if not isinstance(plan, dict):
        return basis
    layouts = list(_layouts(plan))
    paths = binding_paths(bindings)
    rules = {r["target"]: r["expected"] for r in checks if r["kind"] == "axis_layout_relation"}
    unit = plan.get("unit", "mm")
    rows = [r for r in contract["clauses"] if not r.get("withdrawnBy") and not r.get("withdraws")
            and not contract["turns"][r["turn"]-1].startswith("工程确认单答复")]
    for key, g, host, layout, pattern in layouts:
        expected = rules[key]
        plate = pattern is not None
        inputs = []
        def record(label, value, path=None, derived=False, suffix=unit):
            refs = _direct(rows, label, value, suffix) if len(layouts) == 1 else []
            param = paths.get(path)
            if param in facts:
                origin = facts[param]["originLabel"]
            elif param:
                origin = "共享参数"
            elif refs:
                origin = "用户指定"
            elif derived:
                origin = "按本方案推导"
            elif grant:
                origin, refs = "授权设计", [grant]
            else:
                origin = "方案条件，未独立核实"
            display = ("居中" if value else "不居中") if suffix == "居中" else f"{value:.12g} {suffix}"
            inputs.append(dict(object=key, label=label, value=display, origin=origin,
                               clauses=refs, parameter=param))

        record("板宽" if plate else "墙长", expected["total"], f"features.{host['id']}.geometry.width" if plate else None)
        if plate:
            record("孔列数", layout.columns, suffix="列")
            record("孔径", g["diameter"], f"features.{key}.geometry.diameter")
        path = f"hole_patterns.{pattern['id']}.pitch_x" if plate else f"features.{key}.geometry.width"
        record("孔距" if plate else "洞宽", expected["step"], path,
               (pattern.get("pitch_x") if plate else g.get("width")) is None)
        record("左孔心边距" if plate else "距墙起点", expected["first"], derived=layout.start_margin is None)
        record("右孔心边距" if plate else "距墙终点", expected["last"], derived=layout.end_margin is None)
        centered = math.isclose(expected["first"], expected["last"], rel_tol=0, abs_tol=1e-8)
        record("定位", centered, derived=not layout.centered, suffix="居中")
        basis["inputs"].extend(inputs)
    return basis
