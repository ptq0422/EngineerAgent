"""Compare user objectives before selection. These diagnostics are never saved-DWG proofs."""
import re

from pydantic import Field

import cad_equipment_concepts as equipment
from cad_request_contract import design_grant, unconditional_groups
from cad_request_decisions import equipment_check, plate_check, proposed_check, room_check
from cad_request_semantics import discover


class EquipmentSearch(equipment.EquipmentBatch):
    explore_swaps: bool = Field(default=False, description=(
        "用户授权自行设计且要求缩短某台设备检修距离时，可用两份初案搜索第三份换位方案。"
        "须提供 device 偏好。指定两案或位置受限时不要开启。"))


def review(report, domain, request):
    if not report["ready"] or len(request["turns"]) != 1:
        return report
    if domain=="layoutComparison" and not report.get("refinement"):
        return report
    if domain=="plateComparison" and not report.get("optimization"):
        return report
    check = {"equipmentComparison": equipment_check, "layoutComparison": room_check,
             "plateComparison": plate_check}[domain]
    options = [r for r in report["candidates"] if not r["errors"]]
    interpretations = {row["id"]: value for row, _, value in discover(request, domain, report)
                       if value[0] in ("entry", "route", "compare")}
    checks = []
    eligible = {r["token"] for r in options}
    for group in unconditional_groups(request):
        for row in group:
            if row.get("needsReview") or row.get("withdrawnBy") or row.get("withdraws"):
                continue
            proposal = interpretations.get(row["id"])
            outcomes = [proposed_check(proposal,domain,options,r) if proposal else
                        check(row["text"],options,r) for r in options]
            if any(value is None for value in outcomes):
                continue
            results = []
            for r,(passed,detail) in zip(options,outcomes):
                if not passed:
                    eligible.discard(r["token"])
                results.append(dict(name=r["name"],token=r["token"],passed=passed,detail=detail))
            checks.append(dict(clause=row["id"],source=row["text"],results=results))
    if checks:
        prior = report.get("recommended")
        winner = next(iter(eligible)) if len(eligible)==1 else prior if prior in eligible else None
        report["requestReview"] = dict(checks=checks,eligible=sorted(eligible), prior=prior,
            guidance="仅比较已核对目标。仍需复核其余原文和保存图形。" if eligible else
                     "没有方案同时满足已核对目标，请调整候选或确认目标取舍。")
        report["recommended"] = winner
        if "assessment" in report and prior != winner:
            report["assessment"] = next(("按原文目标推荐"+r["name"] for r in options if r["token"]==winner),
                                        "原文目标未给出唯一可推荐方案。")
    return report


def search_swaps(report, request):
    """Consider moving the priority device to each other slot. Keep both originals."""
    domain = "equipmentComparison"
    pref = report.get("preference") or {}
    rows = report["candidates"]
    if not report["ready"] or len(rows)!=2 or pref.get("objective")!="device":
        raise ValueError("换位搜索需要两个有效初案和明确的重点设备。")
    groups = list(unconditional_groups(request))
    active = {r["id"] for group in groups for r in group}
    if (len(request["turns"])!=1 or design_grant(request) not in active or
            any(r["kind"] in ("禁止","保持","待确认","撤销") or
                re.search(r"固定|锁定|不动|原位|不可移动|不能移动", r["text"]) for r in request["clauses"])):
        raise ValueError("换位搜索需要独立的自行设计授权且没有保留或禁止条件。")
    target = pref["device"]
    goals = [(row["text"],value) for row,_,value in discover(request,domain,report)]
    if any(k=="compare" and n!=3 for _,(k,n) in goals):
        raise ValueError("换位生成第三案与指定方案数量不符。")
    if (pref["quote"],("route",target)) not in goals:
        raise ValueError("无法独立确认该设备为优先缩短检修路线的对象。")
    site = equipment.Site.model_validate(report["site"])
    index = next(i for i,d in enumerate(site.devices) if d.name==target)
    before = min(r["devices"][index]["distance"] for r in rows)
    options = [dict(name=r["name"],placements=[
        dict(name=d["name"],x=d["body"][0],y=d["body"][1],face=d["face"]) for d in r["devices"]])
        for r in rows]
    best = None
    tried = feasible = 0
    for option in options:
        for i,other in enumerate(option["placements"]):
            if i==index:
                continue
            tried += 1
            moves = [dict(p) for p in option["placements"]]
            moves[index]["name"], moves[i]["name"] = moves[i]["name"], moves[index]["name"]
            devices,errors = equipment.evaluate(site,[equipment.Placement(**p) for p in moves])
            if errors:
                continue
            feasible += 1
            distance = devices[index]["distance"]
            if distance < before and (best is None or distance < best[0]):
                best = distance,option["name"],other["name"],moves
    search = dict(target=target,tried=tried,feasible=feasible,before=before,after=before)
    if best:
        after,source,other,moves = best
        name = next(n for n in ("换位优化","换位优化2","换位优化3") if n not in {r["name"] for r in rows})
        options.append(dict(name=name,placements=moves))
        report = equipment.compare(report["site"],options,pref,request_turns=request["turns"])
        search.update(after=after,source=source,other=other,generated=report["candidates"][-1]["token"])
    report["swapSearch"] = search
    return report
