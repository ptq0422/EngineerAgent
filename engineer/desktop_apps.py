"""Inspect and launch the Windows desktop applications without opening documents."""

import asyncio
import csv
import io
import os
import re
import subprocess
from pathlib import Path

from starlette.exceptions import HTTPException

if os.name == "nt":
    import winreg
    try:
        import pythoncom
        import pywintypes
        import win32com.client
    except ImportError:
        pythoncom = None

APPS = {
    "cad": ("acad.exe", "AutoCAD.Application.25.1", "AUTOCAD_EXE"),
    "wps": ("wps.exe", "KWPS.Application", "WPS_EXE"),
    "solidworks": ("sldworks.exe", "SldWorks.Application", "SOLIDWORKS_EXE"),
}
_launch_lock = asyncio.Lock()
_launches = {}


def registry_value(root, key):
    try:
        with winreg.OpenKey(root, key) as handle:
            return winreg.QueryValueEx(handle, None)[0]
    except OSError:
        return ""


def executable(app):
    if os.name != "nt":
        return None
    filename, prog_id, env = APPS[app]
    clsid = registry_value(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\CLSID")
    candidates = [
        os.getenv(env, ""),
        r"D:\autocad\AutoCAD 2026\acad.exe" if app == "cad" else "",
        *(registry_value(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{filename}")
          for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)),
        registry_value(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32") if clsid else "",
    ]
    for raw in candidates:
        match = re.match(r'^\s*"?([^"]*?\.exe)(?:"|\s|$)', os.path.expandvars(raw), re.I)
        if match:
            path = Path(match[1])
            if path.is_absolute() and path.name.casefold() == filename and path.is_file():
                return path
    return None


def running_apps():
    response = subprocess.run(
        [str(Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"), "/FO", "CSV", "/NH"],
        capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    return {row[0].casefold() for row in csv.reader(io.StringIO(response.stdout.decode("mbcs", errors="replace"))) if row}


def inspect_all():
    if os.name != "nt":
        return {key: {"state": "unavailable", "canStart": False} for key in APPS}
    running = running_apps()
    if pythoncom:
        pythoncom.CoInitialize()
    try:
        result = {}
        for key, (filename, prog_id, _) in APPS.items():
            can_start = executable(key) is not None
            connected = False
            if pythoncom:
                try:
                    app = win32com.client.GetActiveObject(prog_id)
                    if key == "cad":
                        connected = bool(app.GetAcadState().IsQuiescent)
                    elif key == "wps":
                        connected = app.Documents.Count >= 0
                    else:
                        revision = app.RevisionNumber
                        connected = bool(revision() if callable(revision) else revision)
                except (pywintypes.com_error, AttributeError, TypeError):
                    pass
                finally:
                    app = None
            starting = key in _launches and _launches[key].poll() is None
            state = ("connected" if connected else "running" if filename in running
                     else "starting" if starting else "stopped" if can_start else "unavailable")
            result[key] = {"state": state, "canStart": can_start and state in {"stopped", "unavailable"}}
        return result
    finally:
        if pythoncom:
            pythoncom.CoUninitialize()


async def desktop_apps(body, start_solidworks):
    async with _launch_lock:
        states = await asyncio.to_thread(inspect_all)
        if body.app and states[body.app]["canStart"]:
            if body.app == "solidworks":
                await start_solidworks()
                states[body.app] = {"state": "starting", "canStart": False}
                return {"apps": states}
            path = executable(body.app)
            if path is None:
                raise HTTPException(409, "未找到桌面软件的安装位置。")
            try:
                _launches[body.app] = subprocess.Popen(
                    [str(path)], cwd=path.parent, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise HTTPException(502, f"桌面软件启动失败（Windows 错误 {exc.winerror or exc.errno}）。") from exc
            states[body.app] = {"state": "starting", "canStart": False}
        return {"apps": states}
