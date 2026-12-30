"""Bounded preview cache and a single preemptible SolidWorks reader."""
import asyncio
import logging
from collections import OrderedDict
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path

from starlette.exceptions import HTTPException

log = logging.getLogger(__name__)


def versions(paths):
    result = {}
    try:
        for path in paths:
            stat = path.stat()
            result[path] = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except OSError:
        return None
    return result


def document_state(docs, paths):
    rows = []
    for doc in docs:
        if not doc.get("path") or Path(doc["path"]) not in paths:
            continue
        if doc.get("dirty") is not False or doc.get("stamp") is None or not doc.get("configuration"):
            return None
        rows.append((Path(doc["path"]), doc["configuration"], doc["stamp"]))
    return tuple(sorted(rows))


def verify_active(docs, opened):
    active = [d for d in docs if d.get("is_active")]
    if len(active) != 1 or Path(active[0].get("path") or "") != opened:
        raise HTTPException(409, "SolidWorks 活动文档已切换，请重新打开预览。")


@dataclass
class Snapshot:
    files: dict
    state: tuple
    configuration: str
    mesh: object = None
    params: dict = field(default_factory=dict)

    async def valid(self, docs):
        return (document_state(docs, self.files) == self.state
                and await asyncio.to_thread(versions, self.files) == self.files)


class Reader:
    """A single task owns the stdio context and its active document throughout."""

    def __init__(self, path, service, tool, client, cache):
        self.path, self.service, self.tool, self.client = path, service, tool, client
        self.cache = cache
        self.stack = AsyncExitStack()
        self.document = None
        self.owned = False

    async def documents(self):
        result = await self.tool(self.client, "list_open_documents")
        if not isinstance(result.get("documents"), list):
            raise HTTPException(502, "无法确认 SolidWorks 活动文档，请重试。")
        return result["documents"]

    async def close(self):
        await self.stack.aclose()
        snap = self.cache.get(self.path)
        if self.document and snap and self.owned:
            # The temporary part no longer exists. A cold hit requires all referenced
            # documents to be closed and the source and dependency versions unchanged.
            opened = self.document[1]
            if opened != self.path:
                snap.files.pop(opened, None)
            snap.state = ()
        self.document = None

    async def read(self, key, operation):
        from file_preview import solidworks_document
        path = self.path
        docs = await self.documents()
        if self.document:
            verify_active(docs, self.document[1])
        snap = self.cache.get(path)
        if snap and not await snap.valid(docs):
            self.cache.pop(path)
            snap = None
            if self.document:
                await self.close()
                docs = await self.documents()
        if snap:
            self.cache.move_to_end(path)
            hit = snap.mesh if key is None else snap.params.get(key)
            if hit is not None:
                return hit

        before = await asyncio.to_thread(versions, [path])
        if not self.document:
            self.owned = not any(Path(d.get("path") or "") == path for d in docs)
            self.document = await self.stack.enter_async_context(
                solidworks_document(path, self.service, self.tool, client=self.client))
            docs = await self.documents()
        call, opened, folder = self.document
        verify_active(docs, opened)
        paths = {path, opened}
        if snap:
            paths.update(snap.files)
        if path.suffix.lower() == ".sldasm":
            # GetDocuments includes resolved nested components, list_components only top-level ones.
            paths.update(Path(d["path"]) for d in docs if d.get("path")
                         and d["path"].lower().endswith((".sldasm", ".sldprt")))
        initial = document_state(docs, paths)
        files = await asyncio.to_thread(versions, paths)
        configuration = next(d.get("configuration") for d in docs if d.get("is_active"))
        if snap and (snap.configuration != configuration or not initial):
            snap = None
        result, refs = await operation(call, folder)
        after = await self.documents()
        verify_active(after, opened)
        paths.update(Path(p) for p in refs if p)
        final = await asyncio.to_thread(versions, paths)
        state = document_state(after, paths)
        if (not files or not before or not final or not state or state != initial
                or not configuration
                or before[path] != final[path] or any(final[p] != v for p, v in files.items())):
            self.cache.pop(path, None)
            # A stale temporary copy must never serve another operation.
            changed = not before or await asyncio.to_thread(versions, [path]) != before
            if changed or (files and final and any(final[p] != v for p, v in files.items())):
                await self.close()
                raise HTTPException(409, "读取期间源文件或引用件发生变化，请重新打开预览。")
            if not final or not files:
                await self.close()
            return result
        snap = snap or Snapshot(final, state, configuration)
        snap.files, snap.state = final, state
        if key is None:
            snap.mesh = result
        elif len(snap.params) < 128:
            snap.params[key] = result
        self.cache[path] = snap
        self.cache.move_to_end(path)
        while len(self.cache) > 4 or sum(len(s.mesh.body) for s in self.cache.values()
                                       if s.mesh) > 128_000_000:
            self.cache.popitem(last=False)
        return result


class PreviewSessions:
    def __init__(self, idle=25):
        self.idle = idle
        self.gate = asyncio.Lock()
        self.owner = self.queue = self.path = None
        self.cache = OrderedDict()

    def release(self):
        # Hand the instance lock back to modelling as soon as the current read completes.
        if self.queue is not None:
            self.queue.put_nowait(None)
            self.queue = None

    async def shutdown(self):
        self.release()
        if self.owner:
            await asyncio.shield(self.owner)

    async def read(self, path, service, tool, key, operation):
        path = path.resolve()
        async with self.gate:
            if self.path != path or self.queue is None:
                await self.shutdown()
                self.path = path
                self.queue = asyncio.Queue()
                self.owner = asyncio.create_task(self._serve(path, service, tool, self.queue))
            future = asyncio.get_running_loop().create_future()
            self.queue.put_nowait((key, operation, future))
            return await future

    async def _serve(self, path, service, tool, queue):
        current = queue.get_nowait()
        try:
            async with service("solidworks") as client:
                reader = Reader(path, service, tool, client, self.cache)
                try:
                    while current is not None:
                        key, operation, future = current
                        if not future.cancelled():
                            result = await reader.read(key, operation)
                            if not future.done():
                                future.set_result(result)
                        current = None
                        try:
                            current = await asyncio.wait_for(queue.get(), self.idle)
                        except asyncio.TimeoutError:
                            if not queue.empty():
                                current = queue.get_nowait()
                finally:
                    self.queue = None
                    await reader.close()
        except BaseException as exc:
            if current and not current[2].done():
                current[2].set_exception(exc)
            else:
                log.warning("SolidWorks preview session ended", exc_info=True)
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self.queue = None
            while not queue.empty():
                item = queue.get_nowait()
                if item and not item[2].done():
                    item[2].set_exception(HTTPException(503, "预览会话已结束，请重试。"))


PREVIEWS = PreviewSessions()
