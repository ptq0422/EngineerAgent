"""Freeze revision expectations before execution and compare two saved DWGs by output ID."""
import asyncio
import math
from pathlib import Path

from cad_clause_measurements import measure_clauses
from cad_coverage import read_saved_geometry
from cad_geometry_checks import compiled_geometry, obround_profile
from cad_relations import TOLERANCE
from engineering_parameters import FACTORS
from engineering_tasks import digest


def comparable(calls, outputs):
    """Only fields the DWG reader can independently measure. Exclude label placement."""
    result = {}
    for key, item in compiled_geometry(calls, outputs).items():
        if not key:
            continue
        shape = {k: v for k, v in item.items() if k != "layer" and v is not None}
        if "vertices" in shape:
            n = len(shape["vertices"]) - int(not shape["closed"])
            shape["bulges"] = (shape["bulges"] or [0] * n)[:n]
        result[key] = shape
    return result


def _equal(a, b):
    if isinstance(a, (tuple, list)):
        return isinstance(b, (tuple, list)) and len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        return type(b) in (int, float) and math.isclose(a, b, abs_tol=TOLERANCE, rel_tol=0)
    return type(a) is type(b) and a == b


def _fields(a, b):
    return sorted(k for k in a.keys() | b.keys() if not _equal(a.get(k), b.get(k)))


def _read(key, shape, actual):
    fields = {k: actual.get(k) for k in shape}
    if "bulges" in fields and isinstance(fields["bulges"], list):
        fields["bulges"] = fields["bulges"][:len(shape["bulges"])]
    if bad := _fields(shape, fields):
        raise ValueError(f"{key} 的 {'、'.join(bad)} 不符，预期 {shape[bad[0]]}，实测 {fields[bad[0]]}")
    return fields


def _scale(plan, key):
    view = dict(zip(plan["callOutputs"], plan["callViews"])).get(key)
    return next((v["scale"] for v in plan["planV2"]["views"]
                 if v["id"] == view and v["coordinate_space"] == "view"), 1)


def _intent(plan):
    """Independent dimensional targets from the accepted edit, without drawing coordinates."""
    rules = []
    for item in plan.get("openingChanges", []):
        wall, opening = item["wall"], item["id"]
        ids = [wall+".start_cap", opening+".start_jamb", opening+".end_jamb", wall+".end_cap"]
        left, right = item["marginsAfter"]
        rules.append(dict(kind="opening", ids=ids, target=[left, item["after"], right]))
    for slot in plan.get("slotChanges", []):
        rules.append(dict(kind="slot", ids=[slot["id"]], target=[slot["after"], slot["width"]]))
    if holes := plan.get("holeChanges"):
        factor = FACTORS[holes["unit"]]
        for key in holes["ids"]:
            rules.append(dict(kind="move", ids=[key], target=[v/factor for v in holes["deltaMm"]],
                              diameter=holes["diameterMm"]/factor if holes["diameterMm"] is not None else None))
    for row in plan.get("excelRevision", {}).get("changes", []):
        if row.get("datum"):
            pattern = next(p for p in plan["planV2"]["hole_patterns"] if f"hole_patterns.{p['id']}.pitch_x" == row["path"])
            rules.append(dict(kind="columns", ids=[pattern["outline"], *row["members"]],
                              target=[*row["marginsAfter"], row["after"]], count=len(row["columnsAfter"])))
        elif row["path"].endswith((".geometry.diameter", ".geometry.radius")):
            for key in row["members"]:
                rules.append(dict(kind="diameter", ids=[key], target=row["after"] *
                                  (2 if row["path"].endswith(".radius") else 1)))
        elif row["path"].endswith((".geometry.width", ".geometry.height")):
            for key in row["members"]:
                rules.append(dict(kind="span", ids=[key], target=row["after"],
                                  axis=int(row["path"].endswith(".height"))))
    for rule in rules:
        rule["scale"] = _scale(plan, rule["ids"][0])
    return rules


def _preserve(prior, plan):
    """Protect independent design fields even if a bad recompile also moved them."""
    locked = {}
    if plan.get("excelRevision") or plan.get("holeChanges"):
        allowed = {}
        for row in plan.get("excelRevision", {}).get("changes", []):
            for key in row["members"]:
                fields = allowed.setdefault(key, set())
                if row.get("datum"):
                    fields.add("x")
                elif row["path"].endswith((".geometry.diameter", ".geometry.radius")):
                    fields.add("radius")
        if holes := plan.get("holeChanges"):
            for key in holes["ids"]:
                allowed[key] = {"x", "y", "radius"}
        for item in prior["planV2"]["features"]:
            key = item["id"]
            geom = item["geometry"]
            if "radius" in geom and "center" in geom and not geom.get("radius_from"):
                fields = {"x", "y", "radius"} - allowed.get(key, set())
                if fields:
                    locked[key] = sorted(fields)
    return locked


def _circle_values(plan, key, circle):
    feature = next(f for f in plan["planV2"]["features"] if f["id"] == key)
    if frame := plan.get("viewFrames", {}).get(feature.get("view")):
        return frame
    # Older tasks did not persist automatic view origins. Recover the old
    # translation from the archived plan only, never from its DWG readback.
    scale = _scale(plan, key)
    center = feature["geometry"].get("center") or feature["geometry"]["points"][0]
    return dict(origin=[v-scale*c for v, c in zip(circle["center"], center)], scale=scale)


def _local_circle(item, frame):
    x, y = [(a-b)/frame["scale"] for a,b in zip(item["center"], frame["origin"])]
    return dict(x=x, y=y, radius=item["radius"]/frame["scale"])


def _measure(rule, old, new):
    kind, scale = rule["kind"], rule["scale"]
    key, *others = rule["ids"]
    shape = new[key]
    if kind == "opening":
        points = [[(x+y)/2 for x, y in zip(new[k]["start"], new[k]["end"])] for k in rule["ids"]]
        return [math.dist(a, b)/scale for a, b in zip(points, points[1:])]
    if kind == "slot":
        profile = obround_profile(shape)
        return [profile["length"]/scale, profile["width"]/scale] if profile else None
    if kind == "move":
        a, b = [_local_circle(data[key], frame) for data, frame in zip((old, new), rule["frames"])]
        if not _equal(b["radius"], a["radius"] if rule["diameter"] is None else rule["diameter"]/2):
            raise ValueError(f"{key} 孔径与修订要求不符")
        return [b[axis]-a[axis] for axis in ("x", "y")]
    if kind == "section_span":
        return _material_span(new, rule["ids"], scale)
    if kind == "diameter":
        return 2*shape["radius"]/scale
    xs = [p[rule.get("axis", 0)] for p in shape["vertices"]]
    if kind == "span":
        return (max(xs)-min(xs))/scale
    if kind == "columns":
        columns = []
        for x in sorted(new[k]["center"][0] for k in others):
            if not columns or not _equal(x, columns[-1]):
                columns.append(x)
        if len(columns) != rule["count"] or any(not _equal((b-a)/scale, rule["target"][2])
                                                for a, b in zip(columns, columns[1:])):
            raise ValueError(f"{key} 阵列列数或相邻孔距不符")
        return [(columns[0]-min(xs))/scale, (max(xs)-columns[-1])/scale, (columns[1]-columns[0])/scale]
    raise ValueError("未知修订目标")


def _section_rules(prior, plan, before, after):
    """Use the original material span to identify full sections independently of the new cut."""
    model = prior["planV2"]
    ops = {op["id"]: op for op in model.get("operations", [])}
    views = {view["id"]: view for view in model.get("views", [])}
    for op in ops.values():
        if op["kind"] != "plate_section_view":
            continue
        view = views[op["inputs"]["view"]]
        if view["kind"] != "section":
            continue
        outline = ops[op["inputs"]["source"]]["inputs"]["outline"]
        axis = "width" if view["section"]["viewing_direction"] in ("up", "down") else "height"
        prefix = op["id"] + ".material_"
        for row in plan.get("excelRevision", {}).get("changes", []):
            if outline not in row["members"] or not row["path"].endswith(".geometry." + axis):
                continue
            old = [k for k in before if k.startswith(prefix)]
            if not old or not _equal(_material_span(before, old, _scale(prior, old[0])), row["before"]):
                continue
            ids = [k for k in after if k.startswith(prefix)]
            if not ids or not _equal(_material_span(after, ids, _scale(plan, ids[0])), row["after"]):
                raise ValueError(f"{op['id']} 全剖视图材料跨度未随板件尺寸更新，应为 {row['after']}。")
            yield dict(kind="section_span", ids=ids, scale=_scale(plan, ids[0]), target=row["after"])


def _material_span(shapes, ids, scale):
    xs = [point[0] for key in ids for point in shapes[key]["vertices"]]
    return (max(xs) - min(xs)) / scale


def prepare_revision_check(task, plan):
    prior = task["plan"]
    before = comparable(prior["calls"], prior["callOutputs"])
    after = comparable(plan["calls"], plan["callOutputs"])
    handles = dict(task["result"].get("geometryHandles", []))
    common = sorted(before.keys() & after.keys())
    changes = {k: fields for k in common if (fields := _fields(before[k], after[k]))}
    contract = dict(before=before, after=after, handles={k: handles[k] for k in before if k in handles},
                    change=changes, keep=sorted(set(common)-changes.keys()),
                    add=sorted(after.keys()-before.keys()), remove=sorted(before.keys()-after.keys()),
                    intent=_intent(plan), unit=plan["planV2"]["unit"])
    contract["intent"].extend(_section_rules(prior, plan, before, after))
    for rule in contract["intent"]:
        if rule["kind"] == "move":
            key = rule["ids"][0]
            rule["frames"] = [_circle_values(p, key, shape) for p, shape in ((prior, before[key]), (plan, after[key]))]
    locked = _preserve(prior, plan)
    for key, fields in locked.items():
        if key not in before or "center" not in before[key]:
            continue
        if key not in after or "center" not in after[key]:
            raise ValueError(f"未授权移除原圆孔 {key}")
        frames = [_circle_values(p, key, shape) for p, shape in ((prior, before[key]), (plan, after[key]))]
        contract.setdefault("locks", {})[key] = dict(fields=fields, frames=frames)
    if task["result"].get("geometryIndexVersion") and before.keys() - handles.keys():
        raise ValueError("来源版本缺少应有的几何句柄，无法比较修订。")
    return contract


def _snapshot(expected, mapping, saved):
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("修订复核发现重复句柄")
    return {k: _read(k, shape, saved.get(mapping[k].upper(), {})) for k, shape in expected.items() if k in mapping}


def compare_revision(contract, previous, current):
    missing = sorted(contract["before"].keys() - previous.keys())
    changed, kept, measures = {}, [], []
    for key in sorted(contract["after"]):
        if key not in current:
            raise ValueError(f"新版缺少 {key} 的实测证据")
        if key not in previous:
            continue
        fields = _fields(previous[key], current[key])
        if fields != contract["change"].get(key, []):
            raise ValueError(f"{key} 的实测变化与预定修改范围不符")
        if fields:
            changed[key] = {f: [previous[key].get(f), current[key].get(f)] for f in fields}
        else:
            kept.append(key)
    for key, lock in contract.get("locks", {}).items():
        if key not in previous:
            continue
        a, b = [_local_circle(data[key], frame) for data, frame in zip((previous, current), lock["frames"])]
        drift = set(lock["fields"]).intersection(_fields(a, b))
        if drift:
            raise ValueError(f"{key} 未授权的几何变化，需保持 {'、'.join(sorted(drift))}")
    for rule in contract["intent"]:
        key = rule["ids"][0]
        if rule["kind"] == "move" and key not in previous:
            raise ValueError(f"缺少 {key} 的原始孔位，无法验证位移")
        actual = _measure(rule, previous, current)
        if not _equal(rule["target"], actual):
            raise ValueError(f"{key} 修订目标 {rule['target']}，实测 {actual}")
        measures.append(dict(id=key, kind=rule["kind"], actual=actual))
    clauses = measure_clauses(contract.get("clauses", []), previous, current, contract["unit"])
    # Removal from the named output set cannot prove physical absence in a DWG.
    return dict(changed=changed, kept=kept, clauseMeasurements=clauses, added=contract["add"], removed=contract["remove"],
                missing=missing, measures=measures, unit=contract["unit"],
                status="partial" if missing or contract["remove"] or not current else "passed")


async def verify_revision(contract, base, mapping, saved):
    path = Path(base["archive"])
    handles = contract["handles"]
    prior = await read_saved_geometry(path, set(handles.values()))
    if path.is_symlink() or await asyncio.to_thread(digest, path) != base["sha256"]:
        raise ValueError("复核期间来源 DWG 已改变")
    old = _snapshot(contract["before"], handles, prior)
    new = _snapshot(contract["after"], {k: mapping[k] for k in contract["after"] if k in mapping}, saved)
    return compare_revision(contract, old, new)


def revision_summary(result):
    fields = [field for row in result.get("clauseMeasurements", []) for field in row["details"]]
    detail = ""
    if fields:
        detail = (f"本次原文关联的 {len(fields)} 个尺寸字段中，"
                  f"{sum(f['passed'] is True for f in fields)} 个通过，"
                  f"{sum(f['passed'] is False for f in fields)} 个冲突，"
                  f"{sum(f['passed'] is None for f in fields)} 个缺少读数。")
    return (f"两版 DWG 实测变化 {len(result['changed'])} 项，保持 {len(result['kept'])} 项，"
            f"新增 {len(result['added'])} 项，修订目标通过 {len(result['measures'])} 项，"
            f"旧版缺证据 {len(result['missing'])} 项，移除待核对 {len(result['removed'])} 项。{detail}")
