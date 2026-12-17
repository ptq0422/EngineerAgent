"""Keep the private SolidWorks process outside the disposable MCP stdio process tree."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from time import time
from typing import Literal
from uuid import uuid4


SolidWorksMode = Literal["background", "foreground"]
CURRENT_SOLIDWORKS_TASK = ContextVar("current_solidworks_task", default=None)
SOLIDWORKS_SESSIONS = {}
LAST_USED = {}


@contextmanager
def solidworks_task(title):
    token = CURRENT_SOLIDWORKS_TASK.set(title)
    try:
        yield
    finally:
        CURRENT_SOLIDWORKS_TASK.reset(token)


@asynccontextmanager
async def watch_session(lock, instance):
    async with lock:
        if instance is None:
            yield None
            return
        session = {"task": CURRENT_SOLIDWORKS_TASK.get() or "工作台正在连接或读取模型"}
        SOLIDWORKS_SESSIONS[instance] = session
        try:
            yield session
        finally:
            LAST_USED[instance] = time()
            SOLIDWORKS_SESSIONS.pop(instance, None)


class SolidWorksWorkers:
    """Lease private SolidWorks instances for the full lifetime of a modeling job."""

    def __init__(self, count: int):
        self.limit = count
        self.active = {}
        self.condition = asyncio.Condition()

    async def set_limit(self, count: int):
        async with self.condition:
            self.limit = count
            self.condition.notify_all()

    @asynccontextmanager
    async def lease(self, title=None):
        async with self.condition:
            await self.condition.wait_for(lambda: any(i not in self.active for i in range(1, self.limit + 1)))
            worker = next(i for i in range(1, self.limit + 1) if i not in self.active)
            self.active[worker] = title or "SolidWorks 建模"
        try:
            yield worker
        finally:
            async with self.condition:
                LAST_USED[worker] = time()
                self.active.pop(worker, None)
                self.condition.notify_all()


def parallel_worker_count() -> int:
    try:
        return max(1, min(4, int(os.getenv("ENGINEER_SOLIDWORKS_WORKERS", "2"))))
    except ValueError:
        return 2


def worker_state(directory: Path, worker: int) -> Path:
    return directory / ("background.json" if worker == 1 else f"background-worker-{worker}.json")


def instance_limit(directory: Path) -> int:
    try:
        value = int((directory / "worker-limit").read_text(encoding="ascii"))
        if 1 <= value <= 4:
            return value
    except (FileNotFoundError, ValueError):
        pass
    return parallel_worker_count()


def save_instance_limit(directory: Path, value: int):
    directory.mkdir(parents=True, exist_ok=True)
    pending = directory / f"worker-limit-{uuid4().hex}.pending"
    try:
        pending.write_text(str(value), encoding="ascii")
        pending.replace(directory / "worker-limit")
    finally:
        pending.unlink(missing_ok=True)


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
    import win32event
    import win32process
    handle = win32api.OpenProcess(0x1000 | 0x00100000, False, pid)
    try:
        if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
            raise ProcessLookupError(f"SolidWorks PID {pid} has exited")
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
    except (FileNotFoundError, ProcessLookupError, ValueError, KeyError, pywintypes.error):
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
    try:
        created = _created(pid)
    except (ProcessLookupError, pywintypes.error) as exc:
        raise RuntimeError(f"SolidWorks PID {pid} 在启动后退出。") from exc
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": pid, "created": created}), encoding="utf-8")
    tmp.replace(state)
    return pid


def managed_workers(directory: Path) -> dict:
    if os.name != "nt":
        return {}
    import pywintypes
    workers = {}
    for worker in range(1, 5):
        try:
            item = json.loads(worker_state(directory, worker).read_text(encoding="utf-8"))
            pid = item["pid"]
            if isinstance(pid, int) and pid > 0 and _created(pid) == item["created"]:
                workers[worker] = item
        except (OSError, ValueError, TypeError, KeyError, pywintypes.error):
            continue
    return workers


def managed_pids(directory: Path) -> list[int]:
    return [item["pid"] for item in managed_workers(directory).values()]
