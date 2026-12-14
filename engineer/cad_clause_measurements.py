"""Bind complete revision clauses to measurable fields of stable named outputs."""
from collections import defaultdict
import math
import re

from cad_plan_contract import pattern_members
from cad_relations import TOLERANCE
from engineering_parameters import FACTORS


_CENTER = {"孔阵列居中", "阵列居中", "相对板宽居中"}


def _catalog(plan):
    """Alias lookup is independent of the requested values and the selected edit."""
    model = plan["planV2"]
    views = {v["id"]: v for v in model["views"]}
    entries = defaultdict(list)

    def register(names, kind, ids, view):
        frame = views.get(view, {})
        scale = frame.get("scale", 1) if frame.get("coordinate_space", "view") == "view" else 1
        for name in names:
            entries[name].append(dict(kind=kind, ids=ids, scale=scale))

    for f in model["features"]:
        key, view, kind = f["id"], f.get("view"), f["kind"].casefold()
        if kind == "wall":
            caps = [key+".start_cap", key+".end_cap"]
            register(["墙长", key+".长度"], "distance", caps, view)
            register(["墙厚", key+".厚度"], "thickness", caps, view)
        elif kind in {"window_opening", "door_opening"}:
            wall = f["geometry"]["wall"]
            noun = "窗" if kind == "window_opening" else "门"
            a, b = key+".start_jamb", key+".end_jamb"
            register(["洞宽", noun+"宽", noun+"洞宽", key+".宽度"], "distance", [a, b], view)
            for side, jamb, cap in (("起点", a, "start_cap"), ("终点", b, "end_cap")):
                label = "距墙"+side
                register([label, noun+"洞"+label, noun+label, key+"."+label],
                         "distance", [wall+"."+cap, jamb], view)
        elif kind in {"circle", "hole"}:
            register([key+".直径"], "diameter", [key], view)
        elif kind in {"line", "edge"}:
            register([key+".长度"], "length", [key], view)
    groups = pattern_members(model["features"])
    features = {f["id"]: f for f in model["features"]}
    for pattern in model.get("hole_patterns", []):
        outline = pattern["outline"]
        members = sorted({k for ref in pattern["holes"] for k in groups.get(ref, [ref])})
        if not members or outline not in features:
            continue
        view = features[outline].get("view")
        register(_CENTER, "balance", [outline, *members], view)
        if all(f["id"] in members for f in features.values() if f["kind"].casefold() == "hole"):
            register(["孔径", "安装孔径"], "diameters", members, view)
    return entries


def _parse(text):
    text = re.sub(r"\s+", "", text)
    if text in _CENTER:
        return [(text, 0)]
    keep = re.fullmatch(r"(?:保持(.+?)(?:不变)?|(.+?)保持不变|(?:禁止|不得|不要)(?:修改|改变|调整)(.+))", text)
    if keep:
        names = next(x for x in keep.groups() if x)
        return [(name, None) for name in re.split(r"和|及|、", names)]
    values = []
    for part in text.split("、"):
        match = re.fullmatch(r"(?:同时)?(?:要求|将)?(.+?)(?:改为|调整为|为|=)?(\d+(?:\.\d+)?)(毫米|厘米|米|mm|cm|m)", part, re.I)
        if not match:
            return []
        value = float(match[2])*FACTORS[match[3].lower()]
        if not math.isfinite(value):
            return []
        values.append((match[1], value))
    return values


def bind_measurements(parent, plan, request):
    """Bind the current reply only. No implicit units or cross-version name guessing."""
    old, new = _catalog(parent), _catalog(plan)
    unit = plan["planV2"]["unit"]
    if unit not in FACTORS or parent["planV2"]["unit"] != unit:
        return []
    bindings = []
    for row in request["clauses"]:
        if row["turn"] != len(request["turns"]) or row["kind"] == "撤销":
            continue
        fields = []
        for name, target in _parse(row["text"]):
            if len(old[name]) != 1 or len(new[name]) != 1:
                break
            a, b = old[name][0], new[name][0]
            if a["kind"] == "balance" and not (name in _CENTER and target == 0 and plan.get("excelRevision")):
                break
            if a["kind"] != b["kind"] or a["ids"] != b["ids"]:
                break
            fields.append(dict(name=name, kind=a["kind"], ids=a["ids"], scales=[a["scale"], b["scale"]],
                               target=None if target is None else target/FACTORS[unit]))
        else:
            if fields:
                bindings.append(dict(clause=row["id"], fields=fields))
    return bindings


def _value(field, facts, scale):
    shapes = [facts[key] for key in field["ids"]]
    kind = field["kind"]
    if kind == "distance":
        centers = [[(x+y)/2 for x,y in zip(s["start"], s["end"])] for s in shapes]
        return [math.dist(*centers)/scale]
    if kind in {"length", "thickness"}:
        return [math.dist(s["start"], s["end"])/scale for s in shapes]
    if kind in {"diameter", "diameters"}:
        return [2*s["radius"]/scale for s in shapes]
    if kind == "balance":
        edges = [p[0] for p in shapes[0]["vertices"]]
        xs = [s["center"][0] for s in shapes[1:]]
        return [(min(xs)-min(edges))/scale, (max(edges)-max(xs))/scale]
    raise ValueError(kind)


def measure_clauses(bindings, before, after, unit):
    results = []
    for binding in bindings:
        details = []
        for field in binding["fields"]:
            try:
                a, b = [_value(field, data, scale) for data, scale in zip((before, after), field["scales"])]
            except (KeyError, ValueError, TypeError, IndexError, ZeroDivisionError):
                details.append(dict(name=field["name"], passed=None, ids=field["ids"]))
                continue
            expected = a if field["target"] is None else [field["target"]]*len(b)
            if field["kind"] == "balance":
                # Symmetry constrains the difference, not the absolute margins.
                expected = b[::-1]
            passed = len(expected) == len(b) and all(abs(x-y) <= TOLERANCE for x,y in zip(expected,b))
            details.append(dict(name=field["name"], passed=passed, ids=field["ids"], before=a, after=b,
                                expected=expected, unit=unit, kind=field["kind"]))
        results.append(dict(clause=binding["clause"], details=details))
    return results
