"""Capture native slider tracks on disposable copies of the saved assembly."""

import asyncio
import logging

from solidworks_mechanism_probe import identify
from solidworks_motion import (
    DEG_EPS, MM_EPS, POSE_TIMEOUT, _binding, _drive_pose, _matches, _measure_pose,
    _pose_receipt, _pose_target, _rigid, target_pose,
)
from solidworks_motion_drives import connected_to_reference
from solidworks_motion_plan import MotionStudy
from solidworks_motion_source import check_motion_instances, on_motion_worker
from solidworks_tools import check_inventory_version, check_result, open_inspection_copy, same_document

logger = logging.getLogger(__name__)


def _identity(rows):
    return {i["name"]: (i["part"], i["configuration"]) for i in rows}


def _frame(index, target, rows):
    return {"index": index, "target": target, "reached": True,
            "transforms": {i["name"]: _rigid(i["transform"]) for i in rows}}


async def _sample_frames(client, call, path, binding, before, inventory, goals):
    # Only fall back before sending a solve. Never repeat an uncertain write.
    batch = hasattr(client, "list_tools") and any(
        card.name == "set_component_poses" for card in await client.list_tools(timeout=30)
    )
    if not batch:
        for index, value, goal in goals:
            await _drive_pose(call, path, binding, goal, value)
            yield index, value, goal, await inventory()
        return

    previous = {r["name"]: r["transform"] for r in before}
    for offset in range(0, len(goals), 16):
        chunk = goals[offset:offset+16]
        reply = await call("set_component_poses", assembly_path=str(path), component=binding["driver"],
                           targets=[_pose_target(binding, goal, value) for _, value, goal in chunk])
        initial = reply.get("initial") or {}
        if (not same_document(reply.get("assembly_path"), str(path)) or reply.get("component") != binding["driver"]
                or reply.get("configurations") != {r["name"]: r["configuration"] for r in before}
                or initial.keys() != previous.keys()
                or any(not _matches(_rigid(initial[n]), previous[n]) for n in previous)):
            raise ValueError("批量采样的装配体、驱动件或起始位姿不一致。")
        frames = reply.get("frames")
        if not isinstance(frames, list) or len(frames) > len(chunk):
            raise ValueError("批量采样回读数量异常。")
        for pos, frame in enumerate(frames):
            index, value, goal = chunk[pos]
            receipt = frame["receipt"]
            transforms = frame["transforms"]
            if (frame["index"] != pos or transforms.keys() != previous.keys()
                    or receipt.get("component") != binding["driver"]
                    or not same_document(receipt.get("assembly_path"), str(path))
                    or not _matches(_rigid(receipt["transform"]), _rigid(transforms[binding["driver"]]))):
                raise ValueError("批量采样帧顺序或组件回读不一致。")
            _pose_receipt(path, binding, value, receipt)
            rows = [{**r, "transform": _rigid(transforms[r["name"]])} for r in before]
            previous = transforms
            yield index, value, goal, rows
        if len(frames) != len(chunk) or reply.get("failed_index") is not None:
            raise ValueError(reply.get("failure") or "批量采样未返回完整轨迹。")


async def _trace_side(spec, studies, run, targets, saved, files, reference, folder, service, tool, worker,
                      passive=False):
    # Each side starts from disk. A failed negative move cannot spoil the positive track.
    options = {"solidworks_worker": worker} if worker is not None else {}
    async with service("solidworks", **options) as client:
        async def call(name, **args):
            if name in {"set_component_pose", "set_component_poses"}:
                return check_result(await tool(client, name, input_data=args, wait_seconds=POSE_TIMEOUT))
            return check_result(await tool(client, name, **({"input_data": args} if args else {})))

        async with open_inspection_copy(reference, folder, client, tool, cleanup_options={"wait_seconds": 10}) as path:
            async def inventory(*, initial=False):
                raw = await call("list_components")
                if initial:
                    check_motion_instances(raw.get("instances"))
                rows = identify(raw, path, files)
                if _identity(rows) != _identity(saved):
                    raise ValueError("试动副本中的组件或配置已改变。")
                return rows

            before = await inventory(initial=True)
            origin = {r["name"]: r["transform"] for r in saved}
            if any(not _matches(origin[i["name"]], i["transform"]) for i in before):
                raise ValueError("试动副本与交付初态不一致。")
            native = await call("list_mates")
            if not same_document(native.get("assembly_path"), str(path)):
                raise ValueError("原生配合不属于当前试动副本。")
            binding = {k: run[k] for k in ("driveMates",) if k in run}
            driver, anchor, lead = _binding(spec, before, native["mates"], binding, studies)
            if passive:
                binding["passiveSupports"] = True
            relations = [m.get("components") for m in native["mates"]
                         if m.get("suppressed") is False and not m.get("error")]
            fixed = {row["name"]: row.get("fixed") for row in before}
            if driver.get("fixed") is not False or not connected_to_reference(
                    driver["name"], anchor["name"], fixed, relations):
                raise ValueError("驱动件已固定或没有可用的原生配合。")
            for key in ("driver", "reference", "follower", "strategy"):
                if key in binding:
                    run[key] = binding[key]
            base = previous = driver["transform"]
            actual = spec.initial
            goals = [(i, value, target_pose(spec, base, value, lead)) for i, value in targets]
            async for index, value, goal, rows in _sample_frames(
                    client, call, path, binding, before, inventory, goals):
                previous, actual, reached = _measure_pose(
                    spec, rows, base, driver, anchor, goal, previous, actual
                )
                if not reached or abs(actual - value) > (MM_EPS if spec.kind == "linear" else DEG_EPS):
                    raise ValueError(f"原生求解未到达 {value:g}，已保留连续可动区间。")
                # Only record transforms returned by SolidWorks, including all passive links.
                run["frames"].append({**_frame(index, value, rows), "actual": actual})


async def capture_native_preview(studies, result, folder, service, tool, publish, *, workers=None, preferred=None):
    placement = result["assemblyPlacement"]
    saved = placement["instances"]
    files = [{**part, "part_id": part["id"]} for part in result["parts"]]
    versions = result["componentVersions"]
    reference = {**result["assemblyReference"], "dependencies": [
        {"path": p["path"], "digest": versions[p["id"]]} for p in files
    ]}
    await asyncio.to_thread(check_inventory_version, reference)
    geometry = {}
    for row in saved:
        part = row["part"]
        item = {"snapshot": versions[part], "configuration": row["configuration"]}
        if geometry.setdefault(part, item) != item:
            raise ValueError("同一零件含多个配置，当前无法共用预览网格。")
    runs = []
    for number, raw in enumerate(studies, 1):
        run = {"id": f"motion-{number}", "native": True, "name": raw["name"], "frames": [], "warnings": [],
               "snapshot": reference["digest"], "geometry": geometry,
               "instances": [{k: i[k] for k in ("name", "part", "configuration")} for i in saved]}
        runs.append(run)
        publish(f"读取原生运动 {number}/{len(studies)} · {raw['name']}")
        try:
            spec = MotionStudy.model_validate(raw)
            positions = spec.positions()
            mid = positions.index(round(spec.initial, 9))
            run.update(kind=spec.kind, driverPart=spec.driver, referencePart=spec.reference, initialIndex=mid + 1,
                       axis=spec.axis, direction=spec.direction, total=len(positions),
                       start=spec.start, end=spec.end)
            if placement.get("driveMates") is not None:
                run["driveMates"] = placement["driveMates"].get(run["id"], {})
            run["frames"].append({**_frame(mid + 1, spec.initial, saved), "actual": spec.initial})
            targets = list(enumerate(positions, 1))
            for side in (targets[mid+1:], targets[:mid][::-1]):
                if not side:
                    continue
                try:
                    async def sample(worker):
                        nonlocal preferred
                        preferred = worker
                        await _trace_side(spec, studies, run, side, saved, files, reference, folder, service, tool,
                                          worker, passive=bool(placement.get("passiveJoints")))
                    if workers is None:
                        await sample(None)
                    else:
                        await on_motion_worker(workers, "读取原生运动轨迹", sample, preferred=preferred)
                except Exception as exc:
                    # Cleanup can raise a sharing violation while a cancelled solver
                    # is still releasing the copy. Do not start the next batch.
                    if asyncio.current_task().cancelling():
                        raise asyncio.CancelledError() from exc
                    logger.warning("Native preview stopped for %s", spec.name, exc_info=True)
                    run["warnings"].append(str(getattr(exc, "detail", exc))[:220])
            run["frames"].sort(key=lambda frame: frame["index"])
        except (ValueError, KeyError, TypeError) as exc:
            run["warnings"].append(str(exc)[:220])
    await asyncio.to_thread(check_inventory_version, reference)
    return {"snapshot": reference["digest"], "runs": runs}

async def review_tracks(plan, delivery, publish):
    """Use only solver readbacks, never commanded positions or the nominal initial coordinate."""
    from pathlib import Path
    from solidworks_checklist_review import review

    table = plan["modelRequirements"]
    requirements = {row["id"]: row for row in table["parameters"]}
    reference = {**delivery["assemblyReference"], "dependencies": [
        {"path": p["path"], "digest": delivery["componentVersions"][p["id"]]} for p in delivery["parts"]
    ]}
    inventory, actuals = {}, {}
    for run in delivery["nativePreview"]["runs"]:
        frames = [f for f in run["frames"] if f.get("reached") and "actual" in f]
        initial = next((f for f in frames if f["index"] == run.get("initialIndex")), None)
        if not initial or len(frames) < 2 or run.get("snapshot") != reference["digest"]:
            continue
        key = run["id"]
        readings = []
        unit = "mm" if run["kind"] == "linear" else "deg"
        driver = run.get("driver") or run["driverPart"]
        anchor = run.get("reference") or run["referencePart"]
        label = f"{run['name']} · {driver} 相对 {anchor} · {run['axis']}轴"
        readings_label = f"{label} · 保存初态为第 {frames.index(initial)+1} 个采样点"
        readings.append({"label": readings_label, "role": "drive", "unit": unit, "actual": [
            run["direction"] * (f["actual"] - initial["actual"]) for f in frames]})
        priority = (driver, anchor, run.get("follower"))
        for instance in sorted(run["instances"], key=lambda i: i["name"] not in priority):
            name = instance["name"]
            poses = [f["transforms"][name] for f in frames]
            readings.append({"label": f"{label} · {name} ({instance['part']})", "role": "poses", "unit": "",
                             "actual": [{"origin_mm": [1000*x for x in t[9:12]], "rotation": t[:9]} for t in poses]})
        model = inventory[key] = {"track": True, "document": Path(reference["path"]).name,
                                  "readings": readings, "errors": run["warnings"],
                                  "incomplete": bool(run["warnings"]) or len(frames) != run["total"]}
        for i, item in enumerate(readings):
            item.update(id=f"{key}.{i+1}", kind="原生运动采样")
            actuals[item["id"]] = {**item, "model": key, "document": model["document"],
                                   "snapshot": reference["digest"], "measurement": item["label"]}
    if not inventory:
        return [{**r, "passed": None, "status": "missing", "detail": "未取得可比较的运动采样。"}
                for r in requirements.values()]
    log = []
    reports = await review(requirements, table["conditions"], inventory, actuals, plan.get("repairProfile"),
                           None, lambda rows: publish(f"核对运动采样 · {len(rows)}/{len(requirements)}"), log)
    await asyncio.to_thread(check_inventory_version, reference)
    delivery["nativePreview"]["review"] = log
    return [reports[k] for k in requirements]
