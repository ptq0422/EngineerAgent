"""Take named, model-space measurements for a lofted shell acceptance plan."""

import asyncio
import math
from pathlib import Path

from engineering_tasks import digest
from solidworks_tools import active_document, check_result, checkpoint_copy, same_document
from starlette.exceptions import HTTPException

_NORMAL_OFFSET_MM = 0.2


def shell_rays(plan):
    """One read-only batch for all station, opening and wall probes."""
    z = plan["openingZ"]
    top = plan["probeTop"]
    reach = plan["probeWidth"]
    rays = []

    def ray(name, origin, direction):
        rays.append({"node": name, "origin": origin, "direction": direction})

    for station in plan["stations"]:
        name, y = station["id"], station["probeY"]
        ray(f"{name}.W", [-reach, y, z + 0.05], [1, 0, 0])
        ray(f"{name}.H", [0, y, top], [0, 0, -1])
    for hole in plan["holes"]:
        ray(f'{hole["id"]}.THROUGH', [hole["x"], hole["y"], z - 1], [0, 0, 1])
    for i, (x, y) in enumerate(plan["openingSamples"], 1):
        ray(f"SH.OPEN.{i}", [x, y, z - 1], [0, 0, 1])
    for sample in plan["thicknessSamples"]:
        ray(sample["id"], sample["origin"], sample["direction"])
        if sample["direction"] == [0, 0, -1]:
            x, y, top = sample["origin"]
            for name, dx, dy in (
                ("X+", _NORMAL_OFFSET_MM, 0), ("X-", -_NORMAL_OFFSET_MM, 0),
                ("Y+", 0, _NORMAL_OFFSET_MM), ("Y-", 0, -_NORMAL_OFFSET_MM),
            ):
                ray(f'{sample["id"]}.{name}', [x + dx, y + dy, top], sample["direction"])
    return rays


def evaluate_shell(plan, faces, rays, pre_cut_crowns):
    readings = {}

    def record(key, value, unit, method, *, observations=None):
        readings[key] = {"actual": value, "unit": unit, "measurement": method,
                         **({"observations": observations} if observations is not None else {})}

    def hits(key):
        return rays.get(key)

    by_id = {face["id"]: face for face in faces}
    z = plan["openingZ"]
    for station in plan["stations"]:
        key, y = station["id"], station["probeY"]
        outer = [hit["point_mm"][0] for hit in (hits(f"{key}.W") or ())
                 if by_id.get(hit["id"], {}).get("type") == "freeform"]
        if len(outer) >= 2 and min(outer) < 0 < max(outer):
            record(f"{key}.W", max(outer) - min(outer), "mm", f"Y={y:g} mm 截面外壁间距")
            record(f"{key}.X", (max(outer) + min(outer)) / 2, "mm", f"Y={y:g} mm 截面外壁中点")
        crown = [hit["point_mm"][2] for hit in (hits(f"{key}.H") or ())
                 if by_id.get(hit["id"], {}).get("type") == "freeform"]
        if crown:
            record(f"{key}.H", max(crown) - z, "mm", f"Y={y:g} mm 外冠顶相对开口基准")
        elif key in pre_cut_crowns:
            record(f"{key}.H", pre_cut_crowns[key] - z, "mm", f"Y={y:g} mm 开孔前同次建模外冠顶")

    cylinders = [face for face in faces if face.get("type") == "cylinder"
                 and face.get("role") == "hole" and abs(face["axis"][2]) >= 0.999]
    top_cylinders = [face for face in cylinders if face["box_mm"][2] > z + 0.1]
    used_faces = set()
    for hole in plan["holes"]:
        key = hole["id"]
        # Choose by location only. Read the independent diameter from the selected face.
        candidates = [face for face in top_cylinders if
                      (face["axis_point_mm"][0] - hole["x"]) ** 2 +
                      (face["axis_point_mm"][1] - hole["y"]) ** 2 <= plan["holeSearchRadius"] ** 2]
        if len(candidates) != 1 or candidates[0]["id"] in used_faces:
            continue
        face = candidates[0]
        used_faces.add(face["id"])
        cx, cy, _ = face["axis_point_mm"]
        record(f"{key}.X", cx, "mm", "圆柱孔壁轴心 X")
        record(f"{key}.Y", cy, "mm", "圆柱孔壁轴心 Y")
        record(f"{key}.D", 2 * face["radius_mm"], "mm", "圆柱孔壁直径")
        record(f"{key}.N", 1, "count", "孔位对应的圆柱孔壁数")
        if (through := hits(f"{key}.THROUGH")) is not None:
            record(f"{key}.THROUGH", not through, "", "孔轴批量射线从底部通向顶部")
    if faces:
        top_axes = {(round(face["axis_point_mm"][0], 6), round(face["axis_point_mm"][1], 6))
                    for face in top_cylinders}
        record("C4", len(top_axes), "count", "顶部圆柱孔按轴心去重计数")

    ends = [face["point_mm"][1] for face in faces
            if face.get("type") == "plane" and abs((face.get("normal") or [0, 0, 0])[1]) >= 0.999]
    if ends and min(ends) < max(ends):
        record("C1", max(ends) - min(ends), "mm", "前后端面间距")
    openings = [hits(f"SH.OPEN.{i}") for i in range(1, len(plan["openingSamples"]) + 1)]
    if openings and all(openings):
        first_z = [part[0]["point_mm"][2] for part in openings]
        record("SH.OPEN", min(first_z) > z + 0.1, "", "开口内侧多点向上探测",
               observations=first_z)
        rims = [face["point_mm"][2] for face in faces if face.get("type") == "plane"
                and (face.get("normal") or [0, 0, 0])[2] <= -0.999]
        if rims:
            record("SH.Z", min(rims), "mm", "朝底部的最低平面 Z 坐标")

    samples = []
    for probe in plan["thicknessSamples"]:
        key = probe["id"]
        measured_hits = hits(f"{key}.NORMAL") if probe["direction"] == [0, 0, -1] else hits(key)
        measured_hits = measured_hits or ()
        pairs = [(a, b) for a, b in zip(measured_hits, measured_hits[1:])
                 if a.get("enters") and b.get("exits") and a["id"] != b["id"]]
        if pairs:
            first, second = pairs[-1] if probe.get("last") else pairs[0]
            mm = second["distance_mm"] - first["distance_mm"]
            if mm > 0:
                label = "冠部局部法向（由邻近外表面采样估算）" if probe["direction"] == [0, 0, -1] else probe["label"]
                record(key, mm, "mm", label)
                samples.append(mm)
    if len(samples) == len(plan["thicknessSamples"]) and samples:
        # Retain the worst measured point and every underlying sample.
        worst = max(samples, key=lambda value: abs(value - plan["thickness"]))
        record("C3.SAMPLES", worst, "mm", "冠部及两端壁厚度取样（最大偏差点）", observations=samples)
    ends = ("SH.FRONT", "SH.REAR")
    if all(key in readings for key in ends):
        record("SH.ENDS", True, "", "两侧端壁射线均读到一段材料",
               observations=[readings[key]["actual"] for key in ends])
    return readings


def normal_rays(plan, hits, faces):
    outer_faces = {row["id"] for row in faces if row.get("type") == "freeform"}
    rays = []
    for probe in plan["thicknessSamples"]:
        if probe["direction"] != [0, 0, -1]:
            continue
        name = probe["id"]
        items = [(hits.get(name + suffix) or [None])[0] for suffix in ("", ".X+", ".X-", ".Y+", ".Y-")]
        if any(item is None or not item.get("enters") or item["id"] not in outer_faces for item in items):
            continue
        center, xp, xm, yp, ym = [item["point_mm"] for item in items]
        dx = (xp[2] - xm[2]) / (2 * _NORMAL_OFFSET_MM)
        dy = (yp[2] - ym[2]) / (2 * _NORMAL_OFFSET_MM)
        length = math.sqrt(dx * dx + dy * dy + 1)
        normal = [-dx / length, -dy / length, 1 / length]
        rays.append({"node": f"{name}.NORMAL", "origin": [x + direction for x, direction in zip(center, normal)],
                     "direction": [-direction for direction in normal]})
    return rays


async def inspect_shell_parameters(path, plan, service, tool, folder, *, pre_cut_crowns):
    path = Path(path).resolve()
    checksum = await asyncio.to_thread(digest, path)
    async with service("solidworks") as client:
        async with checkpoint_copy({"path": str(path), "digest": checksum}, folder, client, tool,
                                   read_only=True, close_detached=True) as copy:
            async def query(name, inputs):
                if not same_document(await active_document(client, tool, wait_seconds=10), str(copy)):
                    raise HTTPException(409, "批量测量期间活动文档已切换。")
                reply = check_result(await tool(client, name, wait_seconds=90, input_data=inputs))
                if not same_document(await active_document(client, tool, wait_seconds=10), str(copy)):
                    raise HTTPException(409, "批量测量期间活动文档已切换。")
                return reply

            face_reply = await query("list_faces", {"limit": 250})
            ray_reply = await query("list_ray_hits_batch", {"rays": shell_rays(plan)})
            rays = {row["node"]: row["hits"] for row in ray_reply["rays"] if row.get("status") == "success"}
            if normal_probes := normal_rays(plan, rays, face_reply["faces"]):
                normal_reply = await query("list_ray_hits_batch", {"rays": normal_probes})
                rays.update({row["node"]: row["hits"] for row in normal_reply["rays"] if row.get("status") == "success"})
    if await asyncio.to_thread(digest, path) != checksum:
        raise HTTPException(409, "批量测量期间保存成果已变化。")
    readings = evaluate_shell(plan, face_reply["faces"], rays, pre_cut_crowns)
    return {code: {**row, "document": path.name} for code, row in readings.items()}
