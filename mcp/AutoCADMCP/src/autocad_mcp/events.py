from collections import deque
from dataclasses import dataclass, field
from time import time
from uuid import uuid4

import winerror
from win32com.client import WithEvents, gencache
from win32com.server.exception import COMException

from . import activex as cad
from .protocol import CadError, mcp

_CAPACITY = 512
_subscriptions = {}


@dataclass
class Subscription:
    drawing: str
    events: deque = field(default_factory=lambda: deque(maxlen=_CAPACITY))
    cursor: int = 0
    closed: bool = False
    sink: object = None

    def record(self, kind, value=None):
        self.cursor += 1
        self.events.append({"cursor": self.cursor, "event": kind, "value": value,
                            "timestamp": time()})

    def notify(self, kind, value=None):
        self.record(kind, value)
        # 事件为只读通知。令 AutoCAD 忽略默认返回值，避免外部接收器确认时触发服务端异常。
        raise COMException(scode=winerror.DISP_E_MEMBERNOTFOUND)


def close_all():
    for subscription in _subscriptions.values():
        try:
            subscription.sink.close()
        except cad.pywintypes.com_error:
            pass
    _subscriptions.clear()


def _subscription(identifier):
    try:
        return _subscriptions[identifier]
    except KeyError:
        raise CadError("未找到该事件订阅，请重新订阅。") from None


@mcp.tool()
@cad.on_sta
def event_subscribe(drawing: str | None = None) -> dict:
    """订阅一个已打开图档的事件。返回订阅标识和初始读取游标。"""
    if len(_subscriptions) >= 16:
        raise CadError("最多可同时保留 16 个订阅，请取消闲置订阅。")
    doc = cad.document(cad.application(), drawing)
    subscription = Subscription(str(doc.Name))

    class DrawingEvents:
        def OnActivate(self):
            subscription.notify("图档激活")

        def OnDeactivate(self):
            subscription.notify("图档停用")

        def OnBeginClose(self):
            subscription.closed = True
            subscription.notify("图档关闭")

        def OnEndSave(self, filename):
            subscription.notify("图档保存", str(filename))

        def OnBeginCommand(self, name):
            subscription.notify("命令开始", str(name))

        def OnEndCommand(self, name):
            subscription.notify("命令结束", str(name))

        def OnObjectAdded(self, entity):
            subscription.notify("实体新增")

        def OnObjectModified(self, entity):
            subscription.notify("实体修改")

        def OnObjectErased(self, object_id):
            subscription.notify("实体删除", str(object_id))

    subscription.sink = WithEvents(gencache.EnsureDispatch(doc._oleobj_), DrawingEvents)
    identifier = uuid4().hex
    _subscriptions[identifier] = subscription
    return {"subscription_id": identifier, "drawing": subscription.drawing, "cursor": 0}


@mcp.tool()
@cad.on_sta
def event_read(subscription_id: str, cursor: int = 0, limit: int = 50) -> dict:
    """按游标读取订阅事件。游标超出缓冲区时返回丢失数量和最早可用事件。"""
    subscription = _subscription(subscription_id)
    if not 0 <= cursor <= subscription.cursor or not 1 <= limit <= 200:
        raise CadError("游标超出该订阅范围，或读取数量不在 1 至 200 之间。")
    first = subscription.events[0]["cursor"] if subscription.events else 1
    dropped = max(0, first - cursor - 1)
    events = [event for event in subscription.events if event["cursor"] > cursor][:limit]
    result = {"events": events, "cursor": events[-1]["cursor"] if events else cursor,
              "dropped": dropped, "closed": subscription.closed}
    if dropped:
        result["warning"] = f"游标已过期，早期的 {dropped} 条事件已移出缓冲区。"
    return result


@mcp.tool()
@cad.on_sta
def event_unsubscribe(subscription_id: str) -> dict:
    """取消订阅并释放事件连接。"""
    subscription = _subscription(subscription_id)
    try:
        subscription.sink.close()
    except cad.pywintypes.com_error:
        if not subscription.closed:
            raise
    finally:
        del _subscriptions[subscription_id]
    return {"closed": True}


