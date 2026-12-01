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

import pythoncom
import pywintypes
from win32com.client import VARIANT
from win32com.client.dynamic import Dispatch
from win32com.shell import shell, shellcon

from .protocol import CadError

logger = logging.getLogger(__name__)
PROG_ID = "AutoCAD.Application.25.1"
DEFAULT_EXE = r"D:\game\CAD2026\Autodesk\AutoCAD 2026\acad.exe"
_jobs = Queue()
_worker_lock = Lock()
_worker = None
UNAVAILABLE = -2147221021


_BUSY_CODES = (0x80010001, 0x8001010A)


def _rejected(error):
    # AutoCAD 在命令执行中、弹窗、刚启动未就绪时会拒绝入口呼叫，此时操作并未执行，可安全重试。
    if isinstance(error, pywintypes.com_error):
        return (error.hresult & 0xffffffff) in _BUSY_CODES
    # 动态分派会把入口拒绝吞成 <unknown> 占位对象，随后访问其成员抛 AttributeError。
    return isinstance(error, AttributeError) and "<unknown>" in str(error)


def _perform(operation, args, kwargs, attempts=8):
    for attempt in range(attempts):
        try:
            return operation(*args, **kwargs)
        except Exception as error:
            if attempt == attempts - 1 or not _rejected(error):
                raise
            pythoncom.PumpWaitingMessages()
            time.sleep(0.4)
    raise CadError("AutoCAD 长时间未响应外部呼叫，请回到命令行空闲状态后重试。")


def retry_busy(operation, *args, **kwargs):
    return _perform(operation, args, kwargs)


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


def start():
    app = application(required=False)
    if app is None:
        exe = Path(os.environ.get("AUTOCAD_EXE", DEFAULT_EXE))
        if not exe.is_file():
            raise CadError(f"找不到 AutoCAD 可执行文件：{exe}")
        # 部分 stdio 客户端只传递少量环境变量，AutoCAD 许可服务需要公用数据目录。
        env = os.environ.copy()
        common = shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_APPDATA, None, 0)
        env.setdefault("PROGRAMDATA", common)
        env.setdefault("ALLUSERSPROFILE", common)
        if "SYSTEMROOT" in env:
            env.setdefault("WINDIR", env["SYSTEMROOT"])
        # AutoCAD 不能作为本服务的子进程启动：服务进程处在"退出即杀光成员"的作业对象里，
        # 子进程会继承成员身份，停服务时连用户正在编辑的图纸一起被关掉。
        # 交给 shell 启动，进程归属于 explorer，与服务生命周期彻底分离。
        try:
            Dispatch("Shell.Application").ShellExecute(str(exe), "", str(exe.parent), "open", 1)
        except Exception:
            subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if app is not None and app.GetAcadState().IsQuiescent:
                app.Visible = True
                return {"version": str(app.Version), "hwnd": int(app.HWND)}
        except AttributeError:
            # AutoCAD 可能已经注册 COM，但尚未加载应用类型信息。
            pass
        except pywintypes.com_error as error:
            if error.hresult & 0xffffffff not in (0x80010001, 0x8001010A, 0x80020003, 0x800706BA, 0x800706BE):
                raise
        pythoncom.PumpWaitingMessages()
        time.sleep(0.5)
        app = application(required=False)
    raise CadError("90 秒内未连接到可用的 AutoCAD COM。请检查启动、许可或恢复对话框。")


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
               if wanted in (os.path.normcase(doc.Name), os.path.normcase(os.path.normpath(doc.FullName)))]
    if len(matches) != 1:
        raise CadError(f"图档 {name_or_path!r} 需要唯一匹配，实际找到 {len(matches)} 个。")
    return matches[0]


def ready_document(name_or_path=None):
    deadline = time.monotonic() + 8
    while True:
        try:
            app = application()
            if app.GetAcadState().IsQuiescent:
                return app, document(app, name_or_path)
        except (pywintypes.com_error, AttributeError) as error:
            if not _rejected(error):
                raise
        if time.monotonic() >= deadline:
            raise CadError("AutoCAD 正忙，请在图档完成加载或命令结束后重试。")
        pythoncom.PumpWaitingMessages()
        time.sleep(0.25)


def coordinates(values):
    if len(values) not in (2, 3) or not all(isfinite(value) for value in values):
        raise CadError("坐标须包含两个或三个有限数。")
    return tuple(values) if len(values) == 3 else (*values, 0.0)
 

def point(values):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, coordinates(values))


def add_entity(doc, layer, method, *args):
    target = doc.Layers.Item(layer) if layer is not None else None
    entity = getattr(doc.ModelSpace, method)(*args)
    try:
        if target is not None:
            entity.Layer = target.Name
        return {"handle": str(entity.Handle), "type": str(entity.ObjectName), "layer": str(entity.Layer)}
    except pywintypes.com_error:
        entity.Delete()
        raise




