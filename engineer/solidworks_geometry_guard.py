"""Deterministic checks on resolved sketch geometry and part-space measurements."""
import math
from pathlib import Path
import re

from starlette.exceptions import HTTPException

NUMBER = r"(\d+(?:\.\d+)?)"
AXES = "XYZ"
CUTS = {"create_cut_profile", "create_cut_extrude"}


def validate_entities(tool, inputs, path=""):
    """Called both on literal plans and after resolving runtime references."""
    if not isinstance(inputs, dict):
        return
    if tool in {"add_line", "add_centerline", "add_rectangle"}:
        aliases = (("corner1_x", "corner1_y", "corner2_x", "corner2_y") if tool == "add_rectangle"
                   else ("start_x", "start_y", "end_x", "end_y"))
        coords = [inputs.get(k, inputs.get(alias)) for k, alias in zip(("x1", "y1", "x2", "y2"), aliases)]
        if all(isinstance(v, (float, int)) for v in coords):
            x, y, u, v = coords
            if not all(map(math.isfinite, coords)):
                raise HTTPException(422, f"{path}{tool} 坐标必须为有限数。")
            if tool == "add_rectangle":
                if min(abs(x-u), abs(y-v)) < 1e-8:
                    raise HTTPException(422, f"{path}矩形宽度或高度为零，请核对对角点 {coords}。")
            elif math.hypot(x-u, y-v) < 1e-8:
                raise HTTPException(422, f"{path}{tool} 起终点重合，无法创建零长度线段 {coords}。")
    for key in ("sections", "entities"):
        group = inputs.get(key)
        if isinstance(group, list):
            for i, row in enumerate(group):
                if isinstance(row, dict):
                    validate_entities(row.get("tool"), row.get("params", row), f"{path}{key}[{i}].")


def part_contract(job, parameters):
    """Only bind explicit part-local millimetre dimensions. Ignore placement coordinates."""
    boxes, slots = {"size": [], "baseSize": []}, []
    if not parameters and job.get("requirements"):
        parameters = [{"target": job.get("id"), "frame": "part", "parameter": "",
                       "specification": job["requirements"]}]
    targets = {job.get("id"), *job.get("targets", ())}
    if job.get("filename"):
        targets.update((job["filename"], Path(job["filename"]).stem))
    body_count = None
    for row in parameters:
        if row.get("target") not in targets or row.get("frame") != "part":
            continue
        if re.fullmatch(r"(?:实心|独立)?实体(?:数|数量)|solid body count", row.get("parameter", ""), re.I):
            count = re.fullmatch(r"\s*([1-9]\d*)\s*(?:个|个实体)?\s*", str(row.get("specification", "")))
            if count:
                body_count = int(count[1])
        if row.get("criteria"):
            continue
        text = f"{row.get('parameter', '')} {row.get('specification', '')}"
        if re.search(r"英寸|厘米|公分|(?<![a-z])(?:cm|inch|in|m)\b|±|公差|[<>≤≥]|至少|不超过", text, re.I):
            continue
        if re.search(r"外形尺寸|包络尺寸|overall dimensions|外形\s*X\s*=", text, re.I):
            dims = re.findall(r"([XYZ])\s*[=＝:：]\s*" + NUMBER, text, re.I)
            values = {axis.upper(): float(v) for axis, v in dims}
            if len(dims) == len(values) == 3 and min(values.values()) > 0:
                stage = "baseSize" if re.search(r"主体|毛坯|基体|基板", row.get("parameter", "")) else "size"
                boxes[stage].append([values[a] for a in AXES])
        depth = re.search(r"槽深(?:度)?\s*[=：:]?\s*" + NUMBER, text)
        width = re.search(r"槽宽(?:度)?\s*[=：:]?\s*" + NUMBER, text)
        along = re.search(r"沿\s*([XYZ])\s*(?:轴|方向)?\s*贯通", text, re.I)
        if depth:
            slot = {"id": row.get("id"), "depth": float(depth[1])}
            if width and along and not re.search("圆底|圆弧|燕尾|T型|异形|梯形|圆角", text):
                slot.update(width=float(width[1]), axis=AXES.index(along[1].upper()))
                opening = re.search(r"开口面(?:为|朝|向)?\s*([+−-])\s*([XYZ])", text, re.I)
                if opening and AXES.index(opening[2].upper()) != slot["axis"]:
                    slot.update(normal=AXES.index(opening[2].upper()), sign=1 if opening[1] == "+" else -1)
            slots.append(slot)
    contract = {"bodyCount": body_count} if body_count else {}
    for stage, dimensions in boxes.items():
        if dimensions and all(b == dimensions[0] for b in dimensions):
            contract[stage] = dimensions[0]
    if slots:
        contract["slots"] = slots
    return contract


def plan_contract(plan):
    if plan.get("partGeometry"):
        return plan["partGeometry"]
    parameters = (plan.get("modelRequirements") or {}).get("parameters", ())
    targets = {row.get("target") for row in parameters if row.get("frame") == "part"}
    if len(targets) == 1 and sum(op["tool"] == "create_part" for op in plan["operations"]) == 1:
        return part_contract({"id": next(iter(targets))}, parameters)
    return {}


def slot_for(contract, op, operations):
    if op["tool"] not in CUTS:
        return None
    slots = contract.get("slots", [])
    matches = [s for s in slots if s["id"] in (op.get("measurement_ids") or [])]
    if len(matches) == 1:
        return matches[0]
    if not op.get("measurement_ids") and len(slots) == 1 and sum(o["tool"] in CUTS for o in operations) == 1:
        return slots[0]
    return None


def check_cut(op, inputs, slot):
    if op["tool"] not in CUTS:
        return
    feature = inputs.get("feature", inputs)
    if not isinstance(feature, dict):
        return
    condition = str(feature.get("end_condition", "Blind")).lower()
    depth = feature.get("depth")
    # A through cut on the *end* plane of the slot is valid. Its profile sets the depth.
    if condition in {"throughall", "throughallboth"}:
        if re.search(r"盲切|盲孔|盲槽|blind cut", op.get("description") or "", re.I):
            raise HTTPException(422, "盲切与贯穿终止条件冲突，请使用 Blind 并指定切深。")
    elif slot and condition == "blind" and isinstance(depth, (float, int)):
        if not math.isclose(depth, slot["depth"], abs_tol=0.001):
            raise HTTPException(422, f"槽深要求 {slot['depth']} mm，盲切深度为 {depth} mm。")


def check_cut_direction(slot, feature, sketch, before):
    if not slot or "normal" not in slot or len(before) != 1:
        return
    _, box, _ = next(iter(before.values()))
    axis = slot["normal"]
    point = sketch.get("face_point")
    plane = str(sketch.get("plane", "")).casefold().removesuffix(" plane")
    normal = {"front": 2, "xy": 2, "top": 1, "xz": 1, "right": 0, "yz": 0}.get(plane)
    if isinstance(point, list) and len(point) == 3 and all(isinstance(v, (int, float)) for v in point):
        hits = [i for i, x in enumerate(point) if min(abs(x-box[i]), abs(x-box[i+3])) < 0.001]
        normal = hits[0] if len(hits) == 1 else None
    if normal != axis:
        return
    thickness = box[axis+3] - box[axis]
    if slot["depth"] < thickness - 0.001 and str(feature.get("end_condition", "Blind")).lower() in {
            "throughall", "throughallboth"}:
        raise HTTPException(422, f"槽深 {slot['depth']} mm 小于材料厚度 {thickness:g} mm，"
                            "从开口面贯穿会切断槽底。请使用 Blind，或在端面绘制完整槽截面。")


def verify_size(contract, size):
    expected = contract.get("size")
    if expected and (not isinstance(size, (list, tuple)) or len(size) != 3 or not all(
            isinstance(a, (int, float)) and math.isclose(a, b, abs_tol=0.01) for a, b in zip(size, expected))):
        raise HTTPException(409, f"XYZ 包围盒实测 {size}，设计 {expected} mm。请核对基准面和拉伸轴。")


def verify_slot(slot, size, removed):
    if "axis" not in slot or not size:
        return
    area = size[slot["axis"]] * slot["width"]
    if area <= 0 or not math.isclose(removed, area * slot["depth"], abs_tol=0.01, rel_tol=1e-5):
        raise HTTPException(409, f"矩形贯通槽去除体积 {removed:g} mm³，设计 {area * slot['depth']:g} mm³。"
                            "请核对槽宽、槽深及贯通方向。")


def verify_step(contract, op, result, operations):
    change = result.get("measured_change") or {}
    body = result.get("body_verification") or {}
    size = change.get("bounding_box_after_mm")
    if op["tool"] in {"create_extruded_profile", "create_extrusion"} and change.get("solid_body_count_before") == 0:
        # Check the stock at creation. Later bosses may extend beyond that envelope.
        if "baseSize" in contract:
            verify_size({"size": contract["baseSize"]}, size)
        elif "size" in contract and size and len(size) == 3:
            # A smaller first boss can be intentional. A permutation is an axis error.
            if all(math.isclose(a, b, abs_tol=0.01) for a, b in zip(sorted(size), sorted(contract["size"]))):
                verify_size(contract, size)
    if op["tool"] not in CUTS | {"create_hole_group"}:
        return
    old = body.get("before_count", change.get("solid_body_count_before"))
    new = body.get("after_count", change.get("solid_body_count_after"))
    slot = slot_for(contract, op, operations)
    if old == 1 and new is not None and new > 1 and contract.get("bodyCount", 1) < new:
        raise HTTPException(409, f"切除意外将单实体分成 {new} 个实体。检查切深及贯穿方向，"
                            "从开口面加工有限深度的槽请使用 Blind。")
    if slot:
        before = body.get("target_volume_before_mm3", change.get("volume_before_mm3"))
        after = body.get("target_volume_after_mm3", change.get("volume_after_mm3"))
        if not all(isinstance(v, (int, float)) for v in (before, after)):
            raise HTTPException(409, "缺少槽切除前后体积，无法核对切深。")
        stock = change.get("bounding_box_before_mm") or size
        targets = body.get("target_measurements_before") or []
        if len(targets) == 1:
            stock = [hi-lo for lo, hi in zip(targets[0]["min_mm"], targets[0]["max_mm"])]
        if old == 1 and stock and len(stock) == 3 and math.isclose(math.prod(stock), before, abs_tol=0.01):
            verify_slot(slot, stock, before - after)


def verify_snapshot(contract, raw):
    if not contract:
        return
    geometry = raw.get("geometry") or {}
    box = geometry.get("bounding_box_mm") or {}
    size = box.get("size")
    verify_size(contract, size)
    count = contract.get("bodyCount", 1 if contract.get("slots") else None)
    if count and geometry.get("solid_body_count") != count:
        raise HTTPException(409, f"实测实体数 {geometry.get('solid_body_count')}，要求 {count}。请核对切除方向和深度。")
    faces = ((raw.get("topology") or {}).get("faces") or {}).get("faces") or []
    faces = [*faces, *((raw.get("planes") or {}).get("faces") or [])]
    for slot in contract.get("slots", []):
        if "normal" not in slot:
            continue
        n, sign, along = slot["normal"], slot["sign"], slot["axis"]
        width_axis = 3 - n - along
        limits = box.get("max" if sign > 0 else "min")
        if not limits or not size:
            raise HTTPException(409, "缺少实测包围盒，无法核对槽底位置。")
        floor = limits[n] - sign * slot["depth"]
        for face in faces:
            bounds, normal = face.get("box_mm") or [], face.get("normal") or []
            if face.get("type") != "plane" or len(bounds) != 6 or len(normal) != 3:
                continue
            if (abs(normal[n] - sign) < 1e-5 and abs(bounds[n] - floor) < 0.01
                    and abs(bounds[width_axis+3] - bounds[width_axis] - slot["width"]) < 0.01
                    and abs(bounds[along+3] - bounds[along] - size[along]) < 0.01):
                break
        else:
            raise HTTPException(409, f"未测得设计槽底面，要求 {AXES[n]}={floor:g} mm，"
                                f"宽 {slot['width']} mm，沿 {AXES[along]} 贯通。")

