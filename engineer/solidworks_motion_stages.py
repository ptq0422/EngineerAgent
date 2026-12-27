"""Ordered native motion stages. Checkpoints are private copies, never delivery files."""

import asyncio
from hashlib import sha256
import json
import re
from uuid import uuid4

from starlette.exceptions import HTTPException

from engineering_tasks import digest
from solidworks_graph import result_dependencies
from solidworks_motion import _matches
from solidworks_motion_source import check_motion_instances, require_motion_layout

POSE_BATCH_SIZE = 50
OTHER_BATCH_SIZE = 8


def batch_kind(op):
    args = op["arguments"]
    item = args.get("input_data", args)
    kind = item.get("mate_type", "").strip().lower()
    if kind == "lock":
        return "lock"
    if (kind in {"coincident", "distance"} and item.get("alignment") == "closest"
            and (op.get("description") or "").startswith(
            ("直线导向 ·", "被动移动副 ·", "被动转动副 ·", "被动圆柱副 ·"))
            and all(item.get("entity_" + side) in {"Front Plane", "Top Plane", "Right Plane", "Origin"}
                    and item.get("face_" + side) is None for side in "ab")):
        return "guide"
    return "other"


def phase(op):
    name = op["tool"]
    if name in {"set_component_state", "set_component_states", "suppress_feature"}:
        return "固定与释放"
    if name != "add_mate":
        return None
    args = op["arguments"]
    kind = args.get("input_data", args).get("mate_type", "").strip().lower()
    label = op.get("description") or ""
    if kind == "lock" or label.startswith("刚性组 ·"):
        return "刚性组"
    if kind in {"gear", "screw", "rack_pinion"}:
        return "传动"
    if label.startswith(("被动转动副 ·", "被动移动副 ·", "被动圆柱副 ·")):
        return "被动支承"
    if label.startswith("直线导向 ·") or kind == "limit_distance":
        return "直线导向"
    return "转轴与其他配合"


def signature(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def mate_state(inventory):
    return {name: [row.get("type"), row.get("suppressed"), sorted(row.get("components") or [])]
            for name, row in inventory.items()}


class MotionStages:
    def __init__(self, plan, folder):
        self.ops = plan["operations"]
        self.folder = folder / "motion-stages"
        self.sources = [self.folder]
        for prior in dict.fromkeys(plan.get("motionRetrySources", [])):
            if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", prior):
                self.sources.append(folder.parent / (prior + ".units") / "motion-stages")
        self.pending = {}
        self.restore = None
        mechanism = plan.get("motionMechanism") or {}
        self.initial = plan["motionInputs"]
        self.last = self.initial
        self.drives = {b["operation"]: b for b in plan.get("driveBindings", []) if "operation" in b}
        self.phases = [phase(op) for op in self.ops] + [None]
        for i, op in enumerate(self.ops):
            if self.phases[i] != "转轴与其他配合":
                continue
            args = op["arguments"].get("input_data", op["arguments"])
            pair = (args.get("component_a"), args.get("component_b"))
            for joint in mechanism.get("joints", []):
                if joint["driver"] in pair and joint["reference"] in pair:
                    self.phases[i] = "直线导向" if joint["type"] == "prismatic_joint" else "转轴支承"
                    break
        self.ends = {i + 1: title for i, title in enumerate(self.phases[:-1])
                     if title and title != self.phases[i + 1]}
        self.keys = {}
        key = signature([1, plan["inputCheckpoint"], plan.get("assemblyDependencyDigests"), self.last])
        for i, op in enumerate(self.ops, 1):
            args = op["arguments"]
            if any(result_dependencies(args)) or op["tool"] in {"save_as", "save_file"}:
                break  # Never replay references to earlier documents or runtime results.
            binding = self.drives.get(op["id"], {})
            key = signature([key, op["tool"], args.get("input_data", args),
                             {k: v for k, v in binding.items() if k != "operation"}])
            if i in self.ends:
                self.keys[i] = key

    def checkpoint(self):
        for count, key in reversed(self.keys.items()):
            for folder in self.sources:
                manifest = folder / (key + ".json")
                try:
                    if not manifest.is_file() or manifest.is_symlink() or folder.resolve() != folder.absolute():
                        continue
                    data = json.loads(manifest.read_bytes())
                    if (data["key"] != key or len(data["results"]) != count - 1
                            or not all(isinstance(r, dict) and r.get("status") == "success" for r in data["results"])
                            or not re.fullmatch(r"[a-f0-9]{32}", data["id"])):
                        continue
                    model = folder / (data["id"] + ".SLDASM")
                    if model.is_symlink() or not model.is_file() or digest(model) != data["digest"]:
                        continue
                    if not isinstance(data["mates"], dict) or not isinstance(data["instances"], list):
                        continue
                    check_motion_instances(data["instances"], source=False)
                    require_motion_layout(self.initial, data["instances"], check_pose=False)
                    if any(op["id"] in self.drives and r.get("driveMate") not in data["mates"]
                           for op, r in zip(self.ops[1:], data["results"])):
                        continue
                    self.restore = data
                    return {"path": str(model), "digest": data["digest"]}
                except (ValueError, KeyError, TypeError, OSError, HTTPException):
                    continue

    def resume(self, instances, inventory, results, created, notify):
        data = self.restore
        if (mate_state(inventory) != data["mates"] or
                {r["name"]: r.get("fixed") for r in instances} !=
                {r["name"]: r.get("fixed") for r in data["instances"]}):
            raise HTTPException(409, "恢复副本的配合或固定状态与阶段记录不一致。")
        for op, receipt in zip(self.ops[1:], data["results"]):
            node = op["id"]
            results[node] = receipt
            if node in self.drives:
                created[node] = receipt["driveMate"]
        count = len(data["results"]) + 1
        if notify:
            notify(None, "restored", set(results))
            notify(None, "stage", {"name": self.ends[count], "restored": count - 1})
        self.last = instances
        return count

    def source_pose(self, rows):
        saved = {r["name"]: r["transform"] for r in self.initial}
        return all(_matches(saved[r["name"]], r["transform"]) for r in rows)

    async def batch(self, index, expected, client, tool, catalog, validate):
        """Consume a receipt at its original node, including the first failed node."""
        if index in self.pending:
            return self.pending.pop(index)
        if "add_mates" not in catalog or catalog["add_mates"].get("blocked"):
            return None
        mates = []
        group = batch_kind(self.ops[index])
        limit = OTHER_BATCH_SIZE if group == "other" else POSE_BATCH_SIZE
        for i in range(index, min(index + limit, len(self.ops))):
            op = self.ops[i]
            args = op["arguments"]
            if (self.phases[i] != self.phases[index] or op["tool"] != "add_mate"
                    or op["id"] in self.drives or any(result_dependencies(args))):
                break
            item = args.get("input_data", args)
            kind = item.get("mate_type", "").strip().lower()
            if batch_kind(op) != group or kind in {"limit_distance", "limit_angle"}:
                break
            validate(catalog["add_mate"], args)
            mates.append(item)
        if len(mates) < 2:
            return None
        payload = {"assembly_path": expected, "mates": mates}
        if group == "guide":
            payload["preserve_pose"] = True
        reply = await tool(client, "add_mates", wait_seconds=360, input_data=payload)
        done = reply.get("results")
        if (not isinstance(done, list) or any(not isinstance(r, dict) or r.get("status") != "success" for r in done)
                or not (reply.get("status") == "success" and len(done) == len(mates)
                        or reply.get("status") == "error" and reply.get("failed_index") == len(done) < len(mates))):
            raise HTTPException(502, reply.get("message") or "无法确认批量配合的已写入范围。")
        self.pending.update(enumerate(done, start=index))
        if len(done) < len(mates):
            self.pending[index + len(done)] = {k: v for k, v in reply.items() if k != "results"}
        return self.pending.pop(index)

    async def finish(self, count, expected, invoke, read_inventory, results, inspect_document):
        from solidworks_tools import same_document

        current = await invoke("list_components", {}, document_expected=expected)
        if not same_document(current.get("assembly_path"), expected):
            raise HTTPException(409, "机构阶段结束时活动总装已切换。")
        rows = current.get("instances")
        # Rebuilding a working assembly can set part save flags. Keep disk versions
        # pinned and recheck the delivered assembly from disk in the normal save path.
        check_motion_instances(rows, source=False)
        require_motion_layout(self.last, rows, check_pose=False)
        previous = {r["name"]: r["transform"] for r in self.last}
        moved = any(not _matches(previous[r["name"]], r["transform"]) for r in rows)
        self.last = rows
        if count not in self.keys:
            return moved
        inventory = await read_inventory()
        key = self.keys[count]
        self.folder.mkdir(exist_ok=True)
        if self.folder.resolve() != self.folder.absolute():
            raise HTTPException(409, "机构阶段目录被重定向。")
        token = uuid4().hex
        model = self.folder / (token + ".SLDASM")
        if not same_document(await inspect_document(), expected):
            raise HTTPException(409, "保存机构阶段前活动总装已切换。")
        copy = await invoke("save_as", {"input_data": {"file_path": str(model), "as_copy": True}},
                            document_expected=expected)
        if (not same_document(await inspect_document(), expected)
                or not copy.get("kept_original") or not same_document(copy.get("current_path"), expected)
                or not same_document(copy.get("file_path"), str(model))
                or model.is_symlink() or not model.is_file() or not model.stat().st_size):
            raise HTTPException(502, "未能确认机构阶段副本已独立保存。")
        record = {"id": token, "key": key, "digest": await asyncio.to_thread(digest, model),
                  "instances": rows, "mates": mate_state(inventory),
                  "results": [results[op["id"]] for op in self.ops[1:count]]}
        pending = self.folder / (token + ".tmp")
        pending.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        pending.replace(self.folder / (key + ".json"))
        return moved

