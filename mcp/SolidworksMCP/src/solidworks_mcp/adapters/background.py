"""Bind to the exact foreground SolidWorks process chosen by the workbench."""
import asyncio
import os
import re
import time

import pythoncom
import pywintypes
import win32api
import win32event
from win32com.client.dynamic import Dispatch


def _registered_applications():
    rot = pythoncom.GetRunningObjectTable()
    ctx = pythoncom.CreateBindCtx(0)
    for moniker in rot:
        try:
            name = moniker.GetDisplayName(ctx, None)
            match = re.fullmatch(r"SolidWorks_(?:LaunchComplete_)?PID_(\d+)", name)
            if match:
                yield int(match[1]), rot, moniker
        except pywintypes.com_error:
            continue


def _bind(pid, rot, moniker):
    app = Dispatch(rot.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
    app._FlagAsMethod("GetProcessID")
    return app if app.GetProcessID() == pid else None


def _application(pid):
    for registered_pid, rot, moniker in _registered_applications():
        if registered_pid == pid:
            try:
                if app := _bind(pid, rot, moniker):
                    return app
            except pywintypes.com_error:
                continue
    return None


async def acquire():
    pid = int(os.environ["ENGINEER_SW_INSTANCE"])
    deadline = time.monotonic() + 100
    process = win32api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    try:
        while time.monotonic() < deadline:
            if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_OBJECT_0:
                raise ConnectionError(f"SolidWorks PID {pid} exited before registering COM")
            app = _application(pid)
            if app is not None:
                return app
            await asyncio.sleep(.4)
        raise TimeoutError(f"Cannot connect to SolidWorks PID {pid}")
    finally:
        process.Close()
