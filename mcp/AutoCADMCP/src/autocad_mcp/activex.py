import asyncio
from concurrent.futures import Future
from functools import partial, wraps
import logging
from math import isfinite
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Lock, Thread
import time
import ctypes
from ctypes import wintypes

import pythoncom
import pywintypes
import win32process
from win32com.client import VARIANT
from win32com.client.dynamic import Dispatch
from win32com.shell import shell, shellcon

from .protocol import CadError

logger = logging.getLogger(__name__)
PROG_ID = "AutoCAD.Application.25.1"
# 原值（作者机器）：D:\game\CAD2026\Autodesk\AutoCAD 2026\acad.exe
DEFAULT_EXE = r"E:\AutoCad\CAD2026\AutoCAD 2026\acad.exe"
_jobs = Queue()
_worker_lock = Lock()
_worker = None
UNAVAILABLE = -2147221021


_BUSY_CODES = (0x80010001, 0x8001010A)
_STARTING_CODES = (*_BUSY_CODES, 0x80020003, 0x800706BA, 0x800706BE)


def _rejected(error):
    # AutoCAD 在命令执行中、弹窗、刚启动未就绪时会拒绝入口呼叫，此时操作并未执行，可安全重试。
    if isinstance(error, pywintypes.com_error):
        return (error.hresult & 0xffffffff) in _BUSY_CODES
    # 动态分派会把入口拒绝吞成 <unknown> 占位对象，随后访问其成员抛 AttributeError。
    return isinstance(error, AttributeError) and "<unknown>" in str(error)


def _perform(operation, args, kwargs, attempts=8, *, retry_attribute=True, lookup_only=False):
    for attempt in range(attempts):
        try:
            return operation(*args, **kwargs)
        except Exception as error:
            transient = _rejected(error) or (lookup_only and isinstance(error, AttributeError))
            if attempt == attempts - 1 or not transient or (not retry_attribute and isinstance(error, AttributeError)):
                raise
            pythoncom.PumpWaitingMessages()
            time.sleep(0.4)
    raise CadError("AutoCAD 长时间未响应外部呼叫，请回到命令行空闲状态后重试。")


def retry_busy(operation, *args, **kwargs):
    return _perform(operation, args, kwargs)


def lookup_member(obj, name):
    """Retry late-bound COM lookup only, never replay the method itself."""
    return _perform(getattr, (obj, name), {}, lookup_only=True)


def _work():
    # COM 对象及事件连接都保留在此线程，空闲时也处理 Windows 消息。
    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    except pywintypes.com_error:
        initialized = False
    else:
        initialized = True
    try:
        while True:
            try:
                job = _jobs.get(timeout=0.05)
            except Empty:
                if initialized:
                    pythoncom.PumpWaitingMessages()
                continue
            if job is None:
                break
            future, operation, args, kwargs, retry_busy = job
            if not future.set_running_or_notify_cancel():
                continue
            try:
                if not initialized:
                    raise CadError("无法初始化 AutoCAD COM 线程。")
                result = _perform(operation, args, kwargs) if retry_busy else operation(*args, **kwargs)
                future.set_result(result)
            except pywintypes.com_error as error:
                logger.debug("AutoCAD COM call failed in %s", operation.__name__, exc_info=True)
                code = error.hresult & 0xffffffff
                hints = {
                    0x80010001: "AutoCAD 正忙（命令执行中或弹出窗口），请在 AutoCAD 中按 Esc 回到命令行后重试。",
                    0x8001010A: "AutoCAD 正忙，请稍后重试。",
                    0x800706BA: "AutoCAD 连接已断开，请重新连接。",
                    0x80020005: "AutoCAD 接口参数类型不匹配。",
                    0x8002000E: "AutoCAD 接口参数数量不匹配。",
                }
                detail = error.excepinfo[2] if error.excepinfo else None
                localized = f" {detail}。" if detail and any("\u4e00" <= ch <= "\u9fff" for ch in detail) else ""
                future.set_exception(CadError(
                    f"{hints.get(code, 'AutoCAD 拒绝执行该操作，请检查对象和当前图档状态。')}"
                    f"{localized} HRESULT：0x{code:08X}。"
                ))
            except OSError as error:
                future.set_exception(CadError(f"无法访问文件或启动应用，系统错误码：{error.winerror or error.errno}。"))
            except AttributeError as error:
                module = getattr(error, "obj", None)
                if (getattr(module, "__name__", "").startswith("win32com.gen_py.")
                        and error.name in {"CLSIDToClassMap", "CLSIDToPackageMap",
                                           "VTablesToClassMap", "VTablesToPackageMap"}):
                    logger.warning("AutoCAD COM typelib cache is incomplete", exc_info=True)
                    future.set_exception(CadError("AutoCAD 的 Windows COM 类型库缓存不完整。请修复缓存后重新执行任务。"))
                else:
                    future.set_exception(error)
            except Exception as error:
                future.set_exception(error)
            if initialized:
                pythoncom.PumpWaitingMessages()
    finally:
        if initialized:
            from .events import close_all
            try:
                close_all()
            finally:
                pythoncom.CoUninitialize()


def on_sta(operation=None, *, retry_busy=False):
    if operation is None:
        return partial(on_sta, retry_busy=retry_busy)

    @wraps(operation)
    async def call(*args, **kwargs):
        global _worker
        future = Future()
        with _worker_lock:
            if _worker is None:
                _worker = Thread(target=_work, name="autocad-sta", daemon=True)
                _worker.start()
            _jobs.put((future, operation, args, kwargs, retry_busy))
        return await asyncio.wrap_future(future)

    return call


def shutdown():
    global _worker
    with _worker_lock:
        worker = _worker
        if worker is not None:
            _jobs.put(None)
            worker.join(timeout=2)
            if not worker.is_alive():
                _worker = None


def application(required=True):
    try:
        unknown = pythoncom.GetActiveObject(PROG_ID)
        return Dispatch(unknown.QueryInterface(pythoncom.IID_IDispatch))
    except pywintypes.com_error as error:
        if error.hresult != UNAVAILABLE:
            raise
        if required:
            raise CadError("尚未连接到 AutoCAD 2026，请先调用 acad_start。") from None
        return None


def launch_autocad():
    exe = Path(os.environ.get("AUTOCAD_EXE", DEFAULT_EXE))
    if not exe.is_file():
        raise CadError(f"找不到 AutoCAD 可执行文件：{exe}")
    env = os.environ.copy()
    common = shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_APPDATA, None, 0)
    env.setdefault("PROGRAMDATA", common)
    env.setdefault("ALLUSERSPROFILE", common)
    if "SYSTEMROOT" in env:
        env.setdefault("WINDIR", env["SYSTEMROOT"])

    # Keep the desktop program separate from MCP's stdio and request lifetime.
    command = [str(exe)]
    options = dict(cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return subprocess.Popen(command, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                **options)
    except PermissionError as error:
        if error.winerror != 5:
            raise
        raise CadError("MCP 宿主禁止启动独立的 AutoCAD 进程。请在桌面启动 AutoCAD 后重试。") from error


def running_autocad_processes():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    query_image = kernel32.QueryFullProcessImageNameW
    query_image.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query_image.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    process_ids = []
    for pid in win32process.EnumProcesses():
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if query_image(handle, 0, path, ctypes.byref(length)) and Path(path.value).name.casefold() == "acad.exe":
                process_ids.append(pid)
        finally:
            close_handle(handle)
    return process_ids


def is_quiescent(app):
    try:
        return bool(app.GetAcadState().IsQuiescent)
    except AttributeError as error:
        # AutoCAD can register its application before the state object's COM
        # interface is ready. Dynamic Dispatch reports this as a missing member.
        if str(error) == "GetAcadState.IsQuiescent" or _rejected(error):
            return False
        raise


def start(*, launch=True, probe=False):
    process = None
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            app = application(required=False)
            if app is None:
                if probe:
                    existing = running_autocad_processes()
                    state = "running_unavailable" if existing else "not_running"
                    return {"state": state, "process_ids": existing,
                            "executable": os.environ.get("AUTOCAD_EXE", DEFAULT_EXE)}
                if launch and process is None:
                    if running_autocad_processes():
                        raise CadError(
                            "检测到 AutoCAD 进程，但当前工程服务无法取得其 COM 自动化对象。"
                            "请等待 AutoCAD 完成启动，并检查 Windows 会话和权限级别。"
                        )
                    process = launch_autocad()
                elif process is not None and (exit_code := process.poll()) not in (None, 0):
                    raise CadError(f"AutoCAD 启动后提前退出（退出码 0x{exit_code & 0xffffffff:08X}）。"
                                   "请直接打开 AutoCAD 检查启动提示。")
            elif is_quiescent(app):
                app.Visible = True
                return {"version": str(app.Version), "hwnd": int(app.HWND)}
        except AttributeError as error:
            if not _rejected(error):
                raise
        except pywintypes.com_error as error:
            if error.hresult & 0xffffffff not in _STARTING_CODES:
                raise
        if probe:
            return {"state": "starting"}
        pythoncom.PumpWaitingMessages()
        time.sleep(0.5)
    hint = f"（启动进程 PID {process.pid}）" if process is not None else ""
    raise CadError(f"AutoCAD 90 秒内未就绪{hint}。请检查 AutoCAD 窗口中的许可、恢复或启动提示。")


def file_path(value, extension, must_exist=False):
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != extension:
        raise CadError(f"请输入 {extension} 文件的绝对路径。")
    path = path.resolve()
    if must_exist and not path.is_file():
        raise CadError(f"找不到文件：{path}")
    return path


def document_info(doc):
    return {"name": str(doc.Name), "path": str(doc.FullName) if str(doc.Path or "").strip() and str(doc.FullName or "").strip() else None,
            "saved": bool(doc.Saved), "read_only": bool(doc.ReadOnly)}


def set_property(obj, member, value):
    # 直接调用属性写入，保留动态代理可能吞掉的 COM 错误码。
    dispatch = obj._oleobj_
    identifier = dispatch.GetIDsOfNames(0, member)
    dispatch.Invoke(identifier, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, value)


def open_documents(app):
    documents = app.Documents
    return [documents.Item(index) for index in range(int(documents.Count))]


def document(app, name_or_path=None):
    if name_or_path is None:
        active = app.ActiveDocument if app.Documents.Count else None
        if active is None:
            raise CadError("当前没有活动图档，请先打开或激活一个图档。")
        return active
    wanted = os.path.normcase(os.path.normpath(name_or_path))
    matches = [doc for doc in open_documents(app)
               if wanted == os.path.normcase(doc.Name)
               or wanted == os.path.normcase(os.path.normpath(doc.FullName))]
    if len(matches) != 1:
        raise CadError(f"图档 {name_or_path!r} 需要唯一匹配，实际找到 {len(matches)} 个。")
    return matches[0]


def _wait_ready(resolve):
    deadline = time.monotonic() + 8
    while True:
        try:
            app = application()
            if is_quiescent(app):
                return resolve(app)
        except (pywintypes.com_error, AttributeError) as error:
            if not (_rejected(error) or str(error) in ("Item.Name", "Item.FullName")):
                raise
        if time.monotonic() >= deadline:
            raise CadError("AutoCAD 正忙，请在图档完成加载或命令结束后重试。")
        pythoncom.PumpWaitingMessages()
        time.sleep(0.25)


def ready_application():
    return _wait_ready(lambda app: app)


def ready_document(name_or_path=None):
    return _wait_ready(lambda app: (app, document(app, name_or_path)))


def coordinates(values):
    if len(values) not in (2, 3) or not all(isfinite(value) for value in values):
        raise CadError("坐标须包含两个或三个有限数。")
    return tuple(values) if len(values) == 3 else (*values, 0.0)
 

def point(values):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, coordinates(values))


def add_entity(doc, layer, method, *args, properties=None, configure=None):
    target = retry_busy(lambda: str(doc.Layers.Item(layer).Name)) if layer is not None else None
    # Dynamic dispatch can temporarily hide members during startup. Resolve
    # the callable separately so a failed lookup never replays a geometry write.
    create = _perform(lambda: getattr(doc.ModelSpace, method), (), {}, lookup_only=True)
    # A COM call rejected before execution can be retried without adding a second entity.
    entity = _perform(create, args, {}, retry_attribute=False)
    try:
        for name, value in (properties or {}).items():
            retry_busy(set_property, entity, name, value)
        if configure is not None:
            configure(entity)
        if target is not None:
            retry_busy(set_property, entity, "Layer", target)
        return retry_busy(lambda: {"handle": str(entity.Handle), "type": str(entity.ObjectName), "layer": str(entity.Layer)})
    except Exception:
        try:
            entity.Delete()
        except (AttributeError, pywintypes.com_error):
            logger.warning("Could not remove an unconfirmed AutoCAD entity", exc_info=True)
        raise




