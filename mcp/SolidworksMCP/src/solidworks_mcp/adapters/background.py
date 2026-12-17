"""Bind only to the private SolidWorks process started by the workbench."""
import asyncio
import os
import re
import subprocess
import time

import pythoncom
import pywintypes
import win32api
import win32event
from win32com.client.dynamic import Dispatch
from win32com.client import GetActiveObject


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


def _visible_application(excluded):
    try:
        app = Dispatch(GetActiveObject("SldWorks.Application"))
        app._FlagAsMethod("GetProcessID")
        if app.Visible and app.GetProcessID() not in excluded:
            return app
    except pywintypes.com_error:
        pass
    for pid, rot, moniker in _registered_applications():
        if pid in excluded:
            continue
        try:
            app = _bind(pid, rot, moniker)
            if app is not None and app.Visible:
                return app
        except pywintypes.com_error:
            continue
    return None


async def acquire_foreground(executable):
    """Never attach an interactive client to an invisible modeling worker."""
    excluded = {int(value) for value in os.getenv("ENGINEER_SW_EXCLUDED_PIDS", "").split(",") if value.isdigit()}
    app = _visible_application(excluded)
    if app is not None:
        return app
    if not executable:
        raise ConnectionError("No visible SolidWorks session. Open the desktop application to connect in foreground mode.")
    subprocess.Popen([executable], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        if (app := _visible_application(excluded)) is not None:
            return app
        await asyncio.sleep(.4)
    raise TimeoutError("The visible SolidWorks session did not register its COM application")


async def acquire():
    pid = int(os.environ["ENGINEER_SW_INSTANCE"])
    deadline = time.monotonic() + 100
    process = win32api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    try:
        while time.monotonic() < deadline:
            if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_OBJECT_0:
                raise ConnectionError(f"Background SolidWorks PID {pid} exited before registering COM")
            app = _application(pid)
            if app is not None:
                # Only the executable launched for this worker can match this PID.
                # A full SolidWorks session may report Visible during startup.
                return app
            await asyncio.sleep(.4)
        raise TimeoutError(f"Cannot connect to background SolidWorks PID {pid}")
    finally:
        process.Close()
