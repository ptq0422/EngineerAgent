"""Publish bounded mesh snapshots from the instance building the part or assembly."""

import logging
import math
import struct
import asyncio
import hashlib
import json
import re
import shutil
from pathlib import Path
from time import monotonic, time_ns
from uuid import uuid4

from starlette.exceptions import HTTPException
from engineering_tasks import digest
from solidworks_tools import (CHECKPOINT_FEATURES, SAVE_TOOLS, active_document, check_result, same_document,
                              load_inventory, open_inspection_copy, save_inventory, tool_input_properties, verified_checkpoint_path)

logger = logging.getLogger(__name__)
MAX_LIVE_MESH_BYTES = 16 * 1024 * 1024
SNAPSHOT_INTERVAL = 15
PREVIEW_FEATURE_INTERVAL = 3
MESH_OPERATIONS = (CHECKPOINT_FEATURES - {"create_section_profiles"}) | {
    "create_shell", "create_boundary_surface", "knit_surfaces", "create_base_flange", "add_edge_flange",
    "motion_source", "motion_stage", "insert_components", "insert_component", "set_component_states", "set_component_state",
    "add_mate", "replace_component", "move_copy_body", "split_body", "delete_feature", "suppress_feature", "set_dimension",
}


def live_mesh_path(artifact: Path, part_id: str) -> Path:
    return artifact.with_suffix(".units") / f"{part_id}.preview.stl"


def _has_mesh(path):
    if not path.is_file() or path.is_symlink():
        return False
    size = path.stat().st_size
    if not 84 < size <= MAX_LIVE_MESH_BYTES:
        return False
    with path.open("rb") as mesh:
        header = mesh.read(256)
    triangles = int.from_bytes(header[80:84], "little")
    return (triangles > 0 and size == 84 + triangles * 50
            or header.lstrip().startswith(b"solid") and b"facet" in header)


def _mesh_key(version, configuration):
    return hashlib.sha256((version + "\0" + configuration).encode()).hexdigest()


def _valid_box(box):
    return (isinstance(box, dict) and all(isinstance(box.get(k), list) and len(box[k]) == 3
            and all(isinstance(x, (int, float)) and math.isfinite(x) for x in box[k]) for k in ("min", "size"))
            and min(box["size"]) >= 0 and max(box["size"]) > 0)


def _mesh_scale(path, box):
    # SolidWorks may export only selected faces. Reject partial geometry before sharing it.
    data = path.read_bytes()
    if len(data) == 84 + int.from_bytes(data[80:84], "little") * 50:
        points = (row[i:i+3] for row in struct.iter_unpack("<12x9f2x", memoryview(data)[84:])
                  for i in (0, 3, 6))
    else:
        points = (tuple(map(float, line.split()[1:])) for line in data.splitlines()
                  if line.lstrip().startswith(b"vertex "))
    low, high = [math.inf] * 3, [-math.inf] * 3
    for point in points:
        if len(point) != 3:
            return None
        for i, x in enumerate(point):
            if not math.isfinite(x):
                return None
            if x < low[i]:
                low[i] = x
            if x > high[i]:
                high[i] = x
    return next((k for k in (1, 1000, 25.4, 10) if all(
        abs((b - a) * k - size) <= max(.15, .015 * size)
        for a, b, size in zip(low, high, box["size"]))), None)


def cached_mesh(root, version, configuration):
    folder = root / "part-mesh-v1"
    target = folder / (_mesh_key(version, configuration) + ".stl")
    meta = target.with_suffix(".json")
    try:
        if folder.is_symlink() or meta.is_symlink() or not meta.is_file():
            return None
        data = json.loads(meta.read_bytes())
        if (data["version"] == version and data["configuration"] == configuration
                and _valid_box(data["box"]) and _has_mesh(target) and digest(target) == data["mesh"]):
            return target, data["box"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def cache_part_mesh(root, mesh, version, configuration, box):
    """Bind an immutable part version and configuration to STL and its local millimetre frame."""
    folder = root / "part-mesh-v1"
    try:
        if (not configuration or not version or not _valid_box(box) or folder.is_symlink()
                or not _has_mesh(mesh)):
            return False
        folder.mkdir(exist_ok=True)
        target = folder / (_mesh_key(version, configuration) + ".stl")
        pending = folder / (uuid4().hex + ".stl")
        meta = pending.with_suffix(".json")
        try:
            shutil.copyfile(mesh, pending)
            scale = _mesh_scale(pending, box)
            if scale is None:
                return False
            meta.write_text(json.dumps({"version": version, "configuration": configuration, "mmPerUnit": scale,
                "box": box, "mesh": digest(pending)}, allow_nan=False), encoding="utf8")
            pending.replace(target)
            meta.replace(target.with_suffix(".json"))
            return True
        finally:
            pending.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        logger.debug("Could not cache part mesh", exc_info=True)
        return False


def cache_inspected_mesh(folder, snapshot, preview):
    if not preview or preview.get("tool") not in SAVE_TOOLS or not re.fullmatch(r"[a-zA-Z0-9_-]+", snapshot["id"]):
        return False
    raw = snapshot.get("raw") or {}
    info = (raw.get("identity") or {}).get("model_info") or {}
    box = (raw.get("geometry") or {}).get("bounding_box_mm")
    if not same_document(raw.get("model_path"), snapshot["path"]):
        return False
    if info.get("configuration") and cached_mesh(folder.parent, snapshot["digest"], info["configuration"]):
        return True
    return cache_part_mesh(folder.parent, folder / (snapshot["id"] + ".preview.stl"),
                           snapshot["digest"], info.get("configuration"), box)


def mesh_candidates(root, result):
    # A cheap scheduling hint only. The file endpoint verifies both digests.
    versions = result.get("componentVersions", {})
    folder = root / "part-mesh-v1"
    configs = {item["part"]: item.get("configuration") for item in
               (result.get("assemblyPlacement") or {}).get("instances", [])}
    return [key for key, cfg in configs.items() if cfg and versions.get(key)
            and (folder / (_mesh_key(versions[key], cfg) + ".json")).is_file()]


# One worker owns the stdio context. Only requests that missed both caches queue here.
_mesh_sessions = {}


async def _serve_meshes(key, queue, workers, service):
    failure = RuntimeError("运动网格会话已结束。")
    batch = []
    try:
        async with workers.lease("生成成品运动网格") as worker:
            async with service("solidworks", solidworks_worker=worker) as client:
                cards = await client.list_tools(timeout=30) if hasattr(client, "list_tools") else []
                bulk = any(card.name == "export_part_meshes" for card in cards)
                while True:
                    try:
                        first = await asyncio.wait_for(queue.get(), 2)
                    except TimeoutError:
                        _mesh_sessions.pop(key, None)
                        return
                    batch = [first]
                    if bulk and first[2]:
                        if queue.qsize() < 5:
                            await asyncio.sleep(.06)
                        while len(batch) < 6 and not queue.empty():
                            batch.append(queue.get_nowait())
                    batch = [job for job in batch if not job[1].cancelled()]
                    if not batch:
                        continue
                    rows = [None] * len(batch)
                    if bulk and all(job[2] for job in batch):
                        tool = batch[0][3]
                        response = check_result(await tool(client, "export_part_meshes", wait_seconds=360,
                            input_data={"parts": [job[2] for job in batch]}))
                        rows = response.get("meshes")
                        if not isinstance(rows, list) or len(rows) != len(batch):
                            raise HTTPException(502, "批量导出的网格数量不符。")
                    for (export, reply, request, _), row in zip(batch, rows):
                        try:
                            value = await export(client, row) if request else await export(client)
                        except Exception as exc:
                            if not reply.done():
                                reply.set_exception(exc)
                        else:
                            if not reply.done():
                                reply.set_result(value)
                    batch = []
    except Exception as exc:
        failure = exc
    finally:
        if _mesh_sessions.get(key, (None,))[0] is queue:
            _mesh_sessions.pop(key)
        while not queue.empty():
            batch.append(queue.get_nowait())
        for _, waiting, request, _ in batch:
            if not waiting.done():
                waiting.set_exception(failure)
            if request:
                try:
                    Path(request["output"]).unlink(missing_ok=True)
                except OSError:
                    logger.debug("Could not remove unfinished mesh", exc_info=True)


async def _mesh_request(folder, workers, service, export, request=None, tool=None):
    loop = asyncio.get_running_loop()
    key = (loop, folder)
    if key not in _mesh_sessions:
        queue = asyncio.Queue()
        _mesh_sessions[key] = queue, asyncio.create_task(_serve_meshes(key, queue, workers, service))
    reply = loop.create_future()
    _mesh_sessions[key][0].put_nowait((export, reply, request, tool))
    return await reply


async def finished_mesh(artifact, reference, configuration, workers, service, tool, *, box=None):
    """A motion mesh belongs to saved bytes and a configuration, never to a live feature."""
    folder = artifact.with_suffix(".motion-mesh")
    if folder.is_symlink():
        raise HTTPException(409, "成品网格目录异常。")
    key = _mesh_key(reference["digest"], configuration)
    target = folder / (key + ".stl")
    await asyncio.to_thread(verified_checkpoint_path, reference)

    async def lookup():
        return await asyncio.to_thread(cached_mesh, artifact.parent, reference["digest"], configuration)

    if cached := await lookup():
        return cached
    folder.mkdir(exist_ok=True)
    # Selected assemblies may have no per-part inspection. Measure the local
    # bounds only when exporting that version and configuration for 3D playback.
    mesh_reference = {"path": str(target), "digest": reference["digest"]}
    if not box:
        cached = load_inventory(mesh_reference, folder, "geometry")
        box = cached[0].get("bounding_box_mm") if cached else None
    if box and _has_mesh(target) and await asyncio.to_thread(
            cache_part_mesh, artifact.parent, target, reference["digest"], configuration, box):
        return target, box

    pending = folder / (uuid4().hex + ".stl")
    request = {"path": reference["path"], "digest": reference["digest"],
               "configuration": configuration, "output": str(pending)}

    async def export(client, row):
        nonlocal box
        try:
            if row is not None:
                if (row.get("digest") != reference["digest"] or row.get("configuration") != configuration
                        or not same_document(row.get("output"), str(pending)) or not _valid_box(row.get("box"))):
                    raise HTTPException(409, row.get("error") or "批量导出的网格版本或坐标不一致。")
                box = row["box"]
            elif cached := await lookup():
                return cached
            else:
                async with open_inspection_copy(reference, folder, client, tool,
                                                cleanup_options={"wait_seconds": 10}) as copy:
                    inputs = {"file_path": str(pending)}
                    if hasattr(client, "list_tools"):
                        cards = await client.list_tools(timeout=30)
                        catalog = {c.name: {"schema": c.input_params} for c in cards if c.name == "export_stl"}
                        if "mesh_frame" in tool_input_properties(catalog, "export_stl"):
                            inputs["mesh_frame"] = True
                    reply = check_result(await tool(client, "export_stl", wait_seconds=45, input_data=inputs))
                    frame = reply.get("mesh_frame") or {}
                    if frame and not same_document(frame.get("path"), str(copy)):
                        raise HTTPException(409, "网格导出期间活动模型已改变。")
                    info = frame or check_result(await tool(client, "get_model_info")).get("model_info") or {}
                    if info.get("configuration") != configuration:
                        raise HTTPException(409, "运动网格与保存的零件配置不一致。")
                    box = frame.get("bounding_box_mm") or box
                    if not _valid_box(box):
                        measured = check_result(await tool(client, "verify_model", wait_seconds=90,
                                                           input_data={})).get("measured") or {}
                        box = measured.get("bounding_box_mm")
                        if measured.get("document_type") != "part" or not _valid_box(box):
                            raise HTTPException(409, "无法核对运动零件的局部外包尺寸。")
            await asyncio.to_thread(verified_checkpoint_path, reference)
            if not _has_mesh(pending):
                raise HTTPException(409, "成品网格为空、格式错误或超出预览大小。")
            pending.replace(target)
            save_inventory(mesh_reference, folder, "geometry", ({"bounding_box_mm": box}, 1))
            if not await asyncio.to_thread(cache_part_mesh, artifact.parent, target, reference["digest"], configuration, box):
                if not await asyncio.to_thread(_mesh_scale, target, box):
                    raise HTTPException(409, "导出的网格与零件尺寸不一致。")
            return target, box
        finally:
            pending.unlink(missing_ok=True)

    return await _mesh_request(folder, workers, service, export, request, tool)


class LivePartPreview:
    def __init__(self, path, tool, publish):
        self.path = path
        self.tool = tool
        self.publish = publish
        self.last_attempt = float("-inf")
        self.pending_features = 0
        self.changed = False
        self.published = False
        self.sketch_open = False
        self.source_pose = False
        self.last_operation = None

    def reuse_source(self, source_ids, assembly_digest, dependencies, rows):
        """Import only a mesh associated with a verified delivery or the same source pose."""
        from solidworks_motion_source import require_motion_layout

        for source in source_ids:
            if not source or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", source):
                continue
            folder = self.path.parent.parent / (source + ".units")
            mesh = folder / self.path.name
            meta = mesh.with_suffix(".json")
            try:
                if (folder.resolve() != folder.absolute() or not meta.is_file() or meta.is_symlink()
                        or not _has_mesh(mesh)):
                    continue
                record = json.loads(meta.read_bytes())
                if (record["assembly"] != assembly_digest or record["dependencies"] != dependencies
                        or digest(mesh) != record["mesh"]):
                    continue
                require_motion_layout(rows, record["instances"])
                shutil.copyfile(mesh, self.path)
                self.source_pose = True
                self.published = True
                self.publish({"version": uuid4().hex, "step": "复用总装网格", "tool": "motion_source",
                              "publishedAt": time_ns() // 1_000_000, "document": record["document"]})
                return
            except (OSError, HTTPException, ValueError, KeyError, TypeError):
                continue

    def record_mesh(self, assembly, dependencies, rows):
        if not self.source_pose and self.last_operation not in SAVE_TOOLS:
            return
        try:
            if _has_mesh(self.path):
                meta = self.path.with_suffix(".json")
                meta.write_text(json.dumps({"assembly": assembly["digest"], "document": Path(assembly["path"]).name,
                    "dependencies": dependencies, "instances": rows, "mesh": digest(self.path)}), encoding="utf-8")
        except OSError:
            logger.debug("Could not record preview mesh identity", exc_info=True)

    async def snapshot(self, client, catalog, operation, step, expected):
        if operation == "motion_source" and self.source_pose and _has_mesh(self.path):
            return
        if operation in {"create_part", "create_assembly", "open_model", "activate_document"}:
            self.last_operation = None
            self.source_pose = False
            self.sketch_open = False
            self.published = False
            self.pending_features = 0
            self.last_attempt = float("-inf")
        if operation == "create_sketch":
            self.sketch_open = True
        elif operation == "exit_sketch":
            self.sketch_open = False
        if operation in MESH_OPERATIONS or operation in SAVE_TOOLS:
            self.last_operation = None
            self.source_pose = False
            self.changed = True
        if (not expected or not self.changed or self.sketch_open or "export_stl" not in catalog
                or operation not in MESH_OPERATIONS | SAVE_TOOLS):
            return
        moment = monotonic()
        if operation not in SAVE_TOOLS | {"motion_stage", "motion_source"}:
            self.pending_features += 1
            if self.published and (self.pending_features < PREVIEW_FEATURE_INTERVAL
                                   or moment - self.last_attempt < SNAPSHOT_INTERVAL):
                return
        self.pending_features = 0
        self.last_attempt = moment
        version = uuid4().hex
        pending = self.path.with_name(f"{self.path.stem}-{version}.stl")
        try:
            if not same_document(await active_document(client, self.tool, wait_seconds=5), expected):
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            inputs = {"file_path": str(pending)}
            saved_part = (operation in SAVE_TOOLS and Path(expected).suffix.lower() == ".sldprt"
                          and self.path.parent.suffix == ".units")
            if saved_part and "mesh_frame" in tool_input_properties(catalog, "export_stl"):
                inputs["mesh_frame"] = True
            reply = check_result(await self.tool(client, "export_stl", wait_seconds=12, input_data=inputs))
            if not _has_mesh(pending) or not same_document(await active_document(client, self.tool, wait_seconds=5), expected):
                return
            pending.replace(self.path)
            self.changed = False
            self.last_operation = operation
            self.source_pose = operation == "motion_source"
            self.publish({"version": version, "step": step, "tool": operation, "publishedAt": time_ns() // 1_000_000,
                          "document": Path(expected).name})
            self.published = True
            frame = reply.get("mesh_frame") or {}
            if saved_part and same_document(frame.get("path"), expected):
                version_hash = await asyncio.to_thread(digest, Path(expected))
                await asyncio.to_thread(cache_part_mesh, self.path.parent.parent, self.path, version_hash,
                                        frame.get("configuration"), frame.get("bounding_box_mm"))
        except Exception:
            # The next feature may still succeed. Preserve the last published mesh.
            logger.debug("Could not refresh SolidWorks model preview", exc_info=True)
        finally:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                logger.debug("Could not remove an unfinished SolidWorks preview", exc_info=True)
