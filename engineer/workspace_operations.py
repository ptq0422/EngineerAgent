"""File operations and web archives scoped to a workspace."""

import hashlib
import base64
import re
import shutil
import stat
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from agent_outputs import artifact_filename

RECYCLE = ".engineeragent-recycle"
WEB_FOLDER = "外部引用/联网资料"
TEXT_LIMIT = 256_000
LOCK = RLock()


def visible_workspace_entry(path, entry):
    return (not path.name.startswith((".", "~")) and path.name.casefold() != "node_modules"
            and not getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN)


class WorkspaceOperation(BaseModel):
    action: Literal["list", "read", "mkdir", "write", "copy", "move", "delete", "restore"]
    path: str = Field(default="", max_length=2000, description="相对于工作区的路径。list 时可留空。")
    destination: str | None = Field(default=None, max_length=2000, description="复制、移动或恢复的目标相对路径。")
    content: str | None = Field(default=None, max_length=TEXT_LIMIT, description="write 的 UTF-8 文本内容。")
    version: str | None = Field(default=None, description="覆盖现有文本前先 read，传回读取结果的 version。")
    offset: int = Field(default=0, ge=0, description="list 的分页偏移量。")


def plain_entry(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(entry.st_mode)
            or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("工作区文件操作不跟随符号链接或目录联接。")
    if not (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)):
        raise ValueError("仅支持普通文件和文件夹。")
    return entry


def scoped_path(root, relative):
    parts = relative.replace("\\", "/").split("/")
    if any(not part or part in {".", ".."} or part.endswith((" ", "."))
           or part.casefold() == RECYCLE or PureWindowsPath(part).is_reserved()
           or re.search(r'[<>:"|?*\x00-\x1f]', part) for part in parts):
        raise ValueError("请输入有效的工作区相对路径。")
    target = root
    for part in parts:
        target /= part
        plain_entry(target)
    if not target.resolve().is_relative_to(root):
        raise ValueError("路径超出工作区。")
    return target


def read_text(path):
    if not path.is_file():
        raise ValueError("请选择普通文本文件。")
    with path.open("rb") as stream:
        data = stream.read(TEXT_LIMIT + 1)
    if len(data) > TEXT_LIMIT or b"\x00" in data:
        raise ValueError("只支持读取和编辑 256 KB 以内的文本文件。")
    return {"content": data.decode("utf-8"), "version": hashlib.sha256(data).hexdigest()}


def write_text(path, content, *, replace=False):
    if not replace:
        with path.open("x", encoding="utf-8", newline="") as stream:
            stream.write(content)
        return
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content.encode("utf-8"))
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def check_tree(path):
    entry = plain_entry(path)
    if entry is None:
        raise FileNotFoundError(2, "工作区来源不存在")
    if stat.S_ISDIR(entry.st_mode):
        for child in path.iterdir():
            check_tree(child)


def recycle_folder(root):
    folder = root / RECYCLE
    plain_entry(folder)
    folder.mkdir(exist_ok=True)
    return folder


def workspace_operation(folder, request):
    root = Path(folder).resolve(strict=True)
    with LOCK:
        return _operate(root, request)


def _operate(root, request):
    action = request.action
    if action == "restore":
        if not re.fullmatch(r"[a-f0-9]{32}", request.path) or not request.destination:
            raise ValueError("恢复需要回收编号和目标路径。")
        item = recycle_folder(root) / request.path
        plain_entry(item)
        return place(root, item, request.destination, move=True)
    path = root if action == "list" and not request.path else scoped_path(root, request.path)
    relative = path.relative_to(root).as_posix()
    if action == "list":
        entries = []
        for child in sorted(path.iterdir(), key=lambda item: item.name.casefold()):
            if child.name.casefold() == RECYCLE:
                continue
            try:
                entry = plain_entry(child)
            except ValueError:
                continue
            if entry and visible_workspace_entry(child, entry):
                entries.append({"path": child.relative_to(root).as_posix(),
                                "type": "folder" if stat.S_ISDIR(entry.st_mode) else "file"})
        end = request.offset + 100
        return {"entries": entries[request.offset:end], "next_offset": end if len(entries) > end else None}
    if action == "read":
        return {"path": relative, **read_text(path)}
    if action == "mkdir":
        path.mkdir(parents=True)
    elif action == "write":
        content = request.content
        if content is None or len(content.encode("utf-8")) > TEXT_LIMIT or "\x00" in content:
            raise ValueError("请提供 256 KB 以内的 UTF-8 文本。")
        exists = path.exists()
        if exists and (request.version is None or read_text(path)["version"] != request.version):
            raise ValueError("文件已存在或已更新。请先读取最新内容，再提供 version。")
        write_text(path, content, replace=exists)
    elif action in {"copy", "move"}:
        if not request.destination:
            raise ValueError("请提供目标路径。")
        return place(root, path, request.destination, move=action == "move")
    elif action == "delete":
        check_tree(path)
        token = uuid4().hex
        path.rename(recycle_folder(root) / token)
        return {"path": relative, "recycle_id": token}
    return {"path": relative}


def place(root, source, destination, *, move):
    target = scoped_path(root, destination)
    if target.exists() or target.is_relative_to(source):
        raise ValueError("目标已存在，或位于源文件夹内。")
    check_tree(source)
    if move:
        source.rename(target)
    else:
        with TemporaryDirectory(prefix=".engineeragent-copy-", dir=target.parent) as scratch:
            staged = Path(scratch) / "copy"
            if source.is_dir():
                shutil.copytree(source, staged, symlinks=True)
                check_tree(staged)
            else:
                shutil.copy2(source, staged, follow_symlinks=False)
                plain_entry(staged)
            staged.rename(target)
    return {"path": target.relative_to(root).as_posix()}


def archive_hit(folder, hit, content=None):
    key = hashlib.sha256(hit["url"].encode("utf-8")).hexdigest()[:16]
    title = " ".join(hit["title"].split())
    kind = "正文" if content else "摘要"
    name = artifact_filename(title, "来源", f"-{key}-{kind}.md")
    relative = f"{WEB_FOLDER}/{name}"
    root = Path(folder)
    with LOCK:
        root.mkdir(parents=True, exist_ok=True)
        path = scoped_path(root.resolve(strict=True), relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            stamp = f"发布日期：{hit['date'] or '未知'}"
            write_text(path, f"# {title}\n\n原文：{hit['url']}\n\n{stamp}\n\n"
                             f"## DeepSeek 提取{kind}\n\n{content or hit['summary'] or '搜索服务未提供摘要。'}\n")
    return relative


def archive_visual(folder, title, image):
    key = hashlib.sha256(f"{image['image_url']}\n{image['location']}".encode()).hexdigest()[:16]
    name = artifact_filename(title, "插图", f"-{key}.jpg")
    relative = f"{WEB_FOLDER}/图片/{name}"
    root = Path(folder)
    with LOCK:
        root.mkdir(parents=True, exist_ok=True)
        path = scoped_path(root.resolve(strict=True), relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(base64.b64decode(image["image"], validate=True))
    return relative
