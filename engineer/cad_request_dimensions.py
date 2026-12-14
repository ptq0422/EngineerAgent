"""Bind exact dimensional clauses to typed CAD outputs, independently of model quotes."""
import math
import re
from collections import Counter

from cad_request_contract import unconditional_groups
from cad_geometry_checks import compiled_geometry
from cad_plate_measurements import bounds, check_pattern

KIND = "request_measurement_relation"
UNITS = {"毫米": 1, "mm": 1, "厘米": 10, "cm": 10, "米": 1000, "m": 1000,
         "平方米": 1, "㎡": 1, "m²": 1, "m2": 1}
AREA = {"平方米", "㎡", "m²", "m2"}
# The field determines the measuring operator. Never search geometry by numeric value.
FIELDS = {"外轮廓面积": "area", "东西长": "east", "南北宽": "north",
          "门宽": "door", "门洞宽": "door", "窗宽": "window", "窗洞宽": "window",
          "墙厚": "wall", "板宽": "width", "板高": "height", "板厚": "thickness",
          "宽": "width", "高": "height", "厚": "thickness"}
UNIT = "|".join(sorted(UNITS, key=len, reverse=True))
TERM = re.compile(rf"({'|'.join(FIELDS)})\s*(?:为|=|：)?\s*(\d+(?:\.\d+)?)\s*({UNIT})?", re.I)


# A dimensional span may be part of a larger instruction. Keep literal offsets so
# another occurrence of the same number cannot borrow its proof.
PREFIX = r"(?:请)?(?:用\s*AutoCAD\s*)?(?:设计|绘制|画出|画|新建)?(?:一[个块套座张])?\s*"
LENGTH = r"(?:mm|cm|m|毫米|厘米|米)"
NUMBER = r"\d+(?:\.\d+)?"
PLATE_SIZE = re.compile(
    rf"{PREFIX}(?P<size>({NUMBER})\s*[×x*]\s*({NUMBER})\s*[×x*]\s*({NUMBER})\s*({LENGTH}))"
    r"\s*的?(?:(?!的)[\u4e00-\u9fff]){0,12}板", re.I)
SITE_SIZE = re.compile(
    rf"{PREFIX}(?P<size>东西长\s*{NUMBER}\s*{LENGTH}\s*、\s*南北宽\s*{NUMBER}\s*{LENGTH})"
    r"\s*的?(?:矩形)?(?:车间|场地|住宅|厂房)", re.I)
# Split additive instructions only. Alternatives, exclusions and conditions do not
# provide independent unconditional targets.
ADDITIVE = re.compile(r"\s*(?:并且|以及|同时|且|并|、)\s*")
UNSAFE = re.compile(r"禁止|不能|不用|不得|不要|不要求|无需|并非|不是|或|任选|若|如果|否则|假如|除非|可选|二选|不含|仅当|[?？]|[（）()「」“”]")


def fragments(rows):
    for index, row in enumerate(rows):
        text = row["text"]
        if (row["kind"] not in ("给定数值", "明确要求") or row.get("withdrawnBy")
                or row.get("needsReview") or UNSAFE.search(text)):
            continue
        match = PLATE_SIZE.fullmatch(text) or SITE_SIZE.fullmatch(text)
        if match:
            yield index, row, match.start("size"), match["size"], match
            continue
        # Keep the common subject of an abbreviated list ("宽…、高…、厚…").
        terms = [TERM.fullmatch(part.strip()) for part in text.split("、")]
        if all(terms) and any(term[1] in {"宽", "高", "厚"} for term in terms):
            yield index, row, 0, text, None
            continue
        start = 0
        for separator in ADDITIVE.finditer(text):
            yield index, row, start, text[start:separator.start()], None
            start = separator.end()
        yield index, row, start, text[start:], None


def default_unit(rows):
    defaults = [m[1].lower() for row in rows
                if (m := re.fullmatch(rf"单位\s*(?:为|：)?\s*({UNIT})", row["text"], re.I))]
    return defaults[0] if len(defaults) == 1 else None


# Bare dimensions can inherit only an explicit drawing subject or a dimension
# from the same group. A suffix alone cannot identify the measured object.
PLATE_SUBJECT = re.compile(
    r"(?:安装板|底板|转接板|板|(?:请)?(?:用\s*AutoCAD\s*)?(?:设计|绘制|画出|画|新建)"
    r"(?:一块)?\s*[\u4e00-\u9fff]{0,12}板)", re.I)


def quantities(rows, default):
    for index, row, offset, source, match in fragments(rows):
        terms = []
        if match and match.re is PLATE_SIZE:
            _, w, h, t, unit = match.groups()
            parsed = zip(("板宽", "板高", "板厚"), (w, h, t), (unit,)*3)
        else:
            parts = [TERM.fullmatch(part.strip()) for part in source.split("、")]
            if not all(parts):
                continue
            parsed = (part.groups() for part in parts)
        for label, number, unit in parsed:
            unit = unit.lower() if unit else default
            field = FIELDS[label]
            value = float(number) * UNITS.get(unit, 0)
            if not 0 < value < math.inf or (unit in AREA) != (field == "area"):
                break
            terms.append((field, label, value))
        else:
            if any(label in {"宽", "高", "厚"} for _,label,_ in terms):
                previous = rows[index-1]["text"] if index and not offset else ""
                if not (source.startswith(("板宽", "板高", "板厚"))
                        or PLATE_SUBJECT.fullmatch(previous)
                        or (previous.startswith(("板宽", "板高", "板厚")) and TERM.fullmatch(previous))):
                    continue
            yield row, terms, offset, source


def targets(plan):
    """Only resolve drawings with a single unambiguous measuring context."""
    draft = plan["planV2"]
    frames = plan.get("viewFrames", {})
    rooms = [r for r in plan["requirements"] if r["kind"] == "room_access_relation"]
    edges = [op for op in draft.get("operations", []) if op["kind"] == "plate_edge_view"]
    sites = [r for r in plan["requirements"] if r["kind"] == "equipment_access_relation"]
    if len(sites) + len(rooms) + len(edges) != 1:
        return
    if sites:
        view = sites[0]["view"]
        for field in ("east", "north"):
            yield field, view, frames[view]["scale"], ["boundary"]
    if rooms:
        room = rooms[0]
        spec = room["expected"]
        view = room["view"]
        scale = frames[view]["scale"]
        for field in ("area", "east", "north"):
            yield field, view, scale, spec["outer"]
        for kind in ("door", "window"):
            ids = [o["id"] + suffix for o in spec["openings"] if o["kind"] == kind
                   for suffix in (".start_jamb", ".end_jamb")]
            if ids:
                yield kind, view, scale, ids
        walls = [f["id"] for f in draft["features"] if f["kind"] == "wall" and f["view"] == view]
        if walls:
            yield "wall", view, scale, [w + suffix for w in walls for suffix in (".start_cap", ".end_cap")]
    if edges:
        edge = edges[0]
        outline = edge["inputs"]["outline"]
        front = next(f["view"] for f in draft["features"] if f["id"] == outline)
        for field in ("width", "height"):
            yield field, front, frames[front]["scale"], [outline]
        view = edge["inputs"]["view"]
        yield "thickness", view, frames[view]["scale"], [edge["id"] + ".outline"]


COUNT = r"(?:[1-9]\d{0,3}|[一二两三四五六七八九十])"
GRID = re.compile(rf"(?:孔阵列|安装孔|孔位)?\s*({COUNT})\s*列\s*({COUNT})\s*[排行]")
MARGIN = re.compile(rf"孔(?:心|中心)(?:距|到)(相邻两边|上下边|左右边)(?:均为|各为|各|为)?\s*({NUMBER})\s*({LENGTH})?", re.I)
GAP = re.compile(
    rf"(?P<scope>孔、窗、(?:外边|板边)|孔(?:壁|边)?(?:与|到|至)板边)(?:之间|间)?"
    rf"(?:最小净距(?:为|至少|不小于|≥)?|净距(?:至少|不小于|≥))\s*({NUMBER})\s*({LENGTH})?", re.I)


def count_value(text):
    return int(text) if text.isdigit() else "〇一二三四五六七八九十".index(text.replace("两", "二"))


def hole_context(rows, index):
    for step in (-1, 1):
        for i in range(index + step, len(rows) if step == 1 else -1, step):
            text = rows[i]["text"]
            if re.fullmatch(r"(?:左右|上下|水平|竖直)?居中", text):
                continue
            if re.match(r"孔心|孔中心|孔阵列|安装孔|孔位|孔距", text):
                return True
            break
    return False


def pattern_terms(rows, default):
    for index, row in enumerate(rows):
        if row.get("withdrawnBy") or row.get("needsReview") or row["kind"] in ("禁止", "保持", "撤销"):
            continue
        text = row["text"]
        if match := GRID.fullmatch(text):
            # An unqualified row count needs a hole context, not just a pattern in the plan.
            if not text.startswith(("孔阵列","安装孔","孔位")):
                if not hole_context(rows, index):
                    continue
            yield row, "grid", [count_value(n) for n in match.groups()]
            continue
        if match := MARGIN.fullmatch(text):
            mode = {"相邻两边":"corner", "上下边":"vertical", "左右边":"horizontal"}[match[1]]
        elif match := GAP.fullmatch(text):
            mode = "clearance" if "窗" in match["scope"] else "hole_edge"
        else:
            continue
        unit = match[3].lower() if match[3] else default
        if unit in UNITS and unit not in AREA:
            value = float(match[2])*UNITS[unit]
            if 0 < value < math.inf:
                yield row, mode, value


def pattern_rules(plan, terms, facts):
    patterns = [r for r in plan["requirements"] if r["kind"]=="hole_pattern_relation"]
    if not terms or len(patterns)!=1:
        return []
    pattern = patterns[0]
    view = pattern["view"]
    outline = pattern["expected"]["outline"]
    holes = pattern["expected"]["holes"]
    draft = plan["planV2"]
    features = {f["id"]:f for f in draft["features"] if f["view"]==view}
    if (not holes or outline not in features or
            set(holes) != {k for k,f in features.items() if f["kind"]=="hole"}):
        return []
    edges = [op for op in draft.get("operations",[]) if op["kind"]=="plate_edge_view"
             and op["inputs"]["outline"]==outline]
    if len(edges)!=1:
        return []
    scale = plan["viewFrames"][view]["scale"]
    refs = set(edges[0]["inputs"].get("feature_refs",[]))
    groups = {features[k].get("properties", {}).get("pattern") for k in holes}
    windows = sorted(refs - set(holes) - groups)
    counts = Counter(mode for row,mode,value in terms)
    rules = []
    for row,mode,target in terms:
        if counts[mode]!=1:
            continue
        cuts = windows if mode=="clearance" else []
        if mode=="clearance" and (not cuts or any(features.get(k,{}).get("kind")!="polyline" for k in cuts)
                                  or set(features)-{outline}-groups-set(holes)-set(cuts)):
            continue
        if mode=="corner" and len(holes)!=4:
            continue
        ids = [outline,*holes,*cuts]
        try:
            for key in [outline,*cuts]:
                bounds(facts[key])
        except (KeyError, ValueError, TypeError):
            continue
        expected = dict(ids=ids, clause=row["id"], outline=outline, holes=holes,
                        windows=cuts, scale=scale, mode=mode, target=target)
        passed, detail = check_pattern(expected, facts)
        if not passed:
            raise ValueError(f"原始需求「{row['text']}」与编译图形不一致。{detail}")
        rules.append(dict(id="request_measure:"+row["id"],kind=KIND,source=row["text"],
                          severity="error",expected=expected))
    return rules


def measure(item, facts):
    field, scale = item["field"], item["scale"]
    shapes = [facts[key] for key in item["ids"]]
    if field in ("width", "height", "thickness"):
        a,b,c,d = bounds(shapes[0])
        width, height = c-a, d-b
        return [(width if field == "width" else height) / scale]
    if field in ("east", "north") and len(shapes) == 1:
        vertices = shapes[0]["vertices"]
        if len(vertices) != 6 or shapes[0]["closed"] or any(shapes[0].get("bulges") or []):
            raise ValueError("场地边界不完整")
        axis = 0 if field == "east" else 1
        coords = [p[axis] for p in vertices]
        return [(max(coords) - min(coords)) / scale]
    segments = [(s["start"], s["end"]) for s in shapes]
    if field == "wall":
        return [math.dist(a,b) / scale for a,b in segments]
    if field in ("door", "window"):
        centers = [tuple((x+y)/2 for x,y in zip(a,b)) for a,b in segments]
        return [math.dist(a,b) / scale for a,b in zip(centers[::2], centers[1::2])]
    x, y = zip(*(p for segment in segments for p in segment))
    w, h = (max(x)-min(x))/scale, (max(y)-min(y))/scale
    return [{"area": w*h/1e6, "east": w, "north": h}[field]]


def verify(expected, facts):
    if "chain" in expected:
        from cad_derivations import verify as verify_chain
        return verify_chain(expected["chain"], facts)
    if "decision" in expected:
        from cad_request_decisions import verify_decision
        return verify_decision(expected, facts)
    if "mode" in expected:
        return check_pattern(expected, facts)
    details = []
    passed = True
    for item in expected["items"]:
        try:
            values = measure(item, facts)
            if not values or not all(math.isfinite(x) for x in values):
                raise ValueError("无有效读数")
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
            return False, item["label"] + "缺少有效几何证据"
        target = item["target"]
        passed &= all(math.isclose(v,target,abs_tol=1e-6,rel_tol=0) for v in values)
        unit = "m²" if item["field"] == "area" else "mm"
        read = " / ".join(f"{v:.9g}" for v in sorted(set(values)))
        details.append(f"{item['label']}要求 {target:.9g}，读数 {read} {unit}（{len(values)} 处）")
    return bool(details) and passed, "；".join(details)


def bind_dimensions(plan):
    """Generate rules only for first-turn creations. Revisions use their own change contract."""
    contract = plan.get("requestContract") or {}
    requests = contract.get("requests", [])
    draft = plan.get("planV2") or {}
    if (len(requests) != 1 or len(requests[0]["turns"]) != 1 or contract.get("inheritedMissing")
            or plan.get("revisionBase") or draft.get("unit") != "mm"):
        return []
    groups = list(unconditional_groups(requests[0]))
    default = default_unit(row for group in groups for row in group)
    clauses = [term for group in groups for term in quantities(group, default)]
    pattern_inputs = [term for group in groups for term in pattern_terms(group, default)]
    rules = compile_dimensions(plan, clauses, pattern_inputs)
    rules.extend(chain_rules(plan, groups))
    return rules


def chain_rules(plan, groups):
    """Bind only explicit, complete clauses with one possible dimension chain."""
    from cad_derivations import KIND as CHAIN
    chains = [r["expected"] for r in plan.get("requirements", [])
              if r["kind"] == CHAIN and r["expected"]["mode"] == "sum"]
    if not chains:
        return
    facts = compiled_geometry(plan["calls"], plan["callOutputs"])
    for group in groups:
        for row in group:
            if row.get("withdrawnBy") or row.get("needsReview"):
                continue
            text = row["text"]
            prefix = r"(?:沿)?([xy])(?:轴方向|轴|方向)\s*"
            equal = re.fullmatch(prefix + rf"分[成为]\s*({COUNT})\s*(?:等份|个?等跨)", text, re.I)
            ordered = re.fullmatch(prefix + rf"分段(?:宽度|长度)?依次为\s*({NUMBER}(?:\s*、\s*{NUMBER})+)\s*({LENGTH})", text, re.I)
            match = equal or ordered
            if not match:
                continue
            axis = int(match[1].lower() == "y")
            candidates = [c for c in chains if c["axis"] == axis and c["unit"] == "mm"]
            if len(candidates) != 1:
                continue
            chain = dict(candidates[0])
            # A unique sub-chain may still be only part of an ambiguous whole.
            targets_in_chain = {r["target"] for r in chain["dimensions"]}
            if any(k not in targets_in_chain and f.get("axis") == "xy"[axis]
                   for k, f in facts.items()):
                continue
            if equal:
                chain["equal_count"] = count_value(equal[2])
            else:
                chain["ordered"] = [float(v)*UNITS[ordered[3].lower()] for v in ordered[2].split("、")]
            expected = dict(chain=chain, ids=chain["ids"], clause=row["id"])
            passed, detail = verify(expected, facts)
            if not passed:
                raise ValueError(f"原始需求「{text}」与编译图形不一致。{detail}")
            yield dict(id="request_chain:"+row["id"], kind=KIND, source=text,
                       severity="error", expected=expected)


def compile_dimensions(plan, clauses, pattern_inputs):
    if not clauses and not pattern_inputs:
        return []
    counts = Counter(field for _, terms, _, _ in clauses for field, _, _ in terms)
    try:
        bindings = {field:(view,scale,ids) for field,view,scale,ids in targets(plan)}
    except (KeyError, StopIteration, TypeError):
        return []
    if not bindings:
        return []
    facts = compiled_geometry(plan["calls"], plan["callOutputs"])
    rules = pattern_rules(plan, pattern_inputs, facts)
    for row, terms, offset, source in clauses:
        if not all(counts[f] == 1 and f in bindings for f, _, _ in terms):
            continue
        items = [dict(field=f,label=label,target=value,scale=bindings[f][1],ids=bindings[f][2])
                 for f,label,value in terms]
        ids = list(dict.fromkeys(k for item in items for k in item["ids"]))
        expected = dict(ids=ids,items=items,clause=row["id"],offset=offset)
        if not all(k in facts for k in ids):
            continue
        try:
            for item in items:
                measure(item, facts)
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
            continue
        passed, detail = verify(expected,facts)
        if not passed:
            raise ValueError(f"原始需求「{row['text']}」与编译图形不一致。{detail}")
        suffix = f":{offset}" if source != row["text"] else ""
        rules.append(dict(id="request_measure:"+row["id"]+suffix,kind=KIND,source=source,
                          severity="error",expected=expected))
    return rules
