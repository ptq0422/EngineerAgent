"""Own foreground launches and retire only workbench-created extra instances."""

import asyncio
import ctypes
import logging
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import time
from typing import Literal

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from solidworks_background import (LAST_USED, SOLIDWORKS_SESSIONS, _created, analysis_limit, launch_worker,
                                   managed_workers, remember_worker, save_instance_limit)

logger = logging.getLogger(__name__)


class SolidWorksInstanceRequest(BaseModel):
    action: Literal["list", "limit", "analysis-limit"] = "list"
    limit: int | None = Field(default=None, ge=1, le=4)


@contextmanager
def _com():
    import pythoncom
    pythoncom.CoInitialize()
    try:
        yield pythoncom
    finally:
        pythoncom.CoUninitialize()


def _windows():
    import win32gui
    import win32process
    windows = {}

    def collect(hwnd, _data):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if title and win32gui.GetClassName(hwnd).startswith("Afx:"):
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                windows.setdefault(pid, hwnd)

    win32gui.EnumWindows(collect, None)
    return windows


def _processes():
    if os.name != "nt":
        return []
    import pywintypes
    import win32com.client

    session = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise OSError("Cannot identify the current Windows session")
    windows = _windows()
    result = []

    def pids():
        wmi = win32com.client.GetObject("winmgmts:")
        return [int(process.ProcessId) for process in wmi.ExecQuery(
            "SELECT ProcessId, SessionId FROM Win32_Process WHERE Name='SLDWORKS.exe'"
        ) if int(process.SessionId) == session.value]

    with _com():
        process_ids = pids()
    for pid in process_ids:
        try:
            result.append({"pid": pid, "created": _created(pid), "visible": pid in windows})
        except ProcessLookupError:
            continue
        except pywintypes.error as exc:
            if exc.winerror != 87:  # An inaccessible process may still be running.
                raise OSError(f"无法确认 SolidWorks PID {pid} 的状态。") from exc
    return result


def _snapshot(directory):
    processes = _processes()
    workers = managed_workers(directory, processes)
    if 1 not in workers:
        candidates = [row for row in processes if row not in workers.values()]
        if candidates:
            workers[1] = min(candidates, key=lambda row: (not row["visible"], row["created"]))
    return processes, workers


def _ensure_instance(directory, worker, exe, limit):
    _, workers = _snapshot(directory)
    primary = workers.get(1)
    if primary:
        primary_pid = primary["pid"]
        remember_worker(directory, 1, primary_pid, primary["created"])
    else:
        primary_pid = launch_worker(directory, 1, exe)
    if worker == 1:
        return primary_pid
    if worker in workers:
        return workers[worker]["pid"]
    if worker > limit or 1 + sum(i > 1 for i in workers) >= limit:
        raise HTTPException(409, "SolidWorks 已达到并行实例上限，请等待空闲实例回收。")
    return launch_worker(directory, worker, exe)


def _close_application(directory, worker, pid, created):
    import pywintypes
    import win32api
    import win32event
    from win32com.client.dynamic import Dispatch

    row = managed_workers(directory, _processes()).get(worker)
    if worker <= 1 or not row or (row["pid"], row["created"]) != (pid, created):
        return "gone"
    try:
        handle = win32api.OpenProcess(0x00100000, False, pid)
    except pywintypes.error as exc:
        return "gone" if exc.winerror == 87 else "unavailable"
    try:
        with _com() as pythoncom:
            rot = pythoncom.GetRunningObjectTable()
            ctx = pythoncom.CreateBindCtx(0)
            app = None
            for moniker in rot:
                try:
                    name = moniker.GetDisplayName(ctx, None)
                    if not re.fullmatch(rf"SolidWorks_(?:LaunchComplete_)?PID_{pid}", name):
                        continue
                    candidate = Dispatch(rot.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
                    candidate._FlagAsMethod("GetProcessID")
                    if candidate.GetProcessID() == pid:
                        app = candidate
                        break
                except pywintypes.com_error:
                    continue
            if app is None:
                return "unavailable"
            try:
                app._FlagAsMethod("GetDocumentCount", "GetDocuments", "ExitApp")
                count = app.GetDocumentCount()
                raw = app.GetDocuments() if count else ()
                docs = raw if isinstance(raw, (list, tuple)) else [raw] if raw is not None else []
                if len(docs) != count:
                    return "unavailable"
                for doc in docs:
                    model = Dispatch(doc)
                    model._FlagAsMethod("GetSaveFlag", "GetPathName")
                    if not model.GetPathName() or model.GetSaveFlag() not in (False,):
                        return "unsaved"
                if _created(pid) != created:
                    return "gone"
                app.ExitApp()
            except (ProcessLookupError, pywintypes.com_error):
                if win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0:
                    return "closed"
                return "unavailable"
        return "closed" if win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0 else "requested"
    finally:
        handle.Close()


def _close_in_helper(directory, worker, pid, created):
    # A blocked COM call must not hang the web service or hold a worker forever.
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(directory), str(worker),
                                 str(pid), str(created)], capture_output=True, encoding="utf-8", errors="replace",
                                timeout=14, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.stdout.strip() if result.returncode == 0 else "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"


class SolidWorksInstances:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.start_lock = asyncio.Lock()
        self.requested = {}
        self.attempted = {}

    async def ensure(self, directory, worker, exe, pool):
        if worker != 1 and (worker not in range(2, 5) or worker not in pool.active):
            raise HTTPException(409, "额外 SolidWorks 实例只能由并行任务申请。")
        async with self.start_lock:
            launch = asyncio.create_task(asyncio.to_thread(_ensure_instance, directory, worker, exe, pool.limit))
            try:
                pid = await asyncio.shield(launch)
            except asyncio.CancelledError:
                # Keep the lock until a cancelled launch has registered its identity.
                await asyncio.gather(launch, return_exceptions=True)
                raise
            except (OSError, RuntimeError) as exc:
                raise HTTPException(503, f"无法连接或启动前台 SolidWorks。{exc}") from exc
            if any(key[0] == pid and time() - at < 30 for key, at in self.requested.items()):
                raise HTTPException(409, "额外 SolidWorks 实例正在关闭，请稍后重试。")
            return pid

    async def list(self, directory, pool):
        async with self.start_lock:
            processes, managed = await asyncio.to_thread(_snapshot, directory)
        by_identity = {(item["pid"], item["created"]): worker for worker, item in managed.items()}
        identities = {(row["pid"], row["created"]) for row in processes}
        self.requested = {key: value for key, value in self.requested.items() if key in identities and time() - value < 30}
        self.attempted = {key: value for key, value in self.attempted.items() if key in identities}
        rows = []
        for row in processes:
            worker = by_identity.get((row["pid"], row["created"]))
            session = SOLIDWORKS_SESSIONS.get(worker)
            title = pool.active.get(worker) or (session or {}).get("task")
            state = ("busy" if title else "closing" if (row["pid"], row["created"]) in self.requested else
                     "idle" if worker else "external")
            idle = max(0, int(time() - LAST_USED.get(worker, row["created"]))) if state == "idle" else None
            rows.append({**row, "worker": worker, "task": title, "state": state, "idleSeconds": idle})
        return {"limit": pool.limit, "analysisLimit": analysis_limit(directory),
                "instances": sorted(rows, key=lambda row: (row["worker"] is None, row["worker"] or row["pid"]))}

    async def reclaim(self, directory, rows, pool, connections):
        for row in rows:
            worker = row["worker"]
            if not worker or worker <= 1 or row["state"] != "idle":
                continue
            identity = (row["pid"], row["created"])
            if worker <= pool.limit and row["idleSeconds"] < 120:
                continue
            if time() - self.attempted.get(identity, 0) < 90:
                continue
            lock = connections[worker]
            if lock.locked() or worker in pool.active:
                continue
            async with lock:
                self.attempted[identity] = time()
                status = await asyncio.to_thread(_close_in_helper, directory, worker, *identity)
                if status == "requested":
                    self.requested[identity] = time()
                elif status not in ("closed", "gone"):
                    logger.info("Retained extra SolidWorks PID %s (%s)", row["pid"], status)

    async def request(self, body, directory, pool, connections):
        if body.action == "list":
            return await self.list(directory, pool)
        if body.action == "analysis-limit" and body.limit is not None:
            await asyncio.to_thread(save_instance_limit, directory, body.limit, analysis=True)
            return await self.list(directory, pool)
        if body.action != "limit" or body.limit is None:
            raise HTTPException(422, "请选择 1–4 个并行实例。")
        async with self.lock:
            await asyncio.to_thread(save_instance_limit, directory, body.limit)
            await pool.set_limit(body.limit)
            snapshot = await self.list(directory, pool)
            await self.reclaim(directory, [row for row in snapshot["instances"] if (row["worker"] or 0) > body.limit],
                               pool, connections)
            return await self.list(directory, pool)

    async def maintain(self, directory, pool, connections):
        while True:
            await asyncio.sleep(20)
            try:
                async with self.lock:
                    snapshot = await self.list(directory, pool)
                    await self.reclaim(directory, snapshot["instances"], pool, connections)
            except Exception:
                logger.debug("Could not reclaim idle SolidWorks instances", exc_info=True)


if __name__ == "__main__":
    print(_close_application(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])))
