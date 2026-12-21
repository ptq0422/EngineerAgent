"""Publish bounded mesh snapshots from the instance building the part or assembly."""

import logging
from pathlib import Path
from time import monotonic, time_ns
from uuid import uuid4

from solidworks_tools import CHECKPOINT_FEATURES, SAVE_TOOLS, active_document, check_result, same_document

logger = logging.getLogger(__name__)
MAX_LIVE_MESH_BYTES = 16 * 1024 * 1024
SNAPSHOT_INTERVAL = 6
MESH_OPERATIONS = (CHECKPOINT_FEATURES - {"create_section_profiles"}) | {
    "create_shell", "create_boundary_surface", "knit_surfaces", "create_base_flange", "add_edge_flange",
    "insert_components", "insert_component", "set_component_states", "set_component_state",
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


class LivePartPreview:
    def __init__(self, path, tool, publish):
        self.path = path
        self.tool = tool
        self.publish = publish
        self.last_attempt = float("-inf")
        self.changed = False
        self.published = False
        self.sketch_open = False

    async def snapshot(self, client, catalog, operation, step, expected):
        if operation in {"create_part", "create_assembly", "open_model", "activate_document"}:
            self.sketch_open = False
            self.published = False
        if operation == "create_sketch":
            self.sketch_open = True
        elif operation == "exit_sketch":
            self.sketch_open = False
        if operation in MESH_OPERATIONS or (operation in SAVE_TOOLS and not self.published):
            self.changed = True
        if (not expected or not self.changed or self.sketch_open or "export_stl" not in catalog
                or operation not in MESH_OPERATIONS | SAVE_TOOLS):
            return
        moment = monotonic()
        if operation not in SAVE_TOOLS and moment - self.last_attempt < SNAPSHOT_INTERVAL:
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
