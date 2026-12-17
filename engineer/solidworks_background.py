"""Keep the private SolidWorks process outside the disposable MCP stdio process tree."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
from contextlib import asynccontextmanager
from typing import Literal
from uuid import uuid4


SolidWorksMode = Literal["background", "foreground"]


class SolidWorksWorkers:
    """Lease private SolidWorks instances for the full lifetime of a modeling job."""

    def __init__(self, count: int):
        self.available = asyncio.Queue()
        for worker in range(1, count + 1):
            self.available.put_nowait(worker)

    @asynccontextmanager
    async def lease(self):
        worker = await self.available.get()
        try:
            yield worker
        finally:
            self.available.put_nowait(worker)


def parallel_worker_count() -> int:
    try:
        return max(1, min(4, int(os.getenv("ENGINEER_SOLIDWORKS_WORKERS", "2"))))
    except ValueError:
        return 2


def worker_state(directory: Path, worker: int) -> Path:
    return directory / ("background.json" if worker == 1 else f"background-worker-{worker}.json")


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
    # Start a full SolidWorks process. OLE embedding activation can reuse an
    # existing COM server or exit before registering its own PID in the ROT.
    process = subprocess.Popen([str(exe)], cwd=exe.parent,
                               startupinfo=startup, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    pid = process.pid
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": pid, "created": _created(pid)}), encoding="utf-8")
    tmp.replace(state)
    return pid


def managed_pids(directory: Path) -> list[int]:
    import pywintypes
    pids = []
    for worker in range(1, 5):
        try:
            item = json.loads(worker_state(directory, worker).read_text(encoding="utf-8"))
            pid = item["pid"]
            if isinstance(pid, int) and pid > 0 and _created(pid) == item["created"]:
                pids.append(pid)
        except (OSError, ValueError, TypeError, KeyError, pywintypes.error):
            continue
    return pids
