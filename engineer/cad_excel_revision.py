"""Rebind an explicitly replaced CAD acceptance sheet, without model edits."""
from copy import deepcopy
import math
import re

from cad_array_spacing import apply_pitch, update_count_labels
from cad_request_audit import UnboundChange
from cad_parameter_guard import _index, check_parameter_revision, parameter_constraints
from cad_plan_revision import _recompile_revision
from cad_source_checks import SHEET_NAME, source_rules
from engineering_parameters import FACTORS, binding_paths, binding_target


POSITION_MODES = {"固定左列": "left", "固定右列": "right", "孔阵列居中": "center"}


def excel_revision_mode(text):
    """Only a standalone instruction may replace the approved source."""
    text = re.sub(r"\s+", "", text)
    source = r"(?:Excel|xlsx|验收表|参数表)(?:验收表|参数表|表格|表)?"
    action = r"(?:更新|同步|修订|修改|刷新)(?:一下)?(?:当前|这张|现有|原有|这份)?(?:的)?(?:CAD)?(?:图纸|图形|工程图|DWG)"
    if not (re.search(source, text, re.I) and re.search(action, text, re.I)):
        return None
    modes = {**POSITION_MODES, "固定两端": "both",
             "阵列居中": "center", "相对板宽居中": "center",
             "增加一列，保持左右孔心边距": "extend", "增加一列并保持左右边距不变": "extend"}
    text = text.rstrip("。！!").replace(",", "，")
    mode = None
    for suffix, value in modes.items():
        if text.endswith("，" + suffix):
            mode, text = value, text.removesuffix("，" + suffix)
            break
    if not re.fullmatch(rf"(?:请)?(?:帮我)?(?:按|按照|根据|使用|用)(?:附件中?的?)?(?:新版|最新的?|新)?{source}[，,]?{action}[。！!]?", text, re.I):
        raise ValueError("请将其他要求分开发送。表格联动请单独发送“按新版 Excel 更新当前图纸”。")
    return mode or "direct"


def excel_revision_requested(text):
    return excel_revision_mode(text) is not None


def _replacement(plan, attachments):
    if len(attachments) != 1:
        raise ValueError("请单独上传一份与原图绑定的同名新版 Excel 验收表。")
    path, files = next(iter(attachments.items()))
    if len(files) != 1 or not path.lower().endswith(".xlsx"):
        raise ValueError("请只保留一个版本的 XLSX 文件。")
    rules, errors = source_rules(attachments)
    if errors:
        raise ValueError("；".join(errors))
    new = {row["cell"]: row for row in rules}
    old = [row for row in plan["requirements"] if (row.get("id") or "").startswith("source_acceptance:")
           and row.get("source", "").startswith(path + " · ")]
    if not old or len(old) != len(new) or {row["cell"] for row in old} != new.keys():
        raise ValueError("请核对原文件名和 CAD 验收工作表。不能新增、删除或移动验收行。")
    previous = old[0].get("source_sha256")
    current = rules[0]["source_sha256"]
    changed = {}
    for row in old:
        cell = row["cell"]
        other = new[cell]
        before, after = row.get("source_expected", {}), other["expected"]
        if (not previous or not current or row.get("source_sha256") != previous
                or any(row[k] != other[k] for k in ("kind", "view", "target", "label"))
                or {**before, "value": None} != {**after, "value": None}):
            raise ValueError(f"{cell} 的来源版本、对象、单位或验收定义不一致，请核对原表。")
        if before != after:
            changed[cell] = (before["value"], after["value"], after["unit"])
            for key in ("confirmed_clauses", "matched_clauses"):
                row.pop(key, None)
        row.update(other, source_expected=after)
    if not changed or previous == current:
        raise ValueError("CAD 验收表没有可更新的参数变化。")
    return path, previous, current, changed, new


def _resize(index, keys, path, value):
    section, _, field = binding_target(path)
    for key in keys:
        item = index[section][key]
        if section != "features":
            raise ValueError(f"{path} 不能直接驱动几何，请明确对应的特征尺寸。")
        geo = item["geometry"]
        if field in ("geometry.diameter", "geometry.radius") and "radius" in geo and not geo.get("radius_from"):
            geo["radius"] = value / 2 if field == "geometry.diameter" else value
            if "diameter" in geo:
                geo["diameter"] = geo["radius"] * 2
        elif field in ("geometry.width", "geometry.height") and geo.get("closed") and "origin" in geo:
            x, y = geo["origin"]
            w, h = geo.get("width"), geo.get("height")
            if not w or not h or geo.get("bulges") or geo.get("points") != [
                    [x, y], [x + w, y], [x + w, y + h], [x, y + h]]:
                raise ValueError(f"{path} 不是标准矩形，不能自动调整轮廓。")
            axis = int(field == "geometry.height")
            geo[field.split(".")[-1]] = value
            for i in ((2, 3) if axis else (1, 2)):
                geo["points"][i][axis] = geo["origin"][axis] + value
        else:
            raise ValueError(f"{path} 暂不支持表格直接修改，请核对几何定义。")


def plan_excel_revision(base_task, base, attachments, mode="direct"):
    try:
        return _plan_excel_revision(base_task, base, attachments, mode)
    except UnboundChange as exc:
        if mode != "direct" or len(exc.cells) != 1:
            raise
        # Run the same pure planner, including shared parameter guards and compilation.
        # Each candidate starts from the untouched source and never creates a task.
        choices = []
        for command, datum in POSITION_MODES.items():
            try:
                candidate = _plan_excel_revision(base_task, base, attachments, datum)
            except ValueError:
                continue
            movement = candidate["excelRevision"]["changes"][-1]
            if movement["cell"] != exc.cells[0]:
                continue
            left, right = movement["marginsAfter"]
            choices.append(f"“{command}”（{left:.8g} / {right:.8g} {movement['unit']}）")
        if not choices:
            raise
        hint = "。请选择定位基准，括号内为试算的左 / 右孔心边距。请附同一新版表格，在“按新版 Excel 更新当前图纸，”后加"
        raise UnboundChange(exc.cells, str(exc) + hint + "或".join(choices) + "。") from exc


def _plan_excel_revision(base_task, base, attachments, mode):
    original = base_task["plan"]
    targets = check_parameter_revision(original, original["planV2"])
    plan = deepcopy(original)
    path, previous, current, changed, rows = _replacement(plan, attachments)
    pitch_cell = None
    pitch_checks = []
    if mode != "direct":
        candidates = [cell for cell in (rows if mode == "extend" else changed) if rows[cell]["kind"] == "linear_dimension_relation"
                      and rows[cell]["expected"].get("axis") == "x"]
        if len(candidates) != 1:
            raise ValueError("指定阵列定位时，验收表须恰有一项横向孔距变化。")
        pitch_cell = candidates[0]
    plan["parameterTargets"] = targets
    index = _index(plan["planV2"])
    geometry = plan["geometry"]
    bindings = binding_paths(geometry.get("parameter_bindings") or {})
    inputs = {p["id"]: p for p in geometry.get("source_parameters") or []}
    changes = []
    for fact in plan.get("drawingParameters", []):
        evidence = fact["evidence"]
        for source in evidence:
            if source["path"] != path:
                continue
            cell = f"{source['location']}!{source['cell']}"
            if (source.get("sha256") != previous or source.get("method") != "excel_cell"
                    or source.get("qualifier") != "exact" or len(evidence) != 1
                    or fact.get("status") != "resolved" or source["location"] != SHEET_NAME):
                raise ValueError(f"{cell} 需要原版本 CAD 验收表的单一确定来源。")
            expected = rows.get(cell, {}).get("expected", {})
            if cell not in changed and (source.get("value") != expected.get("value")
                                        or source.get("unit") != expected.get("unit")):
                raise ValueError(f"{cell} 与原始参数不一致。")
            source["sha256"] = current
            if cell not in changed:
                continue
            if fact.get("relations"):
                raise ValueError(f"{cell} 涉及联立参数关系，请用新版资料重新规划并核对关联尺寸。")
            before, after, unit = changed[cell]
            if not fact["bindings"] and cell != pitch_cell:
                continue  # Report all unresolved cells together before recompilation.
            if source["value"] != before or source["unit"] != unit or fact["unit"] not in FACTORS:
                raise ValueError(f"{cell} 与原始参数不一致。")
            source["value"] = after
            fact["value"] = after * FACTORS[unit] / FACTORS[fact["unit"]]
            if raw := inputs.get(fact["id"]):
                raw["evidence"][0].update(value=after, unit=unit)
            for binding in fact["bindings"]:
                target = binding["path"]
                dest = binding["unit"]
                if (bindings.get(target) != fact["id"] or dest != plan["planV2"]["unit"]
                        or not math.isclose(binding["value"], before * FACTORS[unit] / FACTORS[dest])):
                    raise ValueError(f"{cell} 与原绑定 {target} 不一致。")
                value = after * FACTORS[unit] / FACTORS[dest]
                section, key, field = binding_target(target)
                if cell == pitch_cell and section == "requirements" and field == "expected.value":
                    # An acceptance value follows the pitch. Only apply_pitch may move holes.
                    check = index[section][key]
                    expected = check["expected"]
                    if (check["kind"] != "linear_dimension_relation" or expected.get("axis") != "x"
                            or check.get("view") != rows[cell]["view"] or expected.get("unit", dest) != dest):
                        raise ValueError(f"{target} 与孔距方向、视图或单位不一致。")
                    pitch_checks.append((target, expected, value))
                    binding["value"] = value
                    continue
                _resize(index, targets[target], target, value)
                changes.append(dict(cell=cell, label=fact["label"], path=target, members=targets[target],
                                    before=binding["value"], after=value, unit=dest))
                binding["value"] = value
    if pitch_cell:
        if any(row["cell"] == pitch_cell for row in changes):
            raise ValueError("该孔距已有直接绑定，请核对原参数驱动方式。")
        rule = rows[pitch_cell]
        expected = rule["expected"]
        delta = changed.get(pitch_cell, (expected["value"], expected["value"], expected["unit"]))
        movement = apply_pitch(plan["planV2"], rule, delta, mode, original["planV2"])
        centers = {key + ":center": index["features"][key]["geometry"]["center"]
                   for key in movement["members"] if key in index["features"]}
        for target, check, value in pitch_checks:
            refs = check.get("anchors", [])
            if len(refs) != 2 or not all(ref in centers for ref in refs):
                raise ValueError(f"{target} 必须引用被修改阵列的相邻孔心。")
            first, second = (centers[ref] for ref in refs)
            if first[1] != second[1] or not math.isclose(abs(first[0] - second[0]), value):
                raise ValueError(f"{target} 与修订后的实际孔距不一致。")
            check["value"] = value
        if movement["added"]:
            update_count_labels(plan, movement)
            for target, pinned in targets.items():
                section, key, field = binding_target(target)
                if section == "features" and key == movement["group"] and field in ("geometry.diameter", "geometry.radius"):
                    targets[target] = pinned + movement["added"]
                    for row in changes:
                        if row["path"] == target:
                            row["members"] = targets[target]
        changes.append(movement)
    missing = changed.keys() - {row["cell"] for row in changes}
    if missing:
        raise UnboundChange(missing, "以下变更缺少几何绑定，未更新图纸：" + "、".join(sorted(missing)))
    # Shared parameters have no recorded value. Compare against the untouched base.
    shared = {c["path"]: c["label"] for c in parameter_constraints(original) if c["origin"] == "shared"}
    if shared:
        check_parameter_revision({**original, "drawingParameters": [], "geometry": {"parameter_bindings": shared}},
                                 plan["planV2"])
    revision = dict(path=path, previousSha256=previous, sha256=current, changes=changes)
    return _recompile_revision(plan, base, deepcopy(plan["planV2"]), plan["outputTitle"].removesuffix(" 表格修订") + " 表格修订",
                               previous=original, excelRevision=revision)
