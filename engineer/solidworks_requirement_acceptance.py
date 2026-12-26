"""Check the required parameters against readings of the finished SolidWorks files."""

import asyncio
import json
import logging
from collections import defaultdict
import math
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, ConfigDict
from starlette.exceptions import HTTPException

from agent_activity import activity, activity_unit
from agent_models import REQUEST_MODEL
from agent_react import TEXT_STREAM, run_react
from solidworks_measurement_engine import COMPONENT_RULES, automatic, compile_rule, evaluate, measured_acceptance, model_scope
from engineering_tasks import digest
from solidworks_acceptance_probes import (
    MeasurementProbe, bore_counts, central_bore_rays, plane_readings, ray_readings, supplemental_requests, topology_readings,
)
from solidworks_tools import inspect_saved_models, check_inventory_version
from solidworks_checklist_review import review as review_checklist
from solidworks_delivery_evidence import (bind_features, full_sections, inventory_request, motion_interface_parts, native_cache,
                                          part_targets, required_sections)
from solidworks_assembly_acceptance import (OccurrenceIndex, bind_assembly, check_component_group, check_component_origin,
                                           check_component_types, check_interface, end_face_binding)
from solidworks_requirement_plan import complete_comparison, complete_comparisons, is_condition, split_conditions
from solidworks_motion import inspect_motion
from solidworks_inspection_skills import describe_checks, diagnostic_prompt, guidance, requires_pose

logger = logging.getLogger(__name__)
_UNMATCHED = "未取得与该参数唯一对应的模型读数。"

_GEOMETRY = {
    "solid_body_count": ("实体数量", "count"),
    "component_count": ("装配实例数量", "count"),
    "mate_count": ("装配配合数量", "count"),
    "feature_count": ("建模特征数量", "count"),
    "volume_mm3": ("模型体积", "mm³"),
}


def _readings(raw, radial_result=None, *, rays=(), model_geometry=None):
    readings = []

    def add(label, value, unit="", kind="模型几何", role=None, **metadata):
        if value is not None and value != "":
            readings.append({"label": label, "actual": value, "unit": unit, "kind": kind, "role": role, **metadata})

    geometry = raw.get("geometry") or {}
    if radial_result:
        geometry = {**geometry, "bounding_box_mm": {"size": radial_result.get("boundingBoxMm")},
                    "solid_body_count": radial_result.get("bodies"), "volume_mm3": radial_result.get("volumeMm3")}
        profile = radial_result.get("measuredProfile") or []
        size = radial_result.get("boundingBoxMm")
        if size and len(size) == 3:
            add("圆形零件厚度", size[2], "mm")
        if profile:
            outer, *holes = profile
            add("圆形零件外径", outer["radius"] * 2, "mm", role="diameter")
            central = [row for row in holes if math.hypot(row["x"], row["y"]) < 0.001]
            pattern = [row for row in holes if row not in central]
            if len(central) == 1:
                add("中心通孔直径", central[0]["radius"] * 2, "mm", role="diameter")
            add("安装孔数量", len(pattern), "count")
            for label, values in (
                ("安装孔直径", [row["radius"] * 2 for row in pattern]),
                ("安装孔节圆直径", [math.hypot(row["x"], row["y"]) * 2 for row in pattern]),
            ):
                if values and max(values) - min(values) <= 1e-9:
                    add(label, max(values), "mm", role="diameter")

    bounds = geometry.get("bounding_box_mm") or {}
    size = bounds.get("size") or []
    for axis, value in zip("XYZ", size):
        add(f"整模 {axis} 向包围盒尺寸", value, "mm", role=f"bbox_{axis}")
    for field, label in (("min", "最小"), ("max", "最大")):
        for axis, value in zip("XYZ", bounds.get(field) or ()):
            add(f"整模 {axis} 向{label}坐标", value, "mm", role="envelope_limit")
    for key, (label, unit) in _GEOMETRY.items():
        add(label, geometry.get(key), unit, role=key)
    mass = raw.get("mass") or {}
    if geometry.get("volume_mm3") is None:
        add("质量属性体积", (mass.get("volume") or {}).get("value"), "mm³", role="volume_mm3")
    add("模型质量", (mass.get("mass") or {}).get("value"), "kg", role="mass")
    add("装配干涉数量", (raw.get("interference") or geometry.get("interference") or {}).get("interference_count"), "interference", role="interference")
    for row in raw.get("dimensions") or ():
        name = row.get("full_name")
        if name:
            add(name, row.get("value_mm"), "mm", "原生尺寸")
            add(name, row.get("value_deg"), "deg", "原生尺寸")
    material = (raw.get("material") or {}).get("material")
    add("实际应用的材料", material, kind="模型材料", role="material")
    topology = raw.get("topology") or {}
    if topology.get("body_report"):
        # Derived bore metrics require only cylindrical walls and circular rims.
        topology = {**topology, **{key: {**topology[key], key: [item for item in topology[key].get(key, ())
                    if item.get(field) == value]} for key, field, value in
                    (("faces", "type", "cylinder"), ("edges", "curve", "circle")) if topology.get(key)}}
    topology_readings(topology, add)
    plane_readings(raw.get("planes") or {}, add)
    single_body = model_geometry and model_geometry.get("solid_body_count") == 1
    faces = (topology.get("faces") or {}).get("faces", ()) if single_body else ()
    slots = ray_readings(raw.get("rays") or (), rays, add, hole_faces=faces)
    if single_body:
        bore_counts(topology, model_geometry.get("bounding_box_mm") or {}, add, slots)
    return readings


def unavailable_acceptance(parameters, detail):
    return [{**row, "passed": None, "status": "missing", "detail": detail}
            for row in parameters if not is_condition(row)]


def acceptance_state(row):
    if row.get("status"):
        return row["status"]
    if row.get("passed") is True:
        return "passed"
    return "failed" if row.get("passed") is False and row.get("actual") is not None and not row.get("detail") else "missing"


class Calculation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: str | int
    operation: Literal["read", "sum", "difference", "distance", "ratio", "product", "half", "double",
                       "min", "max", "span", "plane_angle", "interval", "midpoint", "relation"]
    readings: list[str] = Field(min_length=1)


class Gap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: str | int
    reason: str = Field(min_length=1, max_length=400)


class OrderCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    part: str = Field(min_length=1)
    axis: Literal["X", "Y", "Z"]
    labels: list[str] = Field(min_length=2, max_length=40)
    quote: str = Field(min_length=1, max_length=400)


class Review(Gap):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    quantity: Literal["length", "angle"] | None = None
    action: Literal["explain", "accept", "rebind", "measure_end_face"] = Field(
        default="explain", description="能确认符合要求时用 accept 并在 reason 中说明依据，直接改判通过。")
    order: OrderCorrection | None = None


async def _ask_inspector(query, instructions, profile):
    token = REQUEST_MODEL.set(profile or REQUEST_MODEL.get())
    stream = TEXT_STREAM.set(None)
    try:
        raw = await run_react(json.dumps(query, ensure_ascii=False, separators=(",", ":")), instructions, max_iterations=1)
    finally:
        TEXT_STREAM.reset(stream)
        REQUEST_MODEL.reset(token)
    raw = raw.strip()
    if raw.startswith("\x60\x60\x60"):
        raw = raw.split("\n", 1)[-1].rsplit("\x60\x60\x60", 1)[0].strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("诊断结果必须是 JSON 对象")
    return data


def _apply_review(row, checked, action):
    fields = ("status", "passed", "reasonCode", "detail", "actual", "unit", "measurement", "evidence",
              "instancesChecked", "inspectionErrors", "reviewError")
    before = {k: row[k] for k in fields if k in row}
    row.update(checked, reviewCorrection={"action": action, "before": before})
    for key in ("detail", "reasonCode", "reviewError", "inspectionErrors"):
        row.pop(key, None)


def _recheck_binding(row, index, actuals, action):
    rule = row.get("rule") or {}
    op = rule.get("op")
    if action == "measure_end_face":
        binding = end_face_binding(row, index)
        if not binding or row["status"] != "missing" or rule.get("interface"):
            return False
        scope = [key for key, model in index.models.items()
                 if model is index.assembly or model.get("part") == binding["left"]["part"]]
        candidate = {**row, "rule": {**rule, "interface": binding, "models": scope}}
        checked = check_interface(candidate, binding, actuals, index.models)
    elif op in {"component_origin", "component_group_count"}:
        check = check_component_origin if op == "component_origin" else check_component_group
        checked = check(row, index.models, index.jobs, index=index)
    else:
        return False
    if checked["passed"] is None:
        return False
    _apply_review(row, checked, action)
    return True


async def review_exceptions(report, models, conditions, profile, on_progress, *, occurrences=None, actuals=None):
    """A final review includes mismatches and rows blocked before the geometry diagnosis."""
    pending = {str(row.get("id") or f"row-{index}"): row for index, row in enumerate(report)
               if row.get("status") in {"failed", "missing"} and not row.get("criteria")}
    if not pending:
        return
    if on_progress:
        on_progress(f"验收智能体正在复核 {len(pending)} 项异常", list(report))
    instances = [{"name": i["name"], "part": i["part"], "document": Path(i["file_path"]).name,
                  "configuration": i.get("configuration"), "suppressed": i.get("suppressed"),
                  "transform": i.get("transform")} for m in models.values() for i in m.get("instances", ())]
    fields = ("parameter", "target", "group", "observation", "frame", "specification", "quote", "source", "comparison", "actual",
              "unit", "measurement", "status", "reasonCode", "detail", "inspectionErrors", "instancesChecked")
    actions = {}
    assembly = {}
    if occurrences:
        assembly = {"basis": occurrences.basis, "orders": occurrences.orders,
                    "parts": [{k: job.get(k) for k in ("id", "filename", "targets", "instance_groups")}
                              for job in occurrences.jobs.values()]}
    for start in range(0, len(pending), 20):
        keys = list(pending)[start:start + 20]
        items = []
        for key in keys:
            item = pending[key]
            items.append({"id": key, **{k: item[k] for k in fields if k in item}, "rule": item.get("rule"),
                          "evidence": (item.get("evidence") or [])[:8]})
        query = {"reviewItems": items, "conditions": list(conditions), "instances": instances, "assembly": assembly,
                 "reviewSchema": Review.model_json_schema()}
        try:
            data = await _ask_inspector(query, guidance("review"), profile)
            for raw in data.get("reviews", []):
                try:
                    review = Review.model_validate(raw)
                except ValidationError:
                    continue
                key = str(review.requirement)
                if key not in keys or pending[key].get("agentReview"):
                    continue
                row = pending[key]
                row["agentReview"] = review.reason
                if review.action == "accept":
                    _apply_review(row, {"status": "passed", "passed": True}, review.action)
                    continue
                if occurrences and review.action != "explain":
                    if review.order and not occurrences.propose(review.order.model_dump()):
                        row["reviewError"] = "实例排序提议缺少可核验的方向依据，保留原判定。"
                    else:
                        actions[key] = review.action
                    continue
                # An agent can identify the quantity. Only a unique, cited unit can enable comparison.
                if (review.quantity and row.get("reasonCode") == "comparison" and row["status"] == "missing"
                        and type(row.get("actual")) in (int, float) and row.get("source")
                        and row.get("unit") in {"mm", "deg"} and not (row.get("comparison") or {}).get("unit")
                        and (row.get("rule") or {}).get("op") == "scalar"):
                    enriched = complete_comparison(row, conditions, quantity=review.quantity)
                    if enriched is not row:
                        enriched["rule"] = {**row["rule"], **compile_rule(enriched)}
                        checked = measured_acceptance(enriched, {"actual": row["actual"], "unit": row["unit"]})
                        if checked["passed"] is not None:
                            row.update(checked)
                            row.pop("detail", None)
                            row.pop("reasonCode", None)
        except Exception as exc:
            logger.warning("SolidWorks exception review unavailable: %s", type(exc).__name__)
        for key in keys:
            if not pending[key].get("agentReview"):
                pending[key]["reviewError"] = "智能体未返回有效复核意见，保留原判定。"
    # Resolve all affected axes together after validating the complete set of proposals.
    if actions:
        for key, row in pending.items():
            action = actions.get(key)
            if (not action and "rebind" in actions.values() and row.get("reasonCode") == "assembly_scope"
                    and (row.get("rule") or {}).get("op") in {"component_origin", "component_group_count"}):
                action = "rebind"
            if action and not _recheck_binding(row, occurrences, actuals or {}, action) and key in actions:
                row["reviewError"] = "复核提议未能唯一绑定有效证据，保留原判定。"


def diagnostic_inventory(model, parameters):
    # The ledger retains all measurements. Avoid repeating labels and unrelated per-arc data in context.
    names = " ".join(row["parameter"] for row in parameters.values())
    arc_detail = re.search(r"相位|起始角|齿厚|齿宽角|半角|圆弧|方位角|齿廓|偏转角", names)
    readings = []
    for fact in model["readings"]:
        role = fact.get("role")
        if role in {"arc_phase", "arc_half_width"} and not arc_detail:
            continue
        item = {k: v for k, v in fact.items() if k not in {"gaps", "ringFaces"}}
        if fact.get("wall") or role in {"normal", "ray_hits"}:
            item.pop("label", None)
        readings.append(item)
    return {**{k: v for k, v in model.items() if k not in {"path", "instances"}}, "readings": readings,
            "locators": {k: v for k, v in model.get("locators", {}).items() if k in parameters}}


async def diagnose(parameters, inventory, profile, rejected, budget, *, conditions=()):
    schemas = {"calculations": Calculation, "probes": MeasurementProbe, "missing": Gap}
    scope = {key for row in parameters.values() for key in model_scope(row["rule"], inventory)}
    query = {"parameters": list(parameters.values()), "conditions": list(conditions),
             "inventory": [diagnostic_inventory(m, parameters) for k, m in inventory.items() if k in scope],
             "rejected": {k: v for k, v in rejected.items() if k in parameters or k in schemas}, "remainingQueries": budget,
             "itemSchemas": {k: schema.model_json_schema() for k, schema in schemas.items()}}
    data = await _ask_inspector(query, diagnostic_prompt(parameters), profile)
    plans, probes, issues = defaultdict(list), [], {}
    for field, schema in schemas.items():
        entries = data.get(field, [])
        if not isinstance(entries, list):
            issues["schema"] = f"{field} 必须是数组"
            continue
        for entry in entries:
            try:
                action = schema.model_validate(entry)
            except ValidationError as exc:
                key = str(entry.get("requirement", field)) if isinstance(entry, dict) else field
                issues[key] = str(exc.errors(include_input=False, include_url=False)[0])[:300]
                continue
            if field == "probes":
                allowed = [k for k in action.requirements if k in parameters
                           and action.model in model_scope(parameters[k]["rule"], inventory)]
                if allowed:
                    probes.append(action.model_copy(update={"requirements": allowed}))
                else:
                    for key in action.requirements:
                        if key in parameters:
                            issues[key] = "查询目标与未决参数作用域不一致"
            elif action.requirement not in parameters:
                issues[str(action.requirement)] = "未知参数编号"
            elif field == "missing":
                issues[action.requirement] = action.reason
            else:
                plans[action.requirement].append((action.operation, action.readings))
    return plans, probes, issues


async def accept_required_parameters(parameters, files, service, tool, *, inventory_folder,
                                     profile=None, radial_result=None, radial_path=None, aliases=None,
                                     parameter_readings=None, conditions=(), stage_evidence=(), evidence_path=None, on_progress=None,
                                     part_snapshots=None, native_checks=(), manifest=None, deterministic_only=False,
                                     motion_runs=None, on_static_complete=None, quick=False):
    studies = ((manifest or {}).get("assembly") or {}).get("motions", ()) if not deterministic_only else ()
    motion_ids = {c["requirement"] for study in studies for c in study.get("checks", ())}
    motion_runs = [] if motion_runs is None else motion_runs
    checklist = any(row.get("checklist") for row in parameters)
    if not checklist:
        parameters, conditions = split_conditions(parameters, conditions)
    if not parameters and not studies:
        return []
    if not checklist:
        parameters = complete_comparisons(parameters, conditions)
    with activity_unit("SolidWorks 参数验收"), activity("step", "批量读取模型并比对必要参数"):
        report = unavailable_acceptance(parameters, _UNMATCHED)
        remaining, positions = {}, {}
        for index, row in enumerate(parameters):
            if checklist:
                remaining[row["id"]] = row
                positions[row["id"]] = index
                continue
            if ((reason := (manifest or {}).get("staticDeferred", {}).get(row.get("id")))
                    and (row.get("rule") or {}).get("op") not in COMPONENT_RULES):
                report[index].update(status="missing", passed=None, reasonCode="static_deferred", detail=reason)
            elif reason := (manifest or {}).get("motionDeferred", {}).get(row.get("id")):
                report[index].update(status="missing", passed=None, reasonCode="motion_deferred", detail=reason)
            elif row.get("id") in motion_ids:
                report[index].update(status="pending", detail="等待独立姿态实测。")
            elif requires_pose(row):
                report[index].update(reasonCode="motion_state", detail="当前验收未取得指定姿态或运动约束的独立证据。")
            elif reading := (parameter_readings or {}).get(row.get("id")):
                report[index] = measured_acceptance(row, reading)
            elif not row.get("directMeasurement"):
                requirement = row.get("id") or len(remaining) + 1
                rule = row.get("rule") or compile_rule(row, parameters)
                # Older tasks may have a scalar rule without any geometry probes.
                if rule.get("op") == "scalar" and not rule.get("measurementType"):
                    updated = compile_rule(row, parameters)
                    if updated.get("measurementType") and updated["op"] == "scalar":
                        rule = {**rule, "measurementType": updated["measurementType"], "axis": updated["axis"],
                                "sections": list(dict.fromkeys([*rule.get("sections", []), *updated["sections"]]))}
                remaining[requirement] = {**row, "id": requirement, "rule": rule, "evidence_kind": rule["role"]}
                positions[requirement] = index
            else:
                report[index].update(reasonCode="section", detail="指定截面未取得完整的成品测量。")
        def progress(stage, active=()):
            if not on_progress:
                return
            rows = list(report)
            for key in remaining:
                index = positions[key]
                rows[index] = {**parameters[index], "status": "checking" if key in active else "pending"}
            on_progress(stage, rows)


        async def finish(models, batches=0, turns=0, diagnosis=()):
            if not checklist and not models and not deterministic_only and not quick:
                await review_exceptions(report, models, conditions, profile, on_progress)
            trace = describe_checks(report)
            logger.info("SolidWorks inspection checks=%s diagnosis_turns=%s unresolved=%s", len(trace), turns,
                        [(r["requirement"], r["reasonCode"]) for r in trace if r["status"] == "missing"])
            if evidence_path:
                payload = {"version": 1, "motion": motion_runs, "checks": trace, "diagnosis": diagnosis, "models": models,
                           "batches": batches, "diagnosticTurns": turns, "conditions": list(conditions),
                           "rules": [{"id": r.get("id"), "rule": r.get("rule")} for r in report]}
                try:
                    await asyncio.to_thread(evidence_path.write_text, json.dumps(payload, ensure_ascii=False), encoding="utf8")
                except OSError:
                    logger.warning("Cannot persist inspection evidence", exc_info=True)
            return report

        if not remaining and not studies:
            return await finish({})
        progress("正在批量读取模型与原生尺寸", remaining)
        native_paths = list(dict.fromkeys(Path(path).resolve() for path in files
                                         if Path(path).suffix.casefold() in {".sldprt", ".sldasm"}))
        part_snapshots = part_snapshots or {}
        manifest = manifest or {}
        jobs = {job["id"]: job for job in manifest.get("parts", ())}
        assembly_basis = (manifest.get("assembly") or {}).get("requirements", "")
        interfaces = {b["requirement"]: b for b in (manifest.get("assembly") or {}).get("interfaces", ())}
        selected_motion = studies and manifest.get("selectedAssembly") and not remaining
        interface_parts = motion_interface_parts(manifest["assembly"]) if selected_motion else set()
        targets, inventory, actuals, previous, seen = {}, {}, {}, {}, {}
        models, requests, readings = {}, [], []
        for path in native_paths:
            try:
                checksum = await asyncio.to_thread(digest, path)
            except OSError:
                continue
            key = str(path)
            model = str(len(models) + 1)
            models[key] = model
            old = part_snapshots.get(key)
            part = (aliases or {}).get(key) or (old or {}).get("id")
            names = part_targets(jobs[part]) if part in jobs else (old or {}).get("targets", [])
            inventory[model] = {"model": model, "document": path.name, "path": key, "part": part,
                                "targets": names, "snapshot": checksum, "locators": {}, "readings": [], "errors": []}

        dependencies = [{"path": m["path"], "digest": m["snapshot"]} for m in inventory.values()
                        if m["part"] or (checklist and m["document"].lower().endswith(".sldprt"))]
        for key, model in models.items():
            entry = inventory[model]
            assembly = key.lower().endswith(".sldasm")
            if checklist:
                sections = full_sections(assembly)
            else:
                rules = [r["rule"] for r in remaining.values() if model in model_scope(r["rule"], inventory)]
                sections = required_sections(rules, assembly)
            reference = {"path": key, "digest": entry["snapshot"]}
            if assembly and dependencies:
                reference["dependencies"] = dependencies
            old = part_snapshots.get(key)
            geometry_needed = quick and not assembly and any(rule["sections"] for rule in rules)
            request = inventory_request(reference, sections, full_part=(checklist and not assembly) or bool(entry["part"]) or geometry_needed,
                                        components=bool(assembly and (jobs or checklist)), complete=checklist)
            if assembly and (checklist or any(i["operation"] == "axial_fixed" for i in interfaces.values())):
                request["extra_queries"]["mates", None] = ("list_mates", {}, (), None)
            targets[model] = request
            if (old and old["digest"] == entry["snapshot"] and not old["raw"].get("error")
                    and (deterministic_only or (not old["raw"].get("errors") and set(sections) <= set(old["sections"])))):
                readings.append(old["raw"])
                entry["source"] = "part_snapshot"
                continue
            if selected_motion and entry["part"] in jobs and entry["part"] not in interface_parts:
                # Keep the model in the assembly dependency list and final version checks.
                entry["source"] = "assembly_reference"
                continue
            cache = native_cache(reference, native_checks)
            if cache:
                request["cache"] = cache
                entry["nativeSections"] = [section for section, _ in cache]
            requests.append(request)
            entry["source"] = "remeasured" if old else "saved_copy"
        try:
            if requests:
                readings.extend(await inspect_saved_models(requests, service, tool, inventory_folder=inventory_folder))
        except (HTTPException, OSError, TimeoutError, EOFError) as exc:
            logger.info("SolidWorks acceptance could not complete batch inspection: %s", type(exc).__name__)
        if radial_path and not any(Path(row["model_path"]) == radial_path for row in readings):
            readings.append({"model_path": str(radial_path)})

        if checklist:
            for raw in readings:
                topology = raw.get("topology") or {}
                faces = topology.get("faces") or {}
                if faces and "planes" not in raw:
                    raw["planes"] = {"faces": [f for f in faces.get("faces", ()) if f.get("type") == "plane"],
                                     "truncated": faces.get("truncated", False)}
        geometry_by_path = {row["model_path"]: row.get("geometry") for row in readings}
        for raw in readings:
            path = raw["model_path"]
            if path not in models:
                continue
            model = models[path]
            entry = inventory[model]
            reference = targets[model]["reference"]
            locators, changes = bind_features(reference, raw, stage_evidence, part_snapshots.get(path))
            entry.update(locators=locators, rebindings=changes)
            if checklist:
                entry["raw"] = raw
            if studies:
                entry["box"] = (raw.get("geometry") or {}).get("bounding_box_mm")
            if raw.get("topology") or raw.get("planes"):
                previous[path] = {"topology": dict(raw.get("topology") or {}), "batch": [], "rays": [],
                                  **({"planes": raw["planes"]} if raw.get("planes") else {})}
            if jobs and path.lower().endswith(".sldasm"):
                instances, error = bind_assembly(raw, reference, inventory, manifest)
                entry["instances"] = instances
                if checklist and error:
                    entry["incomplete"] = True
                entry["mates"] = (raw.get("mates") or {}).get("mates") or []
                if error:
                    entry["errors"].append(error)
                elif selected_motion:
                    for part in inventory.values():
                        if part.get("source") == "assembly_reference":
                            configs = {i.get("configuration") for i in instances if i["part"] == part["part"]}
                            if len(configs) == 1:
                                part["configuration"] = configs.pop()

        for key, row in remaining.items():
            if checklist:
                continue
            rule = row["rule"]
            if (key not in interfaces and jobs and row.get("frame") == "assembly" and rule["op"] == "position"
                    and rule.get("axis") and re.search("台肩|轴肩", row["parameter"])):
                owners = [v["part"] for v in inventory.values() if v["part"] and key in v["locators"]
                          and row.get("target") in v.get("targets", ())]
                if len(owners) == 1:
                    interfaces[key] = {"operation": "plane_position", "requirement": key,
                                       "left": {"part": owners[0], "selector": "plane_shoulder", "axis": rule["axis"]}}
            if key in interfaces:
                binding = interfaces[key]
                owners = {binding[side]["part"] for side in ("left", "right") if binding.get(side)}
                scope = [m for m, v in inventory.items() if v["part"] in owners or v["document"].lower().endswith(".sldasm")]
                row["rule"] = {**rule, "interface": binding, "models": scope}
            elif jobs:
                linked = [m for m, v in inventory.items() if key in v["locators"]]
                if row.get("frame") == "assembly" or rule["op"] in {"component_count", "mate_count", "interference"} or (
                        rule["op"] == "bbox" and len(model_scope(rule, inventory)) > 1):
                    linked = [m for m, v in inventory.items() if v["document"].lower().endswith(".sldasm")]
                if len(linked) == 1 and (row.get("frame") == "assembly" or linked[0] in model_scope(rule, inventory)):
                    row["rule"] = {**rule, "models": linked}

        def register(row, new_readings):
            path = row["model_path"]
            model = models.get(path, "radial")
            entry = inventory.setdefault(model, {"model": model, "document": Path(path).name,
                                                "readings": [], "errors": []})
            configuration = (row.get("identity") or {}).get("model_info", {}).get("configuration")
            if configuration:
                entry["configuration"] = configuration
            if row.get("features"):
                entry["features"] = [{key: f.get(key) for key in ("name", "type")} for f in row["features"]]
            if row.get("error"):
                entry["errors"].append(str(row["error"])[:300])
            entry["errors"].extend(row.get("errors") or [])
            topology = row.get("topology") or {}
            for name, section in (("faces", topology.get("faces")), ("edges", topology.get("edges")),
                                  ("planes", row.get("planes"))):
                if section and section.get("truncated"):
                    entry["incomplete"] = True
                    entry["errors"].append({"section": name, "error": "几何返回被截断"})
            if row.get("planes") and not row["planes"].get("truncated"):
                entry["completePlanes"] = True
            if topology.get("faces") and topology.get("edges"):
                entry["completeTopology"] = not entry.get("incomplete")
            if row.get("counts", {}).get("dimensions", 0) > len(row.get("dimensions") or []):
                entry["incomplete"] = True
                entry["errors"].append({"section": "dimensions", "error": "尺寸清单未完整返回"})
            if checklist:
                for field, label in (("assembly", "装配实例"), ("mates", "配合")):
                    section = row.get(field) or {}
                    for i, data in enumerate(section.get("instances" if field == "assembly" else "mates") or []):
                        new_readings.append({"label": f"{label} {i+1}", "actual": data, "unit": "",
                                             "kind": label, "role": field})
                if row.get("features"):
                    new_readings.append({"label": "特征清单", "actual": entry["features"], "unit": "",
                                         "kind": "模型特征", "role": "features"})
                for field, label, records in (
                    ("body", "实体", (topology.get("body_report") or {}).get("bodies")),
                    ("face", "面", (topology.get("faces") or {}).get("faces")),
                    ("edge", "边", (topology.get("edges") or {}).get("edges")),
                ):
                    for i, data in enumerate(records or []):
                        new_readings.append({"label": f"{label} {data.get('id', i+1)}", "actual": data,
                                             "unit": "", "kind": "模型几何", "role": field})
            for reading in new_readings:
                signature = (model, reading["label"], reading["unit"], reading["role"], str(reading["actual"]))
                if signature in seen:
                    # Adjacent rims can arrive in a later query. Enrich the original ID in place.
                    if reading.get("rimBounds"):
                        old = seen[signature]
                        old.update(reading)
                        actuals[old["id"]].update({k: v for k, v in reading.items() if k != "label"})
                    continue
                key = f"{model}.{len(entry['readings']) + 1}"
                entry["readings"].append({"id": key, **reading})
                seen[signature] = entry["readings"][-1]
                actuals[key] = {**reading, "id": key, "model": model, "document": entry["document"],
                                "snapshot": entry.get("snapshot"), "configuration": entry.get("configuration"), "measurement": reading["label"]}
                actuals[key].pop("label")

        for row in readings:
            register(row, _readings(row, radial_result if Path(row["model_path"]) == radial_path else None,
                                    model_geometry=row.get("geometry")))
        if not inventory and not studies:
            for key in remaining:
                report[positions[key]].update(reasonCode="file", detail="未取得可校验的成品文件。")
            return await finish({})

        occurrences = None if checklist else OccurrenceIndex(inventory, jobs, assembly_basis, parameters)

        def record(key, result):
            old = report[positions[key]]
            if result["passed"] is None and old.get("actual") is not None and "actual" not in result:
                result = {**old, "detail": result["detail"], "reasonCode": result["reasonCode"]}
            report[positions[key]] = result
            if result["passed"] is not None:
                remaining.pop(key, None)

        def defer(key, row):
            if key in interfaces or row["rule"]["op"] in COMPONENT_RULES or not jobs:
                return None
            name = row["parameter"] + row["specification"]
            if re.search("直径间隙|径向间隙|孔轴间隙|配合间隙", name) or (
                    row.get("frame") == "assembly" and row["rule"]["op"] not in {
                        "component_count", "mate_count", "interference", "bbox", "mass", "volume_mm3"}):
                return "缺少装配测项的实例与几何绑定。"
            return None

        def resolve():
            # Independent checks have no feature IDs supplied by a builder. Never select on nominal values.
            if quick:
                for model in inventory.values():
                    walls = [f for f in model["readings"] if f.get("wall")]
                    for key, row in remaining.items():
                        if not model.get("completeTopology") or key in model["locators"]:
                            continue
                        name = row.get("group") or row["parameter"]
                        candidates = {f.get("feature") for f in walls if "孔" not in name or f["wall"] == "hole"}
                        if name in candidates:
                            model["locators"][key] = [name]
                        elif len(candidates) == 1 and all(candidates) and "孔" in name:
                            model["locators"][key] = list(candidates)
                        elif name in {"外径", "外圆直径"}:
                            bosses = [f for f in walls if f["wall"] == "boss"]
                            if len(bosses) == 1 and bosses[0].get("feature"):
                                model["locators"][key] = [bosses[0]["feature"]]
            for key, row in list(remaining.items()):
                if detail := defer(key, row):
                    report[positions[key]].update(reasonCode="assembly_scope", detail=detail)
                elif row["rule"]["op"] == "component_type_count":
                    record(key, check_component_types(row, inventory))
                elif row["rule"]["op"] == "component_group_count":
                    record(key, check_component_group(row, inventory, jobs, index=occurrences))
                elif row["rule"]["op"] == "component_origin":
                    record(key, check_component_origin(row, inventory, jobs, index=occurrences))
                elif key in interfaces:
                    record(key, check_interface(row, interfaces[key], actuals, inventory))
                elif result := automatic(row, actuals, inventory):
                    record(key, result)

        batches = 0
        max_batches = min(8, 3 + len(remaining) // 12)
        attempted = set()
        turns = 0
        diagnosis_log = []

        async def collect(probes):
            nonlocal batches
            if batches >= max_batches:
                return False
            follow_up = []
            for req, batch in supplemental_requests(probes, remaining, targets, previous=previous):
                req["extra_queries"]["identity", None] = ("get_model_info", {}, (), None)
                signature = (req["reference"]["path"], tuple(req["sections"]), str(req["extra_queries"]))
                if signature not in attempted:
                    attempted.add(signature)
                    follow_up.append((req, batch))
            if not follow_up:
                return False
            batches += 1
            size = len(actuals)
            prior_features = {key: entry.get("features") for key, entry in inventory.items()}
            progress(f"正在补测成品几何 · 第 {batches} 批", {key for p in probes for key in p.requirements})
            rays_by_path = {req["reference"]["path"]: batch for req, batch in follow_up}
            with activity("step", "只读采集成品几何证据"):
                supplement = await inspect_saved_models([req for req, _ in follow_up], service, tool,
                                                        inventory_folder=inventory_folder)
            for row in supplement:
                path = row["model_path"]
                current = (row.get("identity") or {}).get("model_info", {}).get("configuration")
                entry = inventory[models[path]]
                if current != entry.get("configuration"):
                    entry["errors"].append("成品配置变化或无法核实，本批已忽略。")
                    continue
                if checklist:
                    entry.setdefault("supplements", []).append(row)
                cached = previous.setdefault(path, {"topology": {}, "batch": [], "rays": []})
                cached["topology"].update(row.get("topology") or {})
                for section in ("features", "planes"):
                    if section in row:
                        cached[section] = row[section]
                requested = {ray["node"]: ray for ray in rays_by_path[path]}
                for result in row.get("rays") or ():
                    if result.get("status") == "success" and result.get("node") in requested:
                        cached["batch"].append(requested.pop(result["node"]))
                        cached["rays"].append(result)
                if requested:
                    row.setdefault("errors", []).append({"section": "rays", "error": "射线无有效返回",
                                                         "nodes": list(requested)})
                register({**row, "topology": cached["topology"]},
                         _readings(cached, rays=cached["batch"], model_geometry=geometry_by_path.get(path)))
            if not checklist:
                resolve()
            progress("正在核对成品读数")
            logger.info("SolidWorks inspection batch=%s new=%s unresolved=%s", batches, len(actuals)-size, len(remaining))
            return len(actuals) > size or any(entry.get("features") != prior_features.get(key)
                                              for key, entry in inventory.items())

        def actionable_key(key):
            return (key not in interfaces and remaining[key]["rule"]["op"] not in COMPONENT_RULES
                    and report[positions[key]].get("reasonCode") not in {"comparison", "assembly_scope"})

        def planned_probes():
            for model in targets:
                if not inventory[model]["document"].lower().endswith(".sldprt"):
                    continue
                rules = {k: r["rule"] for k, r in remaining.items() if actionable_key(k) and r["rule"]["sections"]
                         and model in model_scope(r["rule"], inventory)}
                sections = sorted({s for rule in rules.values() for s in rule["sections"]})
                if sections:
                    yield MeasurementProbe(model=model, requirements=list(rules), sections=sections)

        def axial_probes():
            for model in targets:
                ids = [k for k, row in remaining.items() if actionable_key(k) and row["rule"]["op"] in {"count", "through", "radial_extension", "slot_side"}
                       and model in model_scope(row["rule"], inventory)]
                if not ids:
                    continue
                rays = central_bore_rays(inventory[model], ids)
                for fact in inventory[model]["readings"]:
                    if fact.get("wall") != "hole" or not fact.get("rimBounds"):
                        continue
                    i = fact["axisIndex"]
                    origin = list(fact["axisPoint"])
                    origin[i] = fact["rimBounds"][0] - 0.001
                    if not any(r["direction"][i] == 1 and all(r["origin"][j] == origin[j]
                               for j in range(3) if j != i) and r["origin"][i] <= origin[i] for r in rays):
                        rays.append({"origin": origin, "direction": [int(j == i) for j in range(3)]})
                for start in range(0, len(rays), 24):
                    yield MeasurementProbe(model=model, requirements=ids, rays=rays[start:start+24])

        if checklist:
            if not deterministic_only and not quick:
                def reviewed(updates):
                    for key, decision in updates.items():
                        report[positions[key]] = decision
                    if on_progress:
                        on_progress(f"模型验收 · {len(updates)}/{len(parameters)}", list(report))

                progress("正在按需求清单批量验收成品", remaining)
                await review_checklist(remaining, conditions, inventory, actuals, profile, collect, reviewed, diagnosis_log)
                for model, request in targets.items():
                    try:
                        await asyncio.to_thread(check_inventory_version, request["reference"])
                    except (HTTPException, OSError):
                        inventory[model]["errors"].append("验收期间文件或引用版本变化。")
                        for i, item in enumerate(report):
                            if any(f["model"] == model for f in item.get("evidence", ())):
                                report[i] = {**parameters[i], "status": "missing", "passed": None,
                                             "reasonCode": "version", "detail": "验收期间模型版本发生变化。"}
            return await finish(inventory, batches, len(diagnosis_log), diagnosis_log)

        try:
            resolve()
            if remaining and not deterministic_only:
                if initial := list(planned_probes()):
                    await collect(initial)
                for axial in axial_probes():
                    if not await collect([axial]):
                        break
            rejected = {}
            while remaining and turns < 3 and not deterministic_only and not quick:
                for key in remaining:
                    item = report[positions[key]]
                    if item.get("reasonCode"):
                        rejected[key] = item["detail"]
                actionable = {k: row for k, row in remaining.items()
                              if actionable_key(k)
                              and any(inventory[m]["readings"] for m in model_scope(row["rule"], inventory))}
                if not actionable:
                    break
                turns += 1
                progress(f"正在诊断 {len(actionable)} 个未决测项", actionable)
                with activity("step", f"诊断 {len(actionable)} 个未决测项"):
                    plans, probes, issues = await diagnose(actionable, inventory, profile, rejected, max_batches-batches,
                                                           conditions=conditions)
                diagnosis_log.append({"turn": turns, "requirements": list(actionable), "plans": dict(plans),
                                      "probes": [p.model_dump() for p in probes], "issues": issues})
                for key, groups in plans.items():
                    if key in issues or str(key) in issues or "calculations" in issues or "schema" in issues:
                        continue
                    record(key, evaluate(remaining[key], groups, actuals, inventory))
                for key in remaining:
                    item = report[positions[key]]
                    reason = issues.get(key) or issues.get(str(key)) or issues.get("schema") or issues.get("calculations")
                    if reason and not item.get("reasonCode"):
                        item.update(reasonCode="diagnosis", detail=reason)
                    elif not item.get("reasonCode") and not any(key in p.requirements for p in probes):
                        item.update(reasonCode="omitted", detail="未取得诊断动作，请补充合法的读数选择或查询。")
                if not remaining:
                    break
                if probes and await collect(probes):
                    rejected = issues
                    continue
                # Rephrased missing reasons are not evidence. Only retry a malformed response once.
                if turns == 1 and ("schema" in issues or "calculations" in issues):
                    rejected = issues
                    continue
                break
        except (HTTPException, OSError, TimeoutError, EOFError, ValueError) as exc:
            logger.warning("SolidWorks evidence diagnosis stopped: %s", type(exc).__name__)
            for key in remaining:
                item = report[positions[key]]
                if not item.get("reasonCode"):
                    item.update(reasonCode="diagnosis_error", detail=f"验收诊断中断（{type(exc).__name__}）。")
        for key, row in remaining.items():
            item = report[positions[key]]
            item["rule"] = row["rule"]
            errors = [str(error)[:240] for model in model_scope(row["rule"], inventory)
                      for error in inventory[model]["errors"]]
            if errors:
                item["inspectionErrors"] = errors[:6]
            if not item.get("reasonCode"):
                item.update(reasonCode="inspection" if errors else "unresolved",
                            detail=errors[0] if errors else "未能唯一定位测量对象或确认完整范围。")
        if studies:
            # Motion operates on its own inspection copies, after the static evidence has been resolved.
            if on_static_complete:
                await on_static_complete([
                    {**r, "status": "missing", "passed": None, "detail": "尚未取得运动实测结果。"}
                    if r.get("id") in motion_ids else r for r in report
                ])
            if on_progress:
                on_progress("3D 总装已交付，正在核对运动初态", list(report))
            try:
                compiled = [{**r, "rule": r.get("rule") or compile_rule(r, parameters)}
                            for r in parameters if (r.get("id") in motion_ids or r.get("id") in interfaces)
                            and not r.get("criteria")]
                for i, row in enumerate(report):
                    if row.get("id") in motion_ids:
                        report[i] = {**row, "status": "checking"}

                def motion_progress(stage):
                    if on_progress:
                        on_progress(stage, list(report))

                updates, summaries = await inspect_motion(
                    manifest, inventory, targets, actuals, compiled, service, tool, inventory_folder,
                    motion_runs, motion_progress)
                reason = "缺少有效运动读数。"
            except Exception as exc:
                logger.warning("Motion inspection stopped after static delivery", exc_info=True)
                reason = "运动验收中断，静态结果已保留。" + str(getattr(exc, "detail", exc))[:220]
                for run in motion_runs:
                    if run.get("status") == "checking":
                        run.update(status="missing", error=reason)
                updates, summaries = {}, [{"parameter":"机构运动检查", "specification":"按计划逐姿态实测", "frame":"motion",
                                          "status":"missing","passed":None,
                                          "reasonCode":"motion_state","detail":reason}]
            for i, row in enumerate(report):
                if row.get("id") in motion_ids:
                    report[i] = updates.get(row["id"]) or {**row, "status": "missing", "passed": None,
                                                          "reasonCode": "motion_state", "detail": reason}
            report.extend(summaries)
            if on_progress:
                on_progress("正在汇总运动验收结果", list(report))
        if inventory and not deterministic_only and not quick:
            await review_exceptions(report, inventory, conditions, profile, on_progress, occurrences=occurrences,
                                    actuals=actuals)
        # An external edit during diagnosis invalidates dependent conclusions, not unrelated parts.
        for model, request in targets.items():
            try:
                await asyncio.to_thread(check_inventory_version, request["reference"])
            except (HTTPException, OSError):
                inventory[model]["errors"].append("验收期间文件或引用版本变化。")
                if studies:
                    for run in motion_runs:
                        run.update(status="missing", invalidVersion=True, error="验收期间总装或依赖文件变化，运动证据已失效。")
                    for i, item in enumerate(report):
                        if item.get("id") in motion_ids or i >= len(parameters):
                            report[i] = {**item, "status": "missing", "passed": None, "reasonCode": "version",
                                         "detail": "验收期间总装或依赖文件变化，运动证据已失效。"}
                for key, index in positions.items():
                    item = report[index]
                    if any(f.get("model") == model for f in item.get("evidence", ())) or (
                            item.get("rule", {}).get("interface") and model in item["rule"]["models"]):
                        report[index] = {**parameters[index], "passed": None, "status": "missing",
                                         "reasonCode": "version", "detail": "验收期间文件或引用版本变化。"}
        return await finish(inventory, batches, turns, diagnosis_log)
