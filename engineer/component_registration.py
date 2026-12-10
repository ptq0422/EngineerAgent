"""Inspect a user component before publishing it into the configured library."""
from base64 import b64decode
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from project_components import component_identity, publish_component_file


class ComponentUpload(BaseModel):
    name: str = Field(min_length=5, max_length=120)
    dwg: str = Field(max_length=26_666_668)
    metadata: str | None = Field(default=None, max_length=1_000_000)


async def register_component(upload, root, data, service, tool, *, builtin_roots):
    name = upload.name
    if (not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.dwg', name, re.IGNORECASE)
            or name.startswith((".", " "))
            or re.match(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])\.", name, re.IGNORECASE)):
        raise HTTPException(422, "请选择有效的 DWG 文件名。")
    try:
        content = b64decode(upload.dwg, validate=True)
    except ValueError as exc:
        raise HTTPException(422, "无法读取上传的组件 DWG。") from exc
    if len(content) > 20_000_000 or not re.fullmatch(rb"AC10\d{2}", content[:6]):
        raise HTTPException(422, "请选择不超过 20 MB 的有效 DWG 文件。")
    if upload.metadata is not None and len(upload.metadata.encode("utf-8")) > 1_000_000:
        raise HTTPException(422, "组件元数据文件不能超过 1 MB。")

    root = Path(root).resolve()
    if any(root.is_relative_to(path.resolve()) for path in builtin_roots):
        raise HTTPException(422, "当前目录属于内置库，请在设置中选择用户组件目录。")
    target = root / name
    metadata = target.with_suffix(".components.json")
    if any(path.exists() or path.is_symlink() for path in (target, metadata)):
        raise HTTPException(409, "用户组件库已有同名文件，请更换组件文件名。")
    with TemporaryDirectory(prefix="component-upload-", dir=data) as directory:
        staged = Path(directory) / name
        staged.write_bytes(content)
        staged_metadata = staged.with_suffix(".components.json")
        if upload.metadata is not None:
            staged_metadata.write_text(upload.metadata, encoding="utf-8")
        async with service("autocad") as client:
            await tool(client, "acad_start", wait_seconds=100)
            checked = await tool(client, "component_inspect_source", path=str(staged), wait_seconds=30)
        if not checked["valid"]:
            raise HTTPException(422, checked["error"])
        try:
            root.mkdir(parents=True, exist_ok=True)
            if staged_metadata.is_file():
                publish_component_file(staged_metadata, metadata)
                try:
                    publish_component_file(staged, target)
                except OSError:
                    metadata.unlink(missing_ok=True)
                    raise
            else:
                publish_component_file(staged, target)
        except FileExistsError as exc:
            raise HTTPException(409, "用户组件库已有同名文件，请更换组件文件名。") from exc
        except OSError as exc:
            raise HTTPException(422, "无法写入用户组件目录，请检查文件夹权限。") from exc
    return {"name": name, "blocks": [{**row, "component_id": component_identity(target, row["block_name"])}
                                     for row in checked["blocks"]]}
