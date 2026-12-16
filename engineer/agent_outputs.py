"""Publish verified artifacts to a Windows folder chosen by the user."""

import asyncio
import base64
import ctypes
from hashlib import sha256
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4

RECEIPTS = Path(__file__).resolve().parent / ".data" / "output-receipts"
PICKER = Path(__file__).with_name("select-output-folder.ps1")
_picker_lock = asyncio.Lock()


def output_directory(setting: str | None) -> Path:
    if setting:
        path = Path(setting)
        if not path.is_absolute() or setting.startswith(("\\\\?\\", "\\\\.\\")) or any(ord(char) < 32 for char in setting):
            raise ValueError("请输入 Windows 文件夹的完整路径，例如 D:\\工程成果。")
        return path
    documents = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, documents) != 0 or not documents.value:
        raise OSError("Windows 文档文件夹不可用")
    return Path(documents.value) / "EngineerAgent 成果"


def conversation_directory(setting, user_id, thread_id):
    key = sha256(f"{user_id}:{thread_id}".encode()).hexdigest()[:16]
    return str(output_directory(setting) / f"对话-{key}")


INTERMEDIATE_FOLDER = "90_中间文件"
OUTPUT_FOLDERS = {
    ".sldprt": "02_零件",
    ".sldasm": "03_装配",
    ".slddrw": "04_工程图",
    ".dwg": "04_工程图",
    ".pdf": "04_工程图",
    ".docx": "01_设计依据",
    ".step": "05_交换文件", ".stp": "05_交换文件", ".stl": "05_交换文件",
    ".iges": "05_交换文件", ".igs": "05_交换文件", ".x_t": "05_交换文件", ".x_b": "05_交换文件",
    ".dxf": "05_交换文件",
    ".png": INTERMEDIATE_FOLDER, ".jpg": INTERMEDIATE_FOLDER, ".jpeg": INTERMEDIATE_FOLDER,
    ".webp": INTERMEDIATE_FOLDER, ".bmp": INTERMEDIATE_FOLDER,
}


def output_subfolder(name: str) -> str | None:
    return OUTPUT_FOLDERS.get(Path(name).suffix.lower())


def delivery_directory(setting: str | None, name: str) -> str | None:
    folder = output_subfolder(name)
    return str(Path(setting) / folder) if setting and folder else setting


def artifact_filename(title, fallback, extension):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title or "").strip(" .-")
    name = re.sub(r"\.(?:dwg|dwt|docx|pdf|sldprt)$", "", name, flags=re.I).rstrip(" .")
    name = name[:80].rstrip(" .")
    if not name or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", name, re.I):
        name = fallback
    return name + extension


def drawing_title_for_delivery(title):
    if not title:
        return title
    # Workflow status is carried by the task. Keep meaningful qualifiers in the title.
    stem = re.sub(r"\.dwg\s*$", "", title, flags=re.I).rstrip()
    stem = re.sub(r"[·・]\s*待确认\s*([）)])$", r"\1", stem)
    stem = re.sub(r"([（(](?:新建方案|自定方案))\s*待确认([）)])$", r"\1\2", stem)
    return re.sub(r"[（(]待确认[）)]$", "", stem).rstrip()


def _copy(source: Path, directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    temporary = None
    try:
        with source.open("rb") as original, NamedTemporaryFile(dir=directory, suffix=".pending", delete=False) as stream:
            temporary = Path(stream.name)
            shutil.copyfileobj(original, stream)
        # Windows rename publishes atomically and fails if the destination already exists.
        for attempt in range(1, 1000):
            candidate = target if attempt == 1 else target.with_name(f"{target.stem} ({attempt}){target.suffix}")
            try:
                os.rename(temporary, candidate)
                return candidate
            except FileExistsError:
                continue
        raise FileExistsError("成果文件重名过多")
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink(missing_ok=True)


def register_saved_output(path: Path) -> dict:
    result = {"savedPath": str(path)}
    try:
        RECEIPTS.mkdir(parents=True, exist_ok=True)
        receipt = uuid4()
        with (RECEIPTS / f"{receipt}.txt").open("x", encoding="utf-8") as stream:
            stream.write(str(path))
        result["outputReceipt"] = str(receipt)
    except OSError:
        pass
    return result


async def publish_output(source: Path, setting: str | None, name: str) -> dict:
    try:
        target = await asyncio.to_thread(_copy, source, output_directory(setting), name)
    except (OSError, ValueError):
        return {"saveError": "自动保存失败，请检查目录写入权限。可使用文件下载或复制。"}
    return await asyncio.to_thread(register_saved_output, target)


async def pick_folder(setting: str | None) -> str | None:
    if _picker_lock.locked():
        raise RuntimeError("已有一个选择文件夹窗口。")
    async with _picker_lock:
        initial = output_directory(setting)
        program = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = base64.b64encode(PICKER.read_text(encoding="utf-8").encode("utf-16-le")).decode("ascii")
        process = await asyncio.create_subprocess_exec(
            str(program), "-NoProfile", "-STA", "-EncodedCommand", script,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "ENGINEER_PICKER_INITIAL": str(initial if initial.is_dir() else initial.parent)},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=170)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise OSError("Windows 文件夹选择窗口启动失败。")
        return output.decode("utf-8").strip() or None


def open_location(receipt: UUID) -> None:
    path = Path((RECEIPTS / f"{receipt}.txt").read_text(encoding="utf-8"))
    if not path.is_absolute() or not path.parent.is_dir():
        raise FileNotFoundError("保存目录不存在。")
    os.startfile(str(path.parent))
