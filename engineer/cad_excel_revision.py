"""Rebind a verified replacement workbook without model edits."""
from copy import deepcopy
import math
import re

from cad_array_spacing import apply_pitch, update_count_labels
from cad_request_audit import UnboundChange
from cad_parameter_guard import _index, check_parameter_revision, parameter_constraints
from cad_plan_revision import _recompile_revision, _revise_member_sizes
from cad_source_checks import SHEET_NAME, source_rules
from engineering_parameters import FACTORS, binding_paths, binding_target


POSITION_MODES = {"固定左列": "left", "固定右列": "right", "孔阵列居中": "center"}


def capture_parameter_tables(plan, attachments):
    """Pin literal workbook structure and numeric cells to the approved plan."""
    for fact in plan.get("drawingParameters", []):
        for source in fact.get("evidence", []):
            path, sha = source.get("path"), source.get("sha256")
            versions = attachments.get(path, {})
            item = versions.get(sha, {})
            if (source.get("method") == "excel_cell" and len(versions) == 1 and not item.get("drawing_acceptance")
                    and sha and item.get("parameter_layout") and item.get("numeric_cells")):
                plan.setdefault("parameterTables", {})[path] = dict(
                    sha256=sha, layout=item["parameter_layout"], numbers=item["numeric_cells"])


def _ordinary_replacement(plan, path, item):
    snapshot = plan["parameterTables"][path]
    previous, current = snapshot["sha256"], item.get("sha256")
    if not current or item.get("parameter_layout") != snapshot["layout"]:
        raise ValueError("参数表的工作表、单元格、文字或单位有变，或包含公式。请重新规划。")
    old, new = snapshot["numbers"], item.get("numeric_cells") or {}
    if old.keys() != new.keys() or any(old[s].keys() != new[s].keys() for s in old):
        raise ValueError("参数表数值位置改变，请重新规划。")
    changed = {}
    for sheet, cells in new.items():
        for address, value in cells.items():
            before = old[sheet][address]
            if value == before:
                continue
            cell = f"{sheet}!{address}"
            unit = (item.get("cell_units") or {}).get(sheet, {}).get(address)
            if unit not in FACTORS or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{cell} 仅支持带明确长度单位的正尺寸，请重新规划。")
            changed[cell] = (before, value, unit)
    if not changed or current == previous:
        raise ValueError("参数表没有可更新的数值变化。")
    snapshot.update(sha256=current, numbers=deepcopy(new))
    return path, previous, current, changed, {}


_SELECTED = r"(?:更新|同步|修订|修改|刷新)(?:一下)?(?:刚才|当前|已)?选中的?(?P<target>[\u4e00-\u9fff]{1,20})"


def check_excel_target(text, title):
    """A named selection cannot redirect a replacement to another drawing."""
    match = re.search(_SELECTED, re.sub(r"\s+", "", text))
    if match and match["target"] not in {"图纸", "图形", "工程图", "零件", "零件图"}:
        if match["target"] not in (title or ""):
            raise ValueError("请核对选中图纸的名称，或选中原图后发送“按新版 Excel 更新当前图纸”。")


def excel_revision_mode(text):
    """Only a standalone instruction may replace the approved source."""
    text = re.sub(r"\s+", "", text)
    source = r"(?:Excel|xlsx|验收表|参数表)(?:验收表|参数表|表格|表)?"
    action = r"(?:更新|同步|修订|修改|刷新)(?:一下)?(?:当前|这张|现有|原有|这份)?(?:的)?(?:CAD)?(?:图纸|图形|工程图|DWG)"
    # Permit a reference to the selected drawing and review-only clauses.
    # Extra design edits must never disappear into a workbook replacement.
    prefix = rf"(?:请)?(?:帮我)?(?:按|按照|根据|使用|用)(?:附件中?的?|这份)?(?:新版|最新的?|新)?(?:同名)?{source}[，,]?"
    request = re.fullmatch(prefix + rf"(?:{action}|{_SELECTED})(?:[。！!，,](?P<details>.+))?", text.rstrip("。！!"), re.I)
    if request:
        details = re.split(r"[。！!，,]", request["details"]) if request["details"] else []
        review = (r"(?:请)?(?:先)?(?:列出|说明|核对)(?:变化|变更|受影响|对应|全部|的|单元格|孔|原生|标注|尺寸|、|及|和)+"
                  r"|核对其余几何保持不变|(?:请)?(?:先)?(?:给我|展示|生成)(?:修订)?任务单"
                  r"|确认后另存新版|保留原图")
        if all(re.fullmatch(review, part) for part in details):
            return "direct"
        if request["target"]:
            raise ValueError("请将其他要求分开发送。表格联动请单独发送“按新版 Excel 更新当前图纸”。")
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
    if not re.fullmatch(prefix + action + r"[。！!]?", text, re.I):
        raise ValueError("请将其他要求分开发送。表格联动请单独发送“按新版 Excel 更新当前图纸”。")
    return mode or "direct"


def excel_revision_requested(text):
    return excel_revision_mode(text) is not None


def _replacement(plan, attachments):
    if len(attachments) != 1:
        raise ValueError("请单独上传一份与原图绑定的同名新版 Excel 表。")
    path, files = next(iter(attachments.items()))
    if len(files) != 1 or not path.lower().endswith(".xlsx"):
        raise ValueError("请只保留一个版本的 XLSX 文件。")
    if path in plan.get("parameterTables", {}):
        return _ordinary_replacement(plan, path, next(iter(files.values())))
    rules, errors = source_rules(attachments)
    if errors:
        raise ValueError("；".join(errors))
    new = {row["cell"]: row for row in rules}
    old = [row for row in plan["requirements"] if (row.get("id") or "").startswith("source_acceptance:")
           and row.get("source", "").startswith(path + " · ")]
    if not old and any(s.get("path") == path for f in plan.get("drawingParameters", []) for s in f["evidence"]):
        raise ValueError("缺少原表快照，或原表含公式。请用原始普通参数表重新建单后再换版。")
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


def _resize_full_sections(model, changes):
    """Keep a full section attached to the linked plate, including any overrun."""
    sizes = {(key, row["path"].split(".")[-1]): (row["before"], row["after"])
             for row in changes if row["path"].endswith((".geometry.width", ".geometry.height"))
             for key in row["members"]}
    if not sizes:
        return
    index = _index(model)
    views = {v["id"]: v for v in model["views"]}
    updated = set()
    for op in model["operations"]:
        if op["kind"] != "plate_section_view":
            continue
        edge = index["operations"][op["inputs"]["source"]]
        outline = edge["inputs"]["outline"]
        view = views[op["inputs"]["view"]]
        if view["kind"] != "section" or view["id"] in updated:
            continue
        section = view["section"]
        axis = 0 if section["viewing_direction"] in ("up", "down") else 1
        size = sizes.get((outline, ("width", "height")[axis]))
        if not size:
            continue
        before, after = size
        origin = index["features"][outline]["geometry"]["origin"][axis]
        first, last = sorted(section["cutting_line"], key=lambda p: p[axis])
        if first[axis] <= origin + 1e-7 and last[axis] >= origin + before - 1e-7:
            last[axis] += after - before
            updated.add(view["id"])


def _propagate_sizes(original, model, changes):
    """Only carry a whole, directly bound measurement through its member checks."""
    protected = set()
    for constraint in parameter_constraints(original):
        section, key, _ = binding_target(constraint["path"])
        if section == "requirements":
            protected.add(key)
    for link in original.get("requestTrace", {}).get("links", []):
        if link.get("origin") in {"request", "document"}:
            protected.add(link["id"])
    batches = {}
    for row in changes:
        if row.get("datum"):
            continue
        field = row["path"].split(".")[-1]
        axis = {"width": "x", "height": "y", "radius": None, "diameter": None}[field]
        factor = 2 if field == "radius" else 1
        batch = batches.setdefault(axis, {})
        for key in row["members"]:
            change = (axis, row["before"] * factor, row["after"] * factor)
            if batch.setdefault(key, change) != change:
                raise ValueError(f"{key} 的多个尺寸来源不一致，请核对参数。")
    return [update for axis, batch in batches.items()
            for update in _revise_member_sizes(model, batch, diameter=axis is None, protected=protected)]


def _project_holes(model, members, before, after):
    """Propose only a complete, isolated bank of orthographic hidden edges."""
    views = {v["id"]: v for v in model.get("views", [])}
    source = members[0].get("view")
    if len(views) < 2:
        return []
    if any(m.get("view") != source for m in members):
        raise ValueError("孔组跨视图，无法唯一确定投影，请重新规划。")
    centers = [m["geometry"]["center"] for m in members]
    updates = []
    for op in model.get("operations", []):
        target = op["inputs"].get("view")
        if op["kind"] != "hidden_lines" or target == source:
            continue
        view = views.get(target, {})
        direction = view.get("direction")
        if (views.get(source, {}).get("direction") != "front" or direction not in ("right","left","top","bottom")
                or any(views[v].get("coordinate_space") != "view" for v in (source, target))):
            raise ValueError(f"{op['id']} 缺少可核对的正交投影基准，请重新规划。")
        axis = int(direction in ("right", "left"))
        marks = sorted(set(c[axis] for c in centers))
        lines = op["parameters"].get("lines", [])
        if not lines or any(not isinstance(line, dict) or not {"start","end"} <= line.keys() for line in lines):
            raise ValueError(f"{op['id']} 无法核对隐线，请重新规划。")
        ordered = sorted(lines, key=lambda line: line["start"][axis])
        spans = {tuple(sorted((line["start"][1-axis], line["end"][1-axis]))) for line in lines}
        edges = [(point + sign * before/2, point + sign * after/2) for point in marks for sign in (-1, 1)]
        if (len(members) < 2 or len(lines) != len(edges) or len(spans) != 1 or updates
                or view.get("parent_view") not in (None, source)
                or view.get("scale", 1) != views[source].get("scale", 1)
                or any(b-a <= max(before, after) for a,b in zip(marks, marks[1:]))
                or any(abs(line[end][axis]-old) > 1e-6 for line,(old,_) in zip(ordered,edges)
                       for end in ("start","end"))):
            raise ValueError(f"{op['id']} 隐线组与孔组无法唯一对应，请重新规划。")
        for line, (_, new) in zip(ordered, edges):
            line["start"][axis] = line["end"][axis] = new
        updates.append(dict(id=op["id"], count=len(lines), view=target))
    return updates


def _update_diameter_notes(plan, changes):
    model = plan["planV2"]
    features = _index(model)["features"]
    hole_changes = [row for row in changes if row["path"].endswith(".geometry.diameter")
                    and all(features[key]["kind"] == "hole" for key in row["members"])]
    # Keep each binding in the audit trail, but resolve callouts and
    # projections once for the full set driven by the same worksheet cell.
    groups = {}
    for row in hole_changes:
        key = (row["cell"], row["before"], row["after"])
        groups.setdefault(key, []).append(row)
    hole_changes = [rows[0] for rows in groups.values()]
    for rows in groups.values():
        row = rows[0]
        member_ids = dict.fromkeys(key for change in rows for key in change["members"])
        members = [features[key] for key in member_ids]
        old, new = row["before"], row["after"]
        if any(other is not row and (other["before"] == old or other["after"] == old)
               for other in hole_changes):
            raise ValueError("多个孔组的变更直径重合，无法核对说明归属，请重新规划。")
        ambiguous = any(f["id"] not in member_ids and f["kind"] in ("circle", "hole")
                        and math.isclose(f["geometry"].get("radius", -1)*2, old)
                        for f in features.values())
        if ambiguous and any(op["kind"] == "hidden_lines" for op in model["operations"]):
            raise ValueError("存在同径对象，无法确定投影归属，请重新规划。")
        row["projectionChanges"] = _project_holes(model, members, old, new)
        # Only explicit group counts paired with a diameter, never bare numbers.
        count = str(len(members))
        if len(members) <= 10:
            count = f"(?:{count}|{'一二三四五六七八九十'[len(members)-1]})"
        token = re.compile(r"(?<![\d.一二三四五六七八九十百])(" + count
                           + r"\s*(?:[×xX]|个(?:安装|定位|连接|通)?孔均为)\s*[ØøΦφ⌀∅]\s*)(\d+(?:\.\d+)?)(?![\d.])")
        def replace(match):
            if not math.isclose(float(match[2]), old, abs_tol=1e-8):
                return match[0]
            if ambiguous:
                raise ValueError("存在同径对象，无法确定孔组说明归属，请重新规划。")
            return match[1] + str(new).removesuffix(".0")
        for op in [*model["operations"], *model["annotations"]]:
            if op["kind"] != "technical_note":
                continue
            params = op["parameters"]
            text = params.get("content", "")
            revised = token.sub(replace, text)
            if revised != text:
                params["content"] = revised
                row.setdefault("textChanges", []).append(dict(before=text, after=revised))
        if sheet := plan["geometry"].get("sheet"):
            sheet["notes"] = [token.sub(replace, text) for text in sheet.get("notes", [])]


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
    ordinary = path in plan.get("parameterTables", {})
    if ordinary and mode != "direct":
        raise ValueError("普通参数表只支持直接绑定尺寸。阵列定位请使用 CAD 验收表。")
    for record in plan.get("attachmentDigests", []):
        if record["path"] == path:
            if record["sha256"] != previous:
                raise ValueError("附件摘要与来源版本不符。")
            record["sha256"] = current
    pitch_cell = None
    pitch_checks = []
    pitch_bindings = set()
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
            if ordinary and cell not in changed:
                if source.get("sha256") != previous:
                    raise ValueError(f"{cell} 来源版本不一致。")
                source["sha256"] = current
                continue
            if (source.get("sha256") != previous or source.get("method") != "excel_cell"
                    or source.get("qualifier") != "exact" or len(evidence) != 1
                    or fact.get("status") != "resolved" or (not ordinary and source["location"] != SHEET_NAME)):
                raise ValueError(f"{cell} 需要原表的单一确定来源。")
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
                if section == "hole_patterns" and field == "pitch_x":
                    if cell != pitch_cell:
                        raise UnboundChange([cell], f"{cell} 修改横向孔距需要指定阵列定位基准。")
                    # apply_pitch resolves the actual group from the measured
                    # anchors, then verifies the original spacing and margins.
                    pitch_bindings.add(target)
                    binding["value"] = value
                    continue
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
    _resize_full_sections(plan["planV2"], changes)
    if pitch_cell:
        if any(row["cell"] == pitch_cell for row in changes):
            raise ValueError("该孔距已有直接绑定，请核对原参数驱动方式。")
        rule = rows[pitch_cell]
        expected = rule["expected"]
        delta = changed.get(pitch_cell, (expected["value"], expected["value"], expected["unit"]))
        movement = apply_pitch(plan["planV2"], rule, delta, mode, original["planV2"])
        if pitch_bindings and pitch_bindings != {movement["path"]}:
            raise ValueError("孔距的参数绑定与验收孔心所属阵列不一致。")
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
    if updates := _propagate_sizes(original, plan["planV2"], changes):
        revision["ruleChanges"] = updates
    if ordinary:
        revision["ordinary"] = True
        _update_diameter_notes(plan, changes)
    return _recompile_revision(plan, base, deepcopy(plan["planV2"]), plan["outputTitle"].removesuffix(" 表格修订") + " 表格修订",
                               previous=original, excelRevision=revision)
