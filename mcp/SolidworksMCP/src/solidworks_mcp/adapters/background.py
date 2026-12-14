"""Bind only to the private SolidWorks process started by the workbench."""
import asyncio
import os
import time

import pythoncom
import pywintypes
import win32api
import win32event
from win32com.client.dynamic import Dispatch


def _application(pid):
    rot = pythoncom.GetRunningObjectTable()
    ctx = pythoncom.CreateBindCtx(0)
    names = {f"SolidWorks_PID_{pid}", f"SolidWorks_LaunchComplete_PID_{pid}"}
    for moniker in rot:
        try:
            if moniker.GetDisplayName(ctx, None) in names:
                app = Dispatch(rot.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
                app._FlagAsMethod("GetProcessID")
                if app.GetProcessID() == pid:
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
                raise ConnectionError(f"Background SolidWorks PID {pid} exited before registering COM")
            app = _application(pid)
            if app is not None:
                if app.Visible:
                    raise RuntimeError(f"SolidWorks PID {pid} is interactive, refusing to hide it")
                return app
            await asyncio.sleep(.4)
        raise TimeoutError(f"Cannot connect to background SolidWorks PID {pid}")
    finally:
        process.Close()
