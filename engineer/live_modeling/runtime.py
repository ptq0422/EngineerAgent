"""Serial command loop. Release the shared SolidWorks worker between bursts."""
import asyncio
import json
import logging
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, StreamingResponse
from starlette.routing import Route

from solidworks_background import solidworks_task
from solidworks_tools import fetch_catalog
from .agent import Turn
from .document import Part

log = logging.getLogger(__name__)


class Request(BaseModel):
    user_id: UUID
    action: Literal["start", "send", "stop", "close"]
    session: UUID | None = None
    text: str = Field(default="", max_length=4000)


class Session:
    def __init__(self, host, owner):
        self.host = host
        self.owner = owner
        self.id = uuid4()
        self.part = Part(host.folder / self.id.hex, host.tool, self.publish)
        self.queue = asyncio.Queue(maxsize=16)
        self.changed = asyncio.Event()
        self.status = "正在准备建模环境…"
        self.busy = True
        self.closed = False
        self.failed = False
        self.turn = None
        self.seen = monotonic()
        self.worker = None
        self.generation = 0

    def publish(self, status=None):
        if status is not None:
            self.status = status
        self.changed.set()
        self.changed = asyncio.Event()

    def state(self):
        return dict(session=str(self.id), status=self.status, busy=self.busy,
                    mesh=self.part.mesh, failed=self.failed)

    def stop(self):
        self.generation += 1
        while not self.queue.empty():
            self.queue.get_nowait()
        if self.turn:
            self.turn.stop()
            self.publish("正在停止…")
        elif self.part.history:
            self.busy = False
            self.publish("已停止")

    async def events(self):
        while not self.closed:
            self.seen = monotonic()
            changed = self.changed
            yield "data: " + json.dumps(self.state(), ensure_ascii=False) + "\n\n"
            if self.failed:
                return
            try:
                await asyncio.wait_for(changed.wait(), 12)
            except TimeoutError:
                pass

    async def execute(self, text):
        self.busy = True
        self.publish("正在更新模型…")
        try:
            if text in ("撤销", "撤销上一步", "回到上一步", "undo", "恢复", "重做", "redo"):
                await self.part.move(1 if text in ("恢复", "重做", "redo") else -1)
            elif text in ("保存", "save"):
                await self.part.save()
            else:
                self.turn = Turn(self.part)
                await self.turn.run(text)
            self.status = "已保存" if text in ("保存", "save") else ""
        except Exception as exc:
            stopped = isinstance(exc, InterruptedError)
            if not stopped:
                log.warning("Live part command failed", exc_info=True)
            message = "已停止" if stopped else str(getattr(exc, "detail", None) or exc or "操作失败")[:96]
            if self.part.dirty or self.part.mesh != self.part.head.mesh or not self.part.bound:
                self.publish("正在恢复上一版本…")
                await self.part.restore(self.part.head)
                message += "，已恢复上一版本"
            self.status = message
            # A queued relative edit must not target a different result.
            if not stopped:
                while not self.queue.empty():
                    self.queue.get_nowait()
        finally:
            self.turn = None
            self.busy = not self.queue.empty()
            self.publish()

    async def run(self):
        try:
            command = ""
            while not self.closed:
                try:
                    if command is None:
                        command = await asyncio.wait_for(self.queue.get(), 15)
                    if self.closed:
                        break
                    self.busy = True
                    self.publish("正在连接 SolidWorks…")
                    with solidworks_task("实时建模"):
                        async with self.host.workers.lease("实时建模", preferred=self.worker) as worker:
                            if self.closed:
                                break
                            self.worker = worker
                            async with self.host.service("solidworks", solidworks_worker=worker) as client:
                                self.part.client = client
                                self.part.catalog = await fetch_catalog(client)
                                try:
                                    if self.closed:
                                        break
                                    self.publish("正在打开零件…" if self.part.history else "正在创建零件…")
                                    await self.part.connect()
                                    if not command:
                                        self.busy = not self.queue.empty()
                                        self.publish("")
                                    while not self.closed:
                                        if command and command[0] == self.generation:
                                            await self.execute(command[1])
                                        elif command:
                                            self.busy = not self.queue.empty()
                                            self.publish("已停止")
                                        command = None
                                        try:
                                            command = await asyncio.wait_for(self.queue.get(), 45)
                                        except TimeoutError:
                                            break
                                finally:
                                    await self.part.close()
                except TimeoutError:
                    if self.busy:
                        raise
                    if monotonic() - self.seen > 90:
                        break
        except Exception as exc:
            log.exception("Live session failed")
            self.failed = True
            self.busy = False
            self.publish(str(getattr(exc, "detail", None) or "建模连接失败，请重新连接")[:96])
            await asyncio.sleep(60)
        finally:
            self.closed = True
            self.publish()
            self.host.sessions.pop(self.id, None)


class LiveModeling:
    def __init__(self, folder, workers, service, tool, authorize):
        self.folder, self.workers = folder, workers
        self.service, self.tool, self.authorize = service, tool, authorize
        self.sessions = {}

    def lookup(self, key, owner):
        session = self.sessions.get(key)
        if not session or str(session.owner) != str(owner) or session.closed:
            raise HTTPException(404, "实时建模会话已结束")
        return session

    async def control(self, body):
        if body.action == "start":
            if len(self.sessions) >= 16:
                raise HTTPException(429, "实时建模会话已满")
            s = Session(self, body.user_id)
            self.sessions[s.id] = s
            s.job = asyncio.create_task(s.run())
        else:
            s = self.lookup(body.session, body.user_id)
            text = body.text.strip()
            if body.action in ("close", "stop") or text in ("停止", "停一下", "取消", "stop"):
                s.stop()
                if body.action == "close":
                    s.closed = True
                    s.queue.put_nowait("")
                    s.publish()
            elif not text or s.failed:
                raise HTTPException(422, "请输入有效指令")
            elif s.queue.full():
                raise HTTPException(429, "等待执行的指令过多")
            else:
                s.queue.put_nowait((s.generation, text))
                s.busy = True
                s.publish()
        return s.state()

    async def read(self, request):
        self.authorize(request.headers.get("authorization"))
        s = self.lookup(request.path_params["session"], request.query_params.get("user"))
        mesh = request.path_params.get("mesh")
        if mesh:
            path = s.part.folder / (mesh.hex + ".stl")
            if not path.is_file():
                raise HTTPException(404, "找不到模型预览")
            return FileResponse(path, media_type="model/stl")
        return StreamingResponse(s.events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def routes(self, endpoint):
        return [Route("/live", endpoint(Request, self.control), methods=["POST"]),
                Route("/live/{session:uuid}/events", self.read),
                Route("/live/{session:uuid}/{mesh:uuid}", self.read)]

    async def shutdown(self):
        jobs = [s.job for s in self.sessions.values()]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
