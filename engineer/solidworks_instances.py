"""Discover and gracefully close SolidWorks in the current Windows session."""

import asyncio
import ctypes
import json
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

from solidworks_background import LAST_USED, SOLIDWORKS_SESSIONS, _created, managed_workers, save_instance_limit

logger = logging.getLogger(__name__)


class SolidWorksInstanceRequest(BaseModel):
    action: Literal["list", "limit", "reclaim", "close"] = "list"
    limit: int | None = Field(default=None, ge=1, le=4)
    pid: int | None = Field(default=None, gt=0)
    created: float | None = Field(default=None, gt=0, allow_inf_nan=False)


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
        except (ProcessLookupError, pywintypes.error):
            continue  # The process may have exited during enumeration.
    return result


def _close_application(pid, created, allow_window):
    import pywintypes
    import win32api
    import win32con
    import win32event
    import win32gui
    import win32process
    from win32com.client.dynamic import Dispatch

    if not any(row["pid"] == pid and row["created"] == created for row in _processes()):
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
                hwnd = _windows().get(pid) if allow_window else None
                if hwnd and _created(pid) == created and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    return "requested"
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


def _close_in_helper(pid, created, allow_window):
    # A blocked COM call must not hang the web service or hold a worker forever.
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(pid), str(created),
                                 "window" if allow_window else "com"], capture_output=True, encoding="utf-8", errors="replace",
                                timeout=14, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.stdout.strip() if result.returncode == 0 else "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"


MESSAGES = {
    "gone": "该 SolidWorks 实例已退出。",
    "closed": "SolidWorks 实例已关闭。",
    "requested": "已发送关闭请求，请留意 SolidWorks 的保存提示。",
    "unsaved": "实例有未保存的文档，请先在 SolidWorks 中保存或关闭文档。",
    "unavailable": "无法确认实例可安全关闭，请在 SolidWorks 中手动退出。",
    "busy": "该实例正在执行工作台任务，请等待任务结束。",
}


class SolidWorksInstances:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.requested = {}
        self.attempted = {}

    async def list(self, directory, pool):
        processes, managed = await asyncio.gather(asyncio.to_thread(_processes),
                                                  asyncio.to_thread(managed_workers, directory))
        by_identity = {(item["pid"], item["created"]): worker for worker, item in managed.items()}
        identities = {(row["pid"], row["created"]) for row in processes}
        self.requested = {key: value for key, value in self.requested.items() if key in identities and time() - value < 30}
        self.attempted = {key: value for key, value in self.attempted.items() if key in identities}
        rows = []
        for row in processes:
            worker = by_identity.get((row["pid"], row["created"]))
            session = SOLIDWORKS_SESSIONS.get(worker) if worker else SOLIDWORKS_SESSIONS.get(0)
            # A foreground connection may still be negotiating its PID.
            if not worker and session and session.get("pid") not in (None, row["pid"]):
                session = None
            title = pool.active.get(worker) or (session or {}).get("task")
            state = ("busy" if title else "closing" if (row["pid"], row["created"]) in self.requested else
                     "idle" if worker else "external")
            idle = max(0, int(time() - LAST_USED.get(worker, row["created"]))) if state == "idle" else None
            rows.append({**row, "worker": worker, "task": title, "state": state, "idleSeconds": idle})
        return {"limit": pool.limit, "instances": sorted(rows, key=lambda row: (row["worker"] is None, row["worker"] or row["pid"]))}

    async def close(self, row, pool, connections, *, manual):
        if row["state"] == "closing":
            return "requested"
        worker = row["worker"]
        lock = connections[worker or 0]
        if lock.locked() or worker in pool.active:
            return "busy"
        async with lock:
            identity = (row["pid"], row["created"])
            status = await asyncio.to_thread(_close_in_helper, *identity, manual)
            if status == "requested":
                self.requested[identity] = time()
            return status if status in MESSAGES else "unavailable"

    async def reclaim(self, rows, pool, connections, *, automatic=False):
        results = []
        for row in rows:
            if row["state"] != "idle":
                continue
            identity = (row["pid"], row["created"])
            if automatic and (row["worker"] <= pool.limit and row["idleSeconds"] < 120
                              or time() - self.attempted.get(identity, 0) < 90):
                continue
            self.attempted[identity] = time()
            status = await self.close(row, pool, connections, manual=False)
            results.append({"pid": row["pid"], "status": status, "message": MESSAGES[status]})
        return results

    async def request(self, body, directory, pool, connections):
        if body.action == "list":
            return await self.list(directory, pool)
        async with self.lock:
            snapshot = await self.list(directory, pool)
            if body.action == "limit":
                if body.limit is None:
                    raise HTTPException(422, "请选择 1–4 个后台实例。")
                await asyncio.to_thread(save_instance_limit, directory, body.limit)
                await pool.set_limit(body.limit)
                results = await self.reclaim([row for row in snapshot["instances"] if row["worker"] and row["worker"] > body.limit],
                                             pool, connections)
            elif body.action == "reclaim":
                results = await self.reclaim(snapshot["instances"], pool, connections)
            else:
                row = next((row for row in snapshot["instances"] if row["pid"] == body.pid and row["created"] == body.created), None)
                if row is None:
                    raise HTTPException(404, "实例已退出或发生变化，请刷新列表。")
                status = await self.close(row, pool, connections, manual=True)
                if status in {"busy", "unsaved", "unavailable"}:
                    raise HTTPException(409, MESSAGES[status])
                results = [{"pid": row["pid"], "status": status, "message": MESSAGES[status]}]
            return {**await self.list(directory, pool), "results": results}

    async def maintain(self, directory, pool, connections):
        while True:
            await asyncio.sleep(20)
            try:
                async with self.lock:
                    snapshot = await self.list(directory, pool)
                    await self.reclaim(snapshot["instances"], pool, connections, automatic=True)
            except Exception:
                # Management can be unavailable while the Windows session is changing.
                logger.debug("Could not reclaim idle SolidWorks instances", exc_info=True)


if __name__ == "__main__":
    print(_close_application(int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "window"))
