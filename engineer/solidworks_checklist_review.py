"""Evidence-bound model review of a saved design checklist."""

import asyncio
import json
import logging
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_models import REQUEST_MODEL
from agent_react import TEXT_STREAM, ability, run_react
from solidworks_acceptance_probes import MeasurementProbe
from solidworks_measurement_engine import model_scope

logger = logging.getLogger(__name__)
PROMPT = (Path(__file__).parent / "skills/solidworks-acceptance/references/verdict.md").read_text(encoding="utf8")


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requirement: str
    status: Literal["passed", "failed", "missing"]
    readings: list[str]
    reason: str = Field(min_length=1, max_length=600)


class Decisions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[Verdict]


class Page(BaseModel):
    model: str
    offset: int = Field(default=0, ge=0)
    role: str = ""


def scope(row, inventory):
    if row["frame"] == "motion":
        return tuple(k for k, v in inventory.items() if v.get("track"))
    if row["frame"] == "assembly":
        return tuple(inventory)
    parts = {k: v for k, v in inventory.items() if not v["document"].lower().endswith(".sldasm")}
    return tuple(model_scope({"target": row["target"], "op": "design", "sections": ["geometry"]}, parts))


def result(row, decision, shown, actuals, inventory, conditions=()):
    evidence = []
    if decision:
        ids = list(dict.fromkeys(decision.readings))
        if all(k in shown and k in actuals and actuals[k]["model"] in scope(row, inventory) for k in ids):
            evidence = [actuals[k] for k in ids]
            if decision.status == "missing":
                return {
                    **row,
                    "status": "missing",
                    "passed": None,
                    "reasonCode": "unresolved",
                    "detail": decision.reason,
                    "evidence": evidence,
                }
    if not evidence or (
        row["frame"] == "assembly" and not any(e["document"].lower().endswith(".sldasm") for e in evidence)
    ):
        return {
            **row,
            "status": "missing",
            "passed": None,
            "reasonCode": "evidence",
            "detail": "未取得唯一判定或可追溯的对应成品读数。",
        }
    passed = decision.status == "passed"
    if row["frame"] == "motion":
        if re.search(
            "干涉|碰撞|间隙|限位|受力|载荷|连续无|clearance|interference|collision|limit",
            row["parameter"] + row["specification"],
            re.I,
        ):
            return {**row, "status": "missing", "passed": None, "detail": "轨迹不能证明此项，需专项测量。"}
        if passed and re.search(
            "随动|从动|传动比|联动|同步|导程|齿比|follower|ratio", row["parameter"] + row["specification"], re.I
        ):
            if not any(
                sum(e["role"] == "poses" and e["model"] == model for e in evidence) >= 2
                for model in {e["model"] for e in evidence}
            ):
                return {**row, "status": "missing", "passed": None, "detail": "缺少同一工况下多实例的位姿证据。"}
        if passed and any(inventory[e["model"]]["incomplete"] for e in evidence):
            return {**row, "status": "missing", "passed": None, "detail": "工况采样未完成，不能确认完整行程。"}
    first = evidence[0]
    warnings = list(
        dict.fromkeys(str(error)[:250] for fact in evidence for error in inventory[fact["model"]]["errors"])
    )
    if warnings:
        row = {**row, "inspectionErrors": warnings}
    if passed and any(
        inventory[e["model"]].get("incomplete")
        and (
            e["role"] in {"face", "edge", "body", "assembly", "mates"}
            or e["kind"] in {"平面几何", "原生尺寸"}
            or e["unit"] == "count"
            or e.get("entity")
        )
        for e in evidence
    ):
        return {
            **row,
            "status": "missing",
            "passed": None,
            "reasonCode": "incomplete",
            "detail": "相关几何或尺寸清单被截断，需核对完整范围。",
            "evidence": evidence,
        }
    # Only check an unqualified, direct, same-unit scalar. Composite reasoning stays with the reviewer.
    scalar = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(mm|kg|deg|mm³)", row["specification"])
    if (
        scalar
        and len(evidence) == 1
        and not conditions
        and first["unit"] == scalar[2]
        and type(first["actual"]) in (int, float)
        and not re.search("至少|至多|最大|最小|上限|下限|偏差|公差", row["parameter"])
        and passed != math.isclose(float(scalar[1]), first["actual"], rel_tol=1e-9, abs_tol=1e-8)
    ):
        return {
            **row,
            "status": "missing",
            "passed": None,
            "reasonCode": "conflict",
            "detail": "模型判定与同单位直接读数矛盾，请核对测量对象及依据。",
            "evidence": evidence,
        }
    actual = first["actual"] if len(evidence) == 1 else "、".join(e["id"] for e in evidence)
    return {
        **row,
        "passed": passed,
        "status": decision.status,
        "detail": decision.reason,
        "actual": actual,
        "unit": first["unit"] if len(evidence) == 1 else "",
        "evidence": evidence,
    }


async def review(rows, conditions, inventory, actuals, profile, collect, progress, log):
    groups = defaultdict(list)
    for key, row in rows.items():
        groups[scope(row, inventory), row["frame"]].append(key)
    reports = {}
    limit = asyncio.Semaphore(3)
    measuring = asyncio.Lock()

    async def batch(models, frame, keys, retry=False):
        shown = set()
        calls = []
        directory = {
            k: {
                field: inventory[k].get(field)
                for field in ("document", "part", "targets", "configuration", "incomplete", "errors")
            }
            for k in models
        }

        def page(model, offset=0, size=80, role=""):
            if model not in models or offset < 0:
                return {"error": "模型或偏移量不在本批范围内"}
            readings = inventory[model]["readings"]
            if role:
                readings = [r for r in readings if r.get("role") == role]
            selected = readings[offset : offset + size]
            shown.update(r["id"] for r in selected)
            return {"model": model, "offset": offset, "total": len(readings), "readings": selected}

        async def read_measurements(model, offset=0, role=""):
            return page(model, offset, role=role)

        async def measure_saved_model(**kwargs):
            probe = MeasurementProbe.model_validate(kwargs)
            if probe.model not in models or not probe.requirements or not set(probe.requirements) <= set(keys):
                return {"error": "只允许补测本批已保存模型及需求"}
            async with measuring:
                start = len(inventory[probe.model]["readings"])
                calls.append(probe.model_dump())
                if not await collect([probe]):
                    return {"error": "没有新增读数，请查阅已有数据或标记缺证"}
                return page(probe.model, start)

        for k in models:
            directory[k]["roles"] = sorted({r["role"] for r in inventory[k]["readings"] if r.get("role")})
        main = [k for k in models if frame != "assembly" or inventory[k]["document"].lower().endswith(".sldasm")]
        initial = [page(k, size=4 if frame == "motion" else max(4, 120 // max(1, len(main)))) for k in main]
        query = {
            "requirements": [
                {f: rows[k][f] for f in ("id", "target", "frame", "parameter", "specification", "original")
                 if f in rows[k]} for k in keys
            ],
            "conditions": conditions,
            "models": directory,
            "inventory": initial,
            "schema": Decisions.model_json_schema(),
        }
        query["schema"]["$defs"]["Verdict"]["properties"]["requirement"]["enum"] = keys
        if retry:
            query["correction"] = "上次漏答或重复，请覆盖本批每个 ID。缺证也必须返回 missing。"
        by_id = defaultdict(list)
        answered = False
        token = REQUEST_MODEL.set(profile or REQUEST_MODEL.get())
        stream = TEXT_STREAM.set(None)
        try:
            if models:
                prompt = PROMPT + "\noriginal 为该参数的原文依据。"
                tools = [
                    ability(
                        read_measurements, "按 model、offset 和可选 role 分页查阅实测。", Page, strict_input=True
                    )
                ]
                if frame == "motion":
                    prompt = (
                        Path(__file__).parent / "skills/solidworks-acceptance/references/motion-verdict.md"
                    ).read_text(encoding="utf8")
                else:
                    tools.append(
                        ability(
                            measure_saved_model,
                            "只读补测成品几何并返回新证据。",
                            MeasurementProbe,
                            strict_input=True,
                        )
                    )
                async with limit:
                    raw = await run_react(
                        json.dumps(query, ensure_ascii=False, separators=(",", ":")),
                        prompt,
                        *tools,
                        max_iterations=6,
                        output_schema=query["schema"],
                    )
                    for decision in Decisions.model_validate_json(raw).decisions:
                        by_id[decision.requirement].append(decision)
                    answered = True
        except Exception as exc:
            logger.warning("Checklist inspection interrupted: %s", type(exc).__name__, exc_info=True)
            calls.append({"error": type(exc).__name__})
        finally:
            REQUEST_MODEL.reset(token)
            TEXT_STREAM.reset(stream)
        pending = []
        for key in keys:
            if answered and len(by_id[key]) != 1 and not retry:
                pending.append(key)
                continue
            decision = by_id[key][0] if len(by_id[key]) == 1 else None
            reports[key] = result(rows[key], decision, shown, actuals, inventory, conditions)
            if answered and decision is None:
                reason = "重复返回判定" if by_id[key] else "未返回判定"
                reports[key].update(
                    reasonCode="decision_coverage", detail=f"验收模型重试后仍{reason}，请复核已采集的读数。"
                )
            if calls and "error" in calls[-1]:
                reports[key]["detail"] = f"验收模型未完成本批判定（{calls[-1]['error']}），实测记录已保留。"
        log.append(
            {
                "requirements": keys,
                "retry": retry,
                "probes": calls,
                "decisions": [d.model_dump() for decisions in by_id.values() for d in decisions],
            }
        )
        progress(reports)
        if pending:
            await asyncio.gather(
                *(batch(models, frame, pending[i : i + 8], True) for i in range(0, len(pending), 8))
            )

    await asyncio.gather(
        *(
            batch(models, frame, keys[i : i + 24])
            for (models, frame), keys in groups.items()
            for i in range(0, len(keys), 24)
        )
    )
    return reports
