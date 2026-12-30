"""Serial command loop. Release the shared SolidWorks worker between bursts."""
import asyncio
import json
import logging
from time import monotonic
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, StreamingResponse
from starlette.routing import Route

from agent_models import REQUEST_MODEL, RequestModel
from solidworks_background import solidworks_task
from solidworks_tools import fetch_catalog
from .agent import Turn
from .document import Part
from .geometry import Pick
from .memory import Exchange, Message, TranscriptStore
from .references import ReferenceDocument, ReferenceImage

log = logging.getLogger(__name__)


class Request(BaseModel):
    user_id: UUID
    action: Literal["start", "send", "stop", "close", "inspect"]
    web_search: bool = True
    model_profile: str | None = None
    model_config_override: RequestModel | None = Field(default=None, repr=False)
    session: UUID | None = None
    text: str = Field(default="", max_length=4000)
    directory: str | None = None
    source: str | None = None
    thread: str | None = None
    messages: list[Message] = Field(default_factory=list)
    task: str | None = None
    part: str | None = None
    filename: str | None = None
    pick: Pick | None = None
    picks: list[Pick] = Field(default_factory=list, max_length=12)
    images: list[ReferenceImage] = Field(default_factory=list, max_length=4)
    documents: list[ReferenceDocument] = Field(default_factory=list, max_length=4)


class Session:
    def __init__(self, host, owner):
        self.host = host
        self.owner = owner
        self.thread = None
        self.id = uuid4()
        self.part = Part(host.folder / self.id.hex, host.tool, self.publish)
        self.part.mesh_index = host.folder / "mesh-index" / str(owner)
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
        self.saving = False
        self.usage = None
        self.web_sources = []

    def publish(self, status=None):
        if status is not None:
            self.status = status
        self.changed.set()
        self.changed = asyncio.Event()

    def state(self):
        return dict(session=str(self.id), status=self.status, busy=self.busy, saving=self.saving,
                    webSources=self.web_sources, contextUsage=self.usage, restored=[t.query for t in self.part.inherited[-5:]],
                    saved=bool(self.part.remembered and (self.part.remembered.mesh or self.part.remembered.notes
                                                        or self.part.inherited)),
                    directory=str(self.part.output.parent) if self.part.output else None,
                    filename=self.part.output.name if self.part.output else None,
                    mesh=self.part.mesh, native=bool(self.part.geometry.key), failed=self.failed)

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

    async def idle_save(self):
        if self.turn or self.busy or not self.queue.empty() or self.part.dirty:
            return
        self.saving = True
        try:
            await self.part.publish_idle()
        except OSError:
            log.warning("Could not save live copy", exc_info=True)
            if self.part.history and self.part.exported == self.part.head.key:
                self.publish("模型已保存，对话记忆将在空闲时重试保存")
            else:
                self.publish("自动保存失败，工作副本已保留，将在空闲时重试")
        finally:
            self.saving = False
            self.publish()

    async def execute(self, text, pick=None, images=None, documents=None, model=None, web_search=True):
        self.web_sources = []
        token = REQUEST_MODEL.set(model)
        self.busy = True
        self.publish("正在更新模型…")
        try:
            if text in ("撤销", "撤销上一步", "回到上一步", "undo", "恢复", "重做", "redo"):
                await self.part.move(1 if text in ("恢复", "重做", "redo") else -1)
            elif text in ("保存", "save"):
                await self.part.save()
            else:
                self.turn = Turn(self.part, pick, images, documents, owner=self.owner,
                                 data_dir=self.host.folder.parent, thread=self.thread, web_search=web_search)
                await self.turn.run(text)
            self.status = "已保存" if text in ("保存", "save") else ""
            if self.turn and self.turn.notices:
                self.status = " · ".join(self.turn.notices)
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
            if self.turn and not stopped:
                self.part.last_failure = Exchange(query=text, reply="未完成，模型未变。" + message,
                                                  documents=self.turn.texts, observations=self.turn.observations)
            # A queued relative edit must not target a different result.
            if not stopped:
                while not self.queue.empty():
                    self.queue.get_nowait()
        finally:
            REQUEST_MODEL.reset(token)
            if self.turn and self.turn.research:
                research = self.turn.research
                self.web_sources = [{k: hit.get(k) for k in ("title", "url", "host", "date", "official")}
                                    for hit in list(research.hits.values())[:8]]
                if research.warnings:
                    self.status = " · ".join(filter(None, (self.status, research.warnings[0])))
            if self.turn and self.turn.usage:
                self.usage = self.turn.usage
            self.turn = None
            self.busy = not self.queue.empty()
            await self.idle_save()
            self.publish()

    async def run(self):
        try:
            if self.part.source:
                await asyncio.to_thread(self.part.prepare_source)
                self.publish()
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
                            async with self.host.service("solidworks", solidworks_worker=worker, live=True) as client:
                                self.part.client = client
                                if not self.part.catalog:
                                    self.part.catalog = await fetch_catalog(client)
                                try:
                                    if self.closed:
                                        break
                                    self.publish("正在打开零件…" if self.part.history or self.part.source else "正在创建零件…")
                                    await self.part.connect()
                                    if not command or command[1] is None:
                                        self.busy = not self.queue.empty()
                                        self.publish("")
                                        await self.idle_save()
                                    while not self.closed:
                                        if command and command[0] == self.generation:
                                            if command[1] is None:
                                                # Prefetch on the same serial worker. Never race an edit.
                                                for pick in command[2]:
                                                    if self.busy or self.closed:
                                                        break
                                                    try:
                                                        await self.part.geometry.inspect(self.part.geometry.resolve(pick))
                                                    except Exception:
                                                        log.debug("Selection prefetch missed", exc_info=True)
                                            else:
                                                await self.execute(*command[1:])
                                        elif command:
                                            self.busy = not self.queue.empty()
                                            self.publish("已停止")
                                        command = None
                                        try:
                                            command = await asyncio.wait_for(self.queue.get(), 90 if self.host.workers.limit > 1 else 45)
                                        except TimeoutError:
                                            break
                                finally:
                                    await self.idle_save()
                                    await self.part.close()
                except TimeoutError:
                    if self.busy:
                        raise
                    if monotonic() - self.seen > 90:
                        break
                    await self.idle_save()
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
            s.thread = body.thread
            s.part.store = TranscriptStore(self.folder / "conversations" / str(s.owner), s.thread)
            if s.thread:
                s.part.background = body.messages
            if body.task:
                from engineering_runtime import STORE
                from agent_backend import saved_solidworks_paths
                task = STORE.get(body.user_id, body.task)
                if task["thread"] != body.thread:
                    raise HTTPException(404, "找不到当前对话中的文件")
                paths = [Path(p) for p in saved_solidworks_paths(task)]
                if body.part:
                    target = task.get("parallelProgress", {}).get(body.part, {}).get("savedPath")
                    if not target and body.part == "_model":
                        target = (task.get("result") or {}).get("primaryFile") or (task.get("result") or {}).get("savedPath")
                    if target:
                        paths = [p for p in paths if p == Path(target)]
                    else:
                        paths = [p for p in paths if p.name == body.filename]
                elif body.filename:
                    paths = [p for p in paths if p == Path(body.filename) or p.name == body.filename]
                if len(paths) != 1 or paths[0].suffix.lower() != ".sldprt":
                    raise HTTPException(422, "当前预览没有可编辑的已保存零件，请从工程文件选择零件")
                body.source = str(paths[0])
            if body.directory:
                try:
                    s.part.configure(body.directory, body.source)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
            self.sessions[s.id] = s
            s.job = asyncio.create_task(s.run())
        else:
            s = self.lookup(body.session, body.user_id)
            text = body.text.strip()
            picks = body.picks or ([body.pick] if body.pick else [])
            if body.action == "inspect":
                if picks and not s.busy and not s.failed and s.part.mesh and s.queue.empty():
                    s.queue.put_nowait((s.generation, None, picks))
                return s.state()
            if len(body.documents) + len(body.images) > 4:
                raise HTTPException(422, "每条指令最多引用 4 个附件")
            if sum(len(d.content.encode("utf8")) for d in body.documents) > 48_000:
                raise HTTPException(413, "本轮文档正文合计超过 48 KB，请拆分后发送")
            if body.documents and not text:
                text = "根据所附文档和参数建模"
            elif body.images and not text:
                text = "根据参考图建模"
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
                s.queue.put_nowait((s.generation, text, picks, body.images, body.documents,
                                     REQUEST_MODEL.get(), body.web_search))
                s.busy = True
                s.publish()
        return s.state()

    async def read(self, request):
        self.authorize(request.headers.get("authorization"))
        s = self.lookup(request.path_params["session"], request.query_params.get("user"))
        mesh = request.path_params.get("mesh")
        if mesh:
            path = s.part.folder / (mesh.hex + ".bin")
            if path.is_file():
                return FileResponse(path, media_type="application/octet-stream")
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
