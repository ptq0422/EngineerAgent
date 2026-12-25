"""Capture native slider tracks on disposable copies of the saved assembly."""

import asyncio
import logging

from solidworks_mechanism_probe import identify
from solidworks_motion import (
    DEG_EPS, MM_EPS, _binding, _drive_pose, _matches, _measure_pose, _rigid, target_pose,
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


async def _trace_side(spec, studies, run, targets, saved, files, reference, folder, service, tool, worker,
                      passive=False):
    # Each side starts from disk. A failed negative move cannot spoil the positive track.
    options = {"solidworks_worker": worker} if worker is not None else {}
    async with service("solidworks", **options) as client:
        async def call(name, **args):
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
            for index, value in targets:
                goal = target_pose(spec, base, value, lead)
                await _drive_pose(call, path, binding, goal, value)
                rows = await inventory()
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
            run.update(kind=spec.kind, driverPart=spec.driver, axis=spec.axis, direction=spec.direction, total=len(positions),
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
                    logger.warning("Native preview stopped for %s", spec.name, exc_info=True)
                    run["warnings"].append(str(getattr(exc, "detail", exc))[:220])
            run["frames"].sort(key=lambda frame: frame["index"])
        except (ValueError, KeyError, TypeError) as exc:
            run["warnings"].append(str(exc)[:220])
    await asyncio.to_thread(check_inventory_version, reference)
    return {"snapshot": reference["digest"], "runs": runs}
