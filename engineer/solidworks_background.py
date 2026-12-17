"""Keep the private SolidWorks process outside the disposable MCP stdio process tree."""
import json
import os
from pathlib import Path
import subprocess
from typing import Literal
from uuid import uuid4


SolidWorksMode = Literal["background", "foreground"]


def configured_mode(directory: Path) -> SolidWorksMode:
    try:
        mode = (directory / "run-mode").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        mode = ""
    if mode in ("background", "foreground"):
        return mode
    legacy = os.getenv("SOLIDWORKS_MCP_HEADLESS", "1").strip().lower()
    return "foreground" if legacy in {"0", "false", "off", "no"} else "background"


def save_mode(directory: Path, mode: SolidWorksMode) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    pending = directory / f"run-mode-{uuid4().hex}.pending"
    try:
        pending.write_text(mode, encoding="ascii")
        pending.replace(directory / "run-mode")
    finally:
        pending.unlink(missing_ok=True)


def _created(pid):
    import win32api
    import win32process
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        return win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
    finally:
        handle.Close()


def background_pid(state: Path, exe: Path | None) -> int:
    # Called under the same SolidWorks lock as MCP startup and shutdown.
    import pywintypes
    state.parent.mkdir(parents=True, exist_ok=True)
    try:
        info = json.loads(state.read_text(encoding="utf-8"))
        pid = info["pid"]
        if isinstance(pid, int) and pid > 0 and _created(pid) == info["created"]:
            return pid
    except (FileNotFoundError, ValueError, KeyError, pywintypes.error):
        pass
    if not exe or not exe.is_file() or exe.name.lower() != "sldworks.exe":
        raise RuntimeError("Set SOLIDWORKS_EXE to the installed SLDWORKS.exe")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    process = subprocess.Popen([str(exe), "/r", "/b", "-Embedding"],
                               startupinfo=startup, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid = process.pid
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": pid, "created": _created(pid)}), encoding="utf-8")
    tmp.replace(state)
    return pid
