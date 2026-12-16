"""Resolve a horizontal hole pitch from an explicit datum and a measured pair."""
from copy import deepcopy
import math
import re

from cad_interval import IntervalConflict, solve_interval

from cad_geometry_checks import parse_anchor, rectangular_plate
from cad_plan_contract import pattern_members
from cad_relations import TOLERANCE
from engineering_parameters import FACTORS

DATUM_LABELS = {"left": "固定左列", "right": "固定右列", "center": "相对板宽居中", "both": "固定两端",
                "extend": "增加一列并保持左右孔心边距"}


def solve_columns(columns, pitch, datum, bounds, unit=""):
    """x[i] = start + i * pitch. All supplied constraints must give the same start."""
    lo, hi = bounds
    if (len(columns) < 2 or hi <= lo or pitch <= 0 or
            not all(math.isfinite(v) for v in [lo, hi, pitch, *columns])):
        raise ValueError("需要有效的板宽、正孔距和至少两列孔。")
    span = (len(columns) - 1) * pitch
    anchors = {"left": {"start": columns[0]}, "right": {"end": columns[-1]},
               "center": {"center": (lo + hi) / 2}, "both": {"start": columns[0], "end": columns[-1]}}
    if datum not in anchors:
        raise ValueError("请指定固定左列、固定右列或孔阵列居中。")
    try:
        start = solve_interval(length=span, **anchors[datum]).start
    except IntervalConflict as exc:
        raise ValueError(f"固定两端时首末列间距为 {exc.derived:.12g}{unit}，"
                         f"新孔距需要 {len(columns)-1} × {pitch:.12g} = {span:.12g}{unit}。"
                         f"若保持两端和列数，孔距应为 {exc.derived/(len(columns)-1):.12g}{unit}。") from exc
    return [start + i * pitch for i in range(len(columns))]


def update_count_labels(plan, movement):
    """Only edit explicit total counts when one array owns all holes."""
    model = plan["planV2"]
    count = len(movement["members"])
    prior = count - len(movement["added"])
    digits = "零一二三四五六七八九"
    def numeral(n):
        if n < 10:
            return digits[n]
        if n < 100:
            tens, ones = divmod(n, 10)
            return (digits[tens] if tens > 1 else "") + "十" + (digits[ones] if ones else "")
        return str(n)

    names = [str(prior), numeral(prior)]
    if prior == 2:
        names.append("两")
    token = r"(?<![\d.零一二三四五六七八九十百ΦφØ])(?:" + "|".join(names) + ")"
    changes = {}
    def replace(text, title=False):
        if not text:
            return text
        suffix = r"(?=\s*(?:个\s*)?(?:安装|定位|贯穿|通)?孔)" if title else r"(?=\s*个\s*(?:安装|定位|贯穿|通)?孔)"
        updated = re.sub(token + suffix, lambda m: str(count) if m[0].isdigit() else numeral(count), text)
        if updated != text:
            if len(pattern_members(model["features"])) != 1 or any(
                    f["kind"] == "hole" and f["id"] not in movement["members"] for f in model["features"]):
                raise ValueError("存在多个孔组，无法确定标题或说明中的孔数归属。请先核对文字。")
            changes[text] = updated
        return updated

    plan["outputTitle"] = replace(plan["outputTitle"], True)
    sheet = plan["geometry"].get("sheet") or {}
    for info in (sheet, model.get("presentation") or {}):
        if "title" in info:
            info["title"] = replace(info["title"], True)
        if isinstance(info.get("notes"), list):
            info["notes"] = [replace(note) for note in info["notes"]]
    for item in model["annotations"] + model["operations"]:
        params = item["parameters"]
        if item["kind"] in ("technical_note", "title_block") and "content" in params:
            params["content"] = replace(params["content"], item["kind"] == "title_block")
    movement["textChanges"] = [{"before": a, "after": b} for a, b in changes.items()]


def _extend(model, group, pattern, holes, xs, bounds, old_hi, pitch, rule):
    """Keep member identities, extend each row at the positive end of the axis."""
    lo, hi = bounds
    interval = solve_interval(start=xs[0], end=hi - (old_hi - xs[-1]))
    required = interval.length / len(xs)
    if abs(required - pitch) > TOLERANCE:
        raise ValueError(f"增加一列并保持两侧边距需要孔距 {required:g}，表中为 {pitch:g}。请核对板宽和孔距。")
    if pattern["holes"] != [group]:
        raise ValueError("增列需要按阵列组引用全部成员。")
    features = {item["id"]: item for item in model["features"]}
    original = set(holes)
    right = [key for key in holes if holes[key]["center"][0] == xs[-1]]
    if len({g["radius"] for g in holes.values()}) != 1:
        raise ValueError("不同孔径的阵列需要明确新列孔径。")
    added = {}
    for i, key in enumerate(right, len(holes) + 1):
        new_id = f"{group}_{i}"
        if new_id in features:
            raise ValueError(f"新成员标识 {new_id} 已占用。")
        item = deepcopy(features[key])
        item["id"] = new_id
        item["geometry"]["center"][0] = interval.end
        model["features"].append(item)
        holes[new_id] = item["geometry"]
        added[key] = new_id
    pattern["count"] = len(holes)
    for op in model["operations"] + model["annotations"]:
        inputs = op["inputs"]
        refs = inputs.get("feature_refs") or []
        if op["kind"] in ("centerline", "plate_edge_view") and original <= set(refs):
            inputs["feature_refs"] = [*refs, *added.values()]
        if op["kind"] == "anchored_dimension" and op["parameters"].get("axis") == "x":
            anchors = inputs.get("anchors", [])
            edge = {f"{pattern['outline']}:vertex.{i}" for i in (1, 2)} | {f"{pattern['outline']}:max_x"}
            if edge.intersection(anchors):
                inputs["anchors"] = [f"{added[a[:-7]]}:center" if a.endswith(":center") and a[:-7] in added
                                     else a for a in anchors]
    for view in model["views"]:
        if view.get("section") and view.get("parent_view") == rule["view"]:
            a, b = view["section"]["cutting_line"]
            if a[1] == b[1] and sorted([a[0], b[0]]) == [lo, old_hi]:
                (a if a[0] == old_hi else b)[0] = hi
    return list(added.values())


def apply_pitch(model, rule, change, datum, original=None):
    expected = rule["expected"]
    if rule["kind"] != "linear_dimension_relation" or expected.get("axis") != "x":
        raise ValueError("阵列定位仅适用于横向孔距。")
    refs = [parse_anchor(ref) for ref in expected["anchors"]]
    features = {f["id"]: f for f in model["features"]}
    groups = pattern_members(model["features"])
    pair = {key for key, point in refs if point == "center"}
    matches = [(name, ids) for name, ids in groups.items() if pair <= set(ids)]
    if len(pair) != 2 or len(matches) != 1:
        raise ValueError("孔距必须引用同一阵列的两个孔心。")
    group, keys = matches[0]
    patterns = [p for p in model["hole_patterns"] if
                {key for ref in p["holes"] for key in groups.get(ref, [ref])} == set(keys)]
    if len(patterns) != 1 or patterns[0]["outline"] not in features:
        raise ValueError("需要唯一的阵列及其所属底板轮廓。")
    pattern = patterns[0]
    outline = features[pattern["outline"]]
    geo = outline["geometry"]
    points = geo.get("points", [])
    plate = rectangular_plate(points, geo.get("bulges"))
    if not plate or outline["view"] != rule["view"] or not geo.get("closed"):
        raise ValueError("当前只支持同视图的轴对齐矩形底板。")
    lo, bottom, width, height, radius = plate
    hi = lo + width
    holes = {key: features[key]["geometry"] for key in keys}
    if any(features[k]["view"] != rule["view"] or "center" not in g or "radius" not in g
           or "radius_from" in g for k, g in holes.items()):
        raise ValueError("阵列成员须为同一视图的独立圆孔。")
    before, after, unit = change
    scale = FACTORS[unit] / FACTORS[model["unit"]]
    old, pitch = before * scale, after * scale
    xs = sorted({g["center"][0] for g in holes.values()})
    ys = {g["center"][1] for g in holes.values()}
    a, b = (holes[k]["center"] for k in pair)
    if (abs(a[1] - b[1]) > TOLERANCE or abs(abs(a[0]-b[0])-old) > TOLERANCE
            or len(xs) * len(ys) != len(keys) or len({tuple(g["center"]) for g in holes.values()}) != len(keys)
            or any(abs(right-left-old) > TOLERANCE for left, right in zip(xs, xs[1:]))):
        raise ValueError("原验收尺寸必须对应完整等距阵列中同排相邻两孔。")
    old_hi = hi
    if original:
        prior = next(f for f in original["features"] if f["id"] == outline["id"])
        old_hi = max(p[0] for p in prior["geometry"]["points"])
    added = []
    if datum == "extend":
        added = _extend(model, group, pattern, holes, xs, (lo, hi), old_hi, pitch, rule)
        new = [xs[0] + i * pitch for i in range(len(xs) + 1)]
    else:
        new = solve_columns(xs, pitch, datum, (lo, hi), model["unit"])
    mapping = dict(zip(xs, new))
    for key in keys:
        g = holes[key]
        g["center"][0] = mapping[g["center"][0]]
    for key, g in holes.items():
        x, y = g["center"]
        # Signed distance to the rectangle inset by its corner radius.
        dx = max(lo-x, x-hi) + radius
        dy = max(bottom-y, y-bottom-height) + radius
        clearance = radius - math.hypot(max(dx, 0), max(dy, 0)) - min(max(dx, dy), 0)
        if clearance <= g["radius"] + TOLERANCE:
            raise ValueError(f"修改后 {key} 的孔边触及或超出底板。")
        for other in model["features"]:
            circle = other["geometry"]
            if (other["id"] != key and other["view"] == rule["view"]
                    and "radius" in circle and "center" in circle
                    and math.dist(g["center"], circle["center"]) <= g["radius"] + circle["radius"] + TOLERANCE):
                raise ValueError(f"修改后 {key} 与 {other['id']} 相交或相切，请核对孔距。")
    pattern["pitch_x"] = pitch
    return dict(cell=rule["cell"], label=rule["label"], path=f"hole_patterns.{pattern['id']}.pitch_x",
                members=keys + added, added=added, group=group, before=old, after=pitch, unit=model["unit"], datum=DATUM_LABELS[datum],
                columnsBefore=xs, columnsAfter=new, marginsBefore=[xs[0]-lo, old_hi-xs[-1]],
                marginsAfter=[new[0]-lo, hi-new[-1]])
