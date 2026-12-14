"""Bind functional clauses to replayed alternatives and the selected DWG geometry."""
from collections import defaultdict, deque
import re

import cad_equipment_concepts as equipment
import cad_layout_concepts as layouts
import cad_layout_refinement as rooms
import cad_plate_concepts as plates
from cad_geometry_checks import compiled_geometry
from cad_request_dimensions import KIND
from cad_request_contract import unconditional_groups

DOMAINS = {"layoutComparison": "room_access_relation",
           "equipmentComparison": "equipment_access_relation",
           "plateComparison": "plate_metrics_relation"}


def room_paths(detail, allowed=None):
    """Only expand permitted intermediate rooms. A private room can be a destination."""
    graph = defaultdict(set)
    entries = []
    for opening in detail["openings"]:
        if opening["kind"] != "door":
            continue
        sides = detail["walls"][opening["wall"]]["rooms"]
        if len(sides) == 1:
            entries.extend(sides)
        else:
            a,b = sides
            graph[a].add(b)
            graph[b].add(a)
    entry, = entries
    paths = {entry: [entry]}
    queue = deque([entry])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph[node]):
            if neighbor not in paths:
                paths[neighbor] = [*paths[node],neighbor]
                if allowed is None or neighbor in allowed:
                    queue.append(neighbor)
    return paths


def resolve_names(text, names):
    # Do not guess which rooms a pronoun or a partial name refers to.
    parts = re.split("、|和|及", text)
    resolved = set()
    for part in parts:
        if part in names:
            resolved.add(part)
        elif match := re.fullmatch(r"([一二两三四五六七八九1-9])个卧室",part):
            bedrooms = {n for n in names if n.endswith(("卧室","主卧","次卧"))}
            number = match[1].replace("两","二")
            count = int(number) if number.isdigit() else "〇一二三四五六七八九".index(number)
            if count != len(bedrooms):
                return None
            resolved.update(bedrooms)
        else:
            return None
    return resolved


def room_check(text, options, selected):
    detail = selected["detail"]
    names = {n for wall in detail["walls"] for n in wall["rooms"]}
    paths = room_paths(detail)
    entry = next(iter(paths))
    if m := re.fullmatch(r"入户(?:先到|进入|直达)(.+)", text):
        if m[1] in names:
            return entry == m[1], f"外门连接{entry}"
    if m := re.fullmatch(r"只允许经过(.+?)去其他房间", text):
        allowed = resolve_names(m[1],names)
        if allowed:
            reached = room_paths(detail,allowed)
            # The refinement is a tree. Do not infer exclusive access for cyclic plans.
            if sum(o["kind"]=="door" for o in detail["openings"]) != len(names):
                return None
            via = {n for path in paths.values() for n in path[1:-1]}
            return (set(reached) == names and via <= allowed,
                    "入户后各房间路径 · " + "、".join(" → ".join(p) for p in reached.values() if len(p)>1))
    if m := re.fullmatch(r"(.+?)(?:不能|不得)作为(?:其他房间的)?必经通道", text):
        banned = resolve_names(m[1],names)
        if m[1]=="卧室":
            banned = {n for n in names if n.endswith(("卧室","主卧","次卧"))}
        if banned and entry not in banned:
            reached = room_paths(detail,names-banned)
            return set(reached)==names, f"禁止经{'、'.join(sorted(banned))}中转，可达 {len(reached)}/{len(names)} 个分区"
    if m := re.fullmatch(r"(.+?)(?:都|均)?(?:要有|有|需有)外窗",text):
        windows = {o["target"] for o in detail["openings"] if o["kind"]=="window"
                   and len(detail["walls"][o["wall"]]["rooms"])==1}
        required = resolve_names(m[1],names)
        if required:
            return required <= windows, "外窗所在分区 · " + "、".join(sorted(windows))
    if re.fullmatch(r"优先减少(?:从)?入口到最远房间经过的门数",text):
        return minimum(options,selected,lambda r:max(len(p)-1 for p in room_paths(r["detail"]).values()),
                       "最远过门数（不含入户门）","道")


def minimum(options, selected, metric, label, unit):
    values = [metric(row) for row in options]
    readings = "、".join(f"{row['name']} {value:.9g} {unit}" for row,value in zip(options,values))
    return metric(selected) <= min(values)+1e-8, f"{label} · {readings}。选用{selected['name']}"


def equipment_check(text, options, selected):
    if re.fullmatch(r"优先缩短各条检修路线的总距离",text):
        return minimum(options,selected,lambda r:r["total"]/1000,"各路线合计","m")
    match = re.fullmatch(r"优先缩短(?:入口)?到(.+?)(?:检修区中心)?的(?:路线|距离)", text)
    if match:
        return device_minimum(match[1], options, selected)


def device_minimum(name, options, selected):
    def distance(row):
        return next(d["distance"] for d in row["devices"] if d["name"] == name) / 1000

    if all(sum(d["name"] == name for d in row["devices"]) == 1 for row in options):
        return minimum(options, selected, distance, name+"单程", "m")


def plate_check(text, options, selected):
    if re.fullmatch(r"(?:同材料下)?优先(?:减轻重量|减重)",text):
        return minimum(options,selected,lambda r:r["volume"],"同材料下的理想剩余体积","cm³")
    if re.fullmatch(r"优先缩短窗口总周长",text):
        return minimum(options,selected,lambda r:r["windowPerimeter"],"窗口总周长","mm")
    if re.fullmatch(r"(?:再)?保持各案窗口中心和数量不变",text):
        def centers(windows):
            return sorted((round(w["x"]+w["width"]/2,6),round(w["y"]+w["height"]/2,6)) for w in windows)
        return (all(centers(r["before"]["windows"])==centers(r["windows"]) for r in options),
                "逐案比较调整前后的窗口中心与数量 · " +
                "、".join(f"{r['name']} {len(r['windows'])} 个" for r in options))


def replay(domain, report, request, base):
    """Recompute scores from the proposals. Ignore recommendation, prose and cached scores."""
    rows = [r for r in report["candidates"] if not r["errors"]]
    index, = [i for i,row in enumerate(rows) if row["token"]==report["selected"]]
    if domain=="layoutComparison":
        batch = layouts.compare([r["layout"] for r in rows],request,report["refinement"])
        check = room_check
    elif domain=="equipmentComparison":
        proposals = [dict(name=r["name"], placements=[
            dict(name=d["name"],x=d["body"][0],y=d["body"][1],face=d["face"]) for d in r["devices"]])
            for r in rows]
        batch = equipment.compare(report["site"],proposals)
        check = equipment_check
    else:
        proposals = [dict(name=r["name"],windows=r["before"]["windows"]) for r in rows]
        batch = plates.compare(report["interface"],proposals,report["optimization"])
        check = plate_check
    options = batch["candidates"]
    if not batch["ready"] or any(r["errors"] for r in options):
        raise ValueError("候选方案缺少可复核的几何差异")
    selected = options[index]
    if domain=="layoutComparison":
        bound = rooms.rule(dict(**batch,selected=selected["token"]),base["frame"])["expected"]
    elif domain=="equipmentComparison":
        devices = selected["devices"]
        bound = dict(base,site=batch["site"],faces=[d["face"] for d in devices],
                     distances=[d["distance"] for d in devices])
    else:
        bound = dict(base,interface=batch["interface"],windows=selected["windows"])
    if bound != base:
        raise ValueError("选案与绘图依据不一致")
    return options,selected,check


def verify_decision(expected, facts):
    from cad_relations import evaluate_relation
    record = expected["decision"]
    ok, detail = evaluate_relation(record["relation"], facts)
    if not ok:
        return False, detail
    if "bodies" in record:
        frame = record["relation"]["expected"]["frame"]
        for i,box in enumerate(record["bodies"]):
            points = facts[f"unit{i}"]["vertices"]
            axes = list(zip(*points))
            measured = [(func(axes[j])-frame["origin"][j])/frame["scale"]
                        for func in (min,max) for j in (0,1)]
            if any(abs(x-y)>1e-6 for x,y in zip(measured,box)):
                return False, f"设备 unit{i} 与选案位置不同"
    return True, record["summary"] + "。选案图元已核对"


def proposed_check(proposal, domain, options, selected):
    attr, target = proposal
    if attr == "compare" and domain in ("equipmentComparison", "layoutComparison"):
        return len(options) == target, f"要求 {target} 种方案，重新计算得到 {len(options)} 种有效布局"
    if attr == "entry" and domain == "layoutComparison":
        detail = selected["detail"]
        if target in {name for wall in detail["walls"] for name in wall["rooms"]}:
            entry = next(iter(room_paths(detail)))
            return entry == target, f"外门连接{entry}"
    if attr == "route" and domain == "equipmentComparison":
        return device_minimum(target, options, selected)


def bind_decisions(plan, *, proposals=None):
    contract = plan.get("requestContract") or {}
    requests = contract.get("requests",[])
    if (plan.get("revisionBase") or contract.get("inheritedMissing") or len(requests)!=1
            or len(requests[0]["turns"])!=1):
        return []
    request = requests[0]
    domains = [key for key in DOMAINS if plan.get(key)]
    if len(domains)!=1:
        return []
    domain = domains[0]
    report = plan[domain]
    relations = [r for r in plan["requirements"] if r["kind"]==DOMAINS[domain]]
    if len(relations)!=1 or (domain=="plateComparison" and not report.get("optimization")):
        return []
    relation = relations[0]
    try:
        options,selected,check = replay(domain,report,request,relation["expected"])
    except (KeyError,TypeError,ValueError,IndexError):
        # Incomplete historical comparisons cannot prove a decision.
        return []
    rules = []
    facts = compiled_geometry(plan["calls"],plan["callOutputs"])
    for row in (r for group in unconditional_groups(request) for r in group):
        if row.get("withdrawnBy") or row.get("needsReview") or row.get("withdraws"):
            continue
        text = row["text"]
        if proposals is not None:
            if row["id"] not in proposals:
                continue
            outcome = proposed_check(proposals[row["id"]], domain, options, selected)
        else:
            outcome = check(text,options,selected)
        if (proposals is None and domain!="plateComparison" and re.fullmatch(r"比较(?:两|2)种不同(?:布局|布置)",text)
                and len(options)==2):
            outcome = True, "已重新计算两种不同的有效布局 · " + "、".join(r["name"] for r in options)
        if outcome is None:
            continue
        passed,summary = outcome
        if not passed:
            raise ValueError(f"选案不满足原文「{text}」。{summary}")
        record = dict(relation=relation,summary=summary)
        if domain=="equipmentComparison":
            record["bodies"] = [d["body"] for d in selected["devices"]]
        expected = dict(clause=row["id"],ids=relation["expected"]["ids"],decision=record)
        ok,detail = verify_decision(expected,facts)
        if not ok:
            raise ValueError(detail)
        rules.append(dict(id="decision:"+row["id"],kind=KIND,source=text,severity="error",expected=expected))
    return rules
