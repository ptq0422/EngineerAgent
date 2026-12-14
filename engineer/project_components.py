
"""Project-scoped AutoCAD component library and confirmed component builds."""
import json
import os
import shutil
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from starlette.exceptions import HTTPException

from agent_activity import activity
from agent_outputs import artifact_filename


def library_for(root):
    if not root:
        return None
    project = Path(root)
    if not project.is_absolute() or not project.is_dir():
        raise HTTPException(422, "请先给项目绑定一个可用的工程文件夹。")
    library = project.resolve() / "compenent"
    if library.resolve() != library or (library.exists() and not library.is_dir()):
        raise HTTPException(422, "项目 compenent 必须是项目根目录中的普通文件夹。")
    return library


def component_identity(file, block):
    return sha256(f"{os.path.normcase(str(file)).casefold()}\n{block.casefold()}".encode("utf-8")).hexdigest()[:24]


def component_draft(library, name, calls, unit, unit_code, base, ports, category, spec, draft_ids, for_drawing=False):
    stem = artifact_filename(name, "组件", ".dwg").removesuffix(".dwg")
    for number in range(1, 1000):
        file = library / (stem + (f" ({number})" if number > 1 else "") + ".dwg")
        block = "EC_" + sha256(str(file).casefold().encode()).hexdigest()[:24]
        component_id = component_identity(file, block)
        if (component_id not in draft_ids and not file.exists() and not file.is_symlink()
                and not file.with_suffix(".components.json").exists() and not file.with_suffix(".components.json").is_symlink()):
            return {"component_id": component_id, "name": name, "category": category, "spec": spec,
                    "file": file.name, "block_name": block, "base_point": base, "ports": ports,
                    "calls": calls, "unit": unit, "unit_code": unit_code, "for_drawing": for_drawing}
    raise HTTPException(409, "组件库中没有可用的文件名。")


def publish_component_file(staged, target):
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".pending", delete=False) as stream:
            temporary = Path(stream.name)
            with staged.open("rb") as original:
                shutil.copyfileobj(original, stream)
        if os.name == "nt":
            temporary.rename(target)
        else:
            os.link(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def create_project_components(plan, data, builder, service, tool):
    components = plan.get("projectComponents", [])
    if not components:
        return []
    library = library_for(plan["projectRoot"])
    targets = [library / component["file"] for component in components]
    sidecars = [target.with_suffix(".components.json") for target in targets]
    if any(path.exists() or path.is_symlink() for path in (*targets, *sidecars)):
        raise HTTPException(409, "待创建的组件文件已存在，请重新搜索组件库并规划。")
    with TemporaryDirectory(prefix="cad-component-", dir=data) as directory:
        stage = Path(directory)
        prepared = []
        for component, target, sidecar in zip(components, targets, sidecars):
            with activity("step", "component_" + component["component_id"]):
                await builder(service, tool, stage, component["calls"], component["unit"], component["unit_code"], None,
                              artifact_id=component["component_id"], component_block=component)
            dwg = stage / "cad" / (component["component_id"] + ".dwg")
            if not dwg.is_file():
                raise HTTPException(502, "AutoCAD 未保存组件 DWG。")
            metadata = dwg.with_suffix(".components.json")
            metadata.write_text(json.dumps({component["block_name"]: {
                "name": component["name"], "category": component["category"], "spec": component["spec"],
                "base_point": component["base_point"], "ports": component["ports"],
            }}, ensure_ascii=False, indent=2), encoding="utf-8")
            prepared.extend([(metadata, sidecar), (dwg, target)])
        library = library_for(plan["projectRoot"])
        library.mkdir(exist_ok=True)
        published = []
        try:
            for staged, target in prepared:
                publish_component_file(staged, target)
                published.append(target)
        except OSError as exc:
            for path in reversed(published):
                path.unlink(missing_ok=True)
            raise HTTPException(409, "无法保存项目组件。请检查文件夹权限及同名文件。") from exc
    return [{"component_id": component["component_id"], "name": component["name"], "path": str(target)}
            for component, target in zip(components, targets)]
