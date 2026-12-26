"""Schedule foreground SolidWorks sessions and track their process identities."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from time import time
from uuid import uuid4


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


class NoEligibleWorker(Exception):
    """Every configured slot was excluded by the caller."""


class SolidWorksWorkers:
    """Lease the primary or additional SolidWorks instances for the full lifetime of a modeling job."""

    def __init__(self, count: int):
        self.limit = count
        self.active = {}
        self.condition = asyncio.Condition()

    async def set_limit(self, count: int):
        async with self.condition:
            self.limit = count
            self.condition.notify_all()

    @asynccontextmanager
    async def lease(self, title=None, *, exclude=(), preferred=None):
        async with self.condition:
            while True:
                eligible = [i for i in range(1, self.limit + 1) if i not in exclude]
                if not eligible:
                    raise NoEligibleWorker
                available = [i for i in eligible if i not in self.active]
                if available:
                    worker = preferred if preferred in available else available[0]
                    break
                await self.condition.wait()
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
    return directory / ("primary.json" if worker == 1 else f"extra-{worker}.json")


def instance_limit(directory: Path) -> int:
    try:
        value = int((directory / "worker-limit").read_text(encoding="ascii"))
        if 1 <= value <= 4:
            return value
    except (FileNotFoundError, ValueError):
        pass
    return parallel_worker_count()


def analysis_limit(directory: Path) -> int:
    try:
        value = int((directory / "analysis-limit").read_text(encoding="ascii"))
        if 1 <= value <= 4:
            return value
    except (FileNotFoundError, ValueError):
        pass
    return 3


def save_instance_limit(directory: Path, value: int, *, analysis=False):
    directory.mkdir(parents=True, exist_ok=True)
    name = "analysis-limit" if analysis else "worker-limit"
    pending = directory / f"{name}-{uuid4().hex}.pending"
    try:
        pending.write_text(str(value), encoding="ascii")
        pending.replace(directory / name)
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


def remember_worker(directory: Path, worker: int, pid: int, created: float):
    directory.mkdir(parents=True, exist_ok=True)
    pending = directory / f"worker-{uuid4().hex}.pending"
    try:
        info = {"pid": pid, "created": created, "worker": worker, "extra": worker > 1}
        pending.write_text(json.dumps(info), encoding="utf-8")
        pending.replace(worker_state(directory, worker))
    finally:
        pending.unlink(missing_ok=True)


def launch_worker(directory: Path, worker: int, exe: Path | None):
    """Launch outside the disposable MCP process tree with normal window visibility."""
    if not exe or not exe.is_file() or exe.name.lower() != "sldworks.exe":
        raise RuntimeError("请配置 SOLIDWORKS_EXE 指向已安装的 SLDWORKS.exe。")
    directory.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen([str(exe)], cwd=exe.parent, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    created = _created(process.pid)
    remember_worker(directory, worker, process.pid, created)
    return process.pid


def managed_workers(directory: Path, processes: list[dict]) -> dict:
    """Only current-session identities from the foreground registry are eligible."""
    live = {(row["pid"], row["created"]): row for row in processes}
    workers = {}
    for worker in range(1, 5):
        try:
            item = json.loads(worker_state(directory, worker).read_text(encoding="utf-8"))
            if item["worker"] != worker or item["extra"] is not (worker > 1):
                continue
            row = live.pop((item["pid"], item["created"]), None)
            if row is not None:
                workers[worker] = row
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return workers
