"""Folder-based CAD resources, scoped to the workbench user."""
import json
import os
import re
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from starlette.exceptions import HTTPException

KINDS = ("components", "patterns", "styling")
# Native names used by the plan contract can be passed directly to AutoCAD.
NATIVE_HATCHES = {"ANSI31", "SOLID"}


class LibraryRequest(BaseModel):
    user_id: UUID
    kind: Literal["components", "patterns", "styling"] | None = None
    action: Literal["list", "choose", "reset"] = "list"


def configured_folders(data, user, default_components):
    path = data / "cad-resource-folders" / f"{user}.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = {}
    return {kind: saved.get(kind, str(default_components) if kind == "components" else "")
            for kind in KINDS}


def save_folders(data, user, folders):
    directory = data / "cad-resource-folders"
    directory.mkdir(parents=True, exist_ok=True)
    pending = directory / f"{uuid4()}.pending"
    try:
        pending.write_text(json.dumps(folders, ensure_ascii=False), encoding="utf-8")
        pending.replace(directory / f"{user}.json")
    finally:
        pending.unlink(missing_ok=True)


def scan_resources(folders):
    rows = {kind: [] for kind in KINDS}
    for kind, folder in folders.items():
        if not folder or not Path(folder).is_dir():
            continue
        root = Path(folder).resolve()
        for directory, children, files in os.walk(root, followlinks=False):
            base = Path(directory)
            children[:] = sorted(child for child in children if (base / child).resolve() == base / child)
            for filename in sorted(files):
                path = base / filename
                if path.is_symlink() or path.resolve() != path or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                suffix = path.suffix.lower()
                if kind == "components" and suffix == ".dwg":
                    rows[kind].append({"name": path.stem, "file": relative})
                elif (kind == "patterns" and suffix == ".pat") or (kind == "styling" and suffix == ".lin"):
                    if path.stat().st_size > 2_000_000:
                        continue
                    content = path.read_bytes()
                    names = re.findall(rb"(?m)^\s*\*([A-Za-z0-9_$-]+)\s*,", content)
                    if kind == "patterns":
                        names = [name for name in names if name.decode().casefold() == path.stem.casefold()][:1]
                    rows[kind].extend(
                        {"name": name.decode(), "file": relative, "path": str(path), "sha256": sha256(content).hexdigest()}
                        for name in names
                    )
    for name, filename in (("DASHED", "cad-linetypes.lin"), ("CENTER", "cad-center.lin")):
        if any(item["name"].casefold() == name.casefold() for item in rows["styling"]):
            continue
        path = Path(__file__).resolve().with_name(filename)
        rows["styling"].append({"name": name, "file": path.name, "path": str(path),
                                "sha256": sha256(path.read_bytes()).hexdigest()})
    return rows


def add_resource_options(name, arguments, *, hatch=None, style=None):
    for option in (hatch, style):
        if option is not None and (not isinstance(option, str) or not option.strip() or len(option) > 200):
            raise ValueError("PAT 图案与 LIN 线型必须使用有效的资源名称。")
    if hatch:
        if name != "draw_circle" and not (name == "draw_polyline" and arguments.get("closed")):
            raise ValueError("PAT 图案填充需要圆或闭合折线。")
        arguments["_hatch"] = hatch
    if style:
        arguments["_styling"] = style


def select_resources(rows, calls, operations=()):
    def find(kind, key, *, required=True):
        matches = [item for item in rows[kind]
                   if key.casefold() in (item["name"].casefold(), item["file"].casefold())]
        if not matches and not required:
            return None
        if len(matches) != 1:
            raise HTTPException(422, f"资源「{key}」未找到或名称重复，请使用目录中的明确名称。")
        return matches[0]

    for _, args in calls:
        if pattern := args.get("_hatch"):
            builtin = pattern.upper() in NATIVE_HATCHES
            args["_hatch"] = find("patterns", pattern, required=not builtin) or {"name": pattern.upper()}
        if style := args.get("_styling"):
            args["_styling"] = find("styling", style)

    for operation in operations:
        if operation["kind"] == "hatch":
            resource = find("patterns", operation["pattern"], required=False)
            if resource:
                operation["pattern"] = resource["name"]
                operation["pattern_resource"] = resource


def verify_resources(calls, operations=()):
    def verify(resource):
        if "path" not in resource and resource.get("name") in NATIVE_HATCHES:
            return
        path = Path(resource["path"])
        try:
            unchanged = path.resolve() == path and sha256(path.read_bytes()).hexdigest() == resource["sha256"]
        except OSError:
            unchanged = False
        if not unchanged:
            raise HTTPException(409, f"资源「{resource['name']}」已变化，请重新规划任务。")

    for _, args in calls:
        for key in ("_hatch", "_styling"):
            if resource := args.get(key):
                verify(resource)
    for operation in operations:
        if resource := operation.get("pattern_resource"):
            verify(resource)


async def draw_with_resources(client, tool, drawing, name, args):
    args = dict(args)
    pattern = args.pop("_hatch", None)
    style = args.pop("_styling", None)
    entity = await tool(client, name, drawing=drawing, **args)
    handles = [entity["handle"]]
    if style:
        await tool(client, "library_linetype_apply", drawing=drawing, handle=entity["handle"],
                   name=style["name"], file_path=style["path"])
    if pattern:
        result = await tool(client, "boundary_create", drawing=drawing, kind="hatch", handles=handles,
                            pattern=pattern["name"], **({"pattern_file": pattern["path"]} if "path" in pattern else {}))
        handles.extend(row["handle"] for row in result["entities"])
    return handles
