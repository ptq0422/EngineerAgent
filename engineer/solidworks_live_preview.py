"""Publish bounded mesh snapshots from the instance building the part or assembly."""

import logging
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
                              load_inventory, open_inspection_copy, save_inventory, verified_checkpoint_path)

logger = logging.getLogger(__name__)
MAX_LIVE_MESH_BYTES = 16 * 1024 * 1024
SNAPSHOT_INTERVAL = 6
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


async def finished_mesh(artifact, reference, configuration, workers, service, tool, *, box=None):
    """A motion mesh belongs to saved bytes and a configuration, never to a live feature."""
    folder = artifact.with_suffix(".motion-mesh")
    if folder.is_symlink():
        raise HTTPException(409, "成品网格目录异常。")
    folder.mkdir(exist_ok=True)
    key = hashlib.sha256((reference["digest"] + "\0" + configuration).encode()).hexdigest()
    target = folder / (key + ".stl")
    await asyncio.to_thread(verified_checkpoint_path, reference)
    # Selected assemblies may have no per-part inspection. Measure the local
    # bounds only when exporting that version and configuration for 3D playback.
    mesh_reference = {"path": str(target), "digest": reference["digest"]}
    if not box:
        cached = load_inventory(mesh_reference, folder, "geometry")
        box = cached[0].get("bounding_box_mm") if cached else None
    if box and _has_mesh(target):
        return target, box
    pending = folder / (uuid4().hex + ".stl")
    try:
        async with workers.lease("生成成品运动网格") as worker:
            if box and _has_mesh(target):
                return target, box
            async with service("solidworks", solidworks_worker=worker) as client:
                async with open_inspection_copy(reference, folder, client, tool,
                                                cleanup_options={"wait_seconds": 10}) as copy:
                    info = check_result(await tool(client, "get_model_info")).get("model_info") or {}
                    if info.get("configuration") != configuration or not same_document(
                            await active_document(client, tool), str(copy)):
                        raise HTTPException(409, "运动网格与零件验收配置不一致。")
                    if not box:
                        measured = check_result(await tool(client, "verify_model", wait_seconds=90,
                                                           input_data={})).get("measured") or {}
                        box = measured.get("bounding_box_mm")
                        if (measured.get("document_type") != "part" or not box
                                or not same_document(await active_document(client, tool), str(copy))):
                            raise HTTPException(409, "无法核对运动零件的局部外包尺寸。")
                    check_result(await tool(client, "export_stl", wait_seconds=45,
                                            input_data={"file_path": str(pending)}))
        await asyncio.to_thread(verified_checkpoint_path, reference)
        if not _has_mesh(pending):
            raise HTTPException(409, "成品网格为空、格式错误或超出预览大小。")
        pending.replace(target)
        save_inventory(mesh_reference, folder, "geometry", ({"bounding_box_mm": box}, 1))
        return target, box
    finally:
        pending.unlink(missing_ok=True)


class LivePartPreview:
    def __init__(self, path, tool, publish):
        self.path = path
        self.tool = tool
        self.publish = publish
        self.last_attempt = float("-inf")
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
        if operation not in SAVE_TOOLS | {"motion_stage", "motion_source"} and moment - self.last_attempt < SNAPSHOT_INTERVAL:
            return
        self.last_attempt = moment
        version = uuid4().hex
        pending = self.path.with_name(f"{self.path.stem}-{version}.stl")
        try:
            if not same_document(await active_document(client, self.tool, wait_seconds=5), expected):
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            check_result(await self.tool(client, "export_stl", wait_seconds=12, input_data={"file_path": str(pending)}))
            if not _has_mesh(pending) or not same_document(await active_document(client, self.tool, wait_seconds=5), expected):
                return
            pending.replace(self.path)
            self.changed = False
            self.last_operation = operation
            self.source_pose = operation == "motion_source"
            self.publish({"version": version, "step": step, "tool": operation, "publishedAt": time_ns() // 1_000_000,
                          "document": Path(expected).name})
            self.published = True
        except Exception:
            # The next feature may still succeed. Preserve the last published mesh.
            logger.debug("Could not refresh SolidWorks model preview", exc_info=True)
        finally:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                logger.debug("Could not remove an unfinished SolidWorks preview", exc_info=True)
