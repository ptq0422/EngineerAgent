"""One live part and its immutable, command-level restore points."""
import asyncio
import json
import shutil
from dataclasses import dataclass
from uuid import uuid4

from starlette.exceptions import HTTPException

from solidworks_live_preview import LivePartPreview
from solidworks_tools import active_document, check_result, same_document
from .features import LABELS, compile_step


@dataclass(frozen=True)
class Revision:
    key: str
    steps: list
    dimensions: list
    mesh: str | None
    query: str


class Part:
    def __init__(self, folder, tool, publish):
        self.folder = folder
        self.path = folder / f"Live-{folder.name}.SLDPRT"
        self.tool = tool
        self.publish = publish
        self.history = []
        self.index = -1
        self.mesh = None
        self.preview_ok = True
        self.dirty = False
        self.client = None
        self.catalog = {}
        self.bound = False

    @property
    def head(self):
        return self.history[self.index]

    async def call(self, operation, **params):
        arguments = {"input_data": params} if params or operation == "list_model_dimensions" else {}
        return check_result(await self.tool(self.client, operation, **arguments, wait_seconds=150))

    async def guard(self, expected=None):
        if not same_document(await active_document(self.client, self.tool), expected or str(self.path)):
            raise HTTPException(409, "活动文档已变化，已停止写入")

    async def connect(self):
        if self.index < 0:
            self.folder.mkdir(parents=True)
            result = await self.call("create_part", name=self.path.stem, units="mm")
            name = result["part"]["name"]
            await self.guard(name)
            await self.call("save_file", file_path=str(self.path), expected_document=name)
            await self.guard()
            self.bound = True
            await self.commit([], "", [])
        else:
            await self.call("open_model", file_path=str(self.path))
            await self.guard()
            self.bound = True

    async def close(self):
        if self.bound:
            await self.call("close_model", file_path=str(self.path))
            self.bound = False

    async def restore(self, revision):
        # Only close our own saved part. Never issue an untargeted close.
        if self.bound and self.dirty:
            await self.guard()
            await self.call("save_file", expected_document=str(self.path))
        await self.close()
        pending = self.folder / "restore.tmp"
        await asyncio.to_thread(shutil.copyfile, self.folder / (revision.key + ".SLDPRT"), pending)
        pending.replace(self.path)
        await self.connect()
        self.dirty = False
        self.mesh = revision.mesh
        self.publish()

    async def move(self, delta):
        target = self.index + delta
        if not 0 <= target < len(self.history):
            raise ValueError("没有可撤销的操作" if delta < 0 else "没有可恢复的操作")
        await self.guard()
        await self.restore(self.history[target])
        self.index = target

    async def commit(self, steps, query, dimensions):
        key = uuid4().hex
        revision = Revision(key, steps, dimensions, self.mesh, query)
        await asyncio.to_thread(shutil.copyfile, self.path, self.folder / (key + ".SLDPRT"))
        (self.folder / (key + ".json")).write_text(json.dumps({
            "steps": [step.model_dump() for step in steps], "dimensions": dimensions,
            "mesh": self.mesh, "query": query}, ensure_ascii=False), encoding="utf8")
        self.history[self.index + 1:] = [revision]
        self.index += 1
        self.dirty = False

    async def preview(self, operation):
        # SolidWorks SaveAs can export just the selected faces after a cut.
        await self.guard()
        await self.call("set_selection", clear=True)
        key = uuid4().hex
        snapshot = LivePartPreview(self.folder / (key + ".stl"), self.tool, lambda _: None)
        await snapshot.snapshot(self.client, self.catalog, operation, 1, str(self.path))
        if snapshot.published:
            self.mesh = key
            self.publish()
        return snapshot.published

    async def apply(self, steps, start, stopped):
        plate = None
        compiled = []
        for step in steps:
            name, params, plate = compile_step(step, plate, self.catalog)
            compiled.append((name, params))
        if start == 0 and (self.dirty or self.head.steps):
            self.publish("正在更新关联特征…")
            await self.restore(self.history[0])
        for step, (name, params) in zip(steps[start:], compiled[start:]):
            if stopped():
                raise InterruptedError
            self.publish("正在" + LABELS[step.kind] + "…")
            await self.guard()
            if stopped():
                raise InterruptedError
            self.dirty = True
            result = await self.call(name, **params)
            info = result.get("model_info") or {}
            if info.get("sketch_active") or info.get("rebuild_status") in ("failed", "error"):
                raise ValueError("特征未完成重建")
            if stopped():
                raise InterruptedError
            self.preview_ok = await self.preview(name)
        self.publish("正在核对尺寸…")
        await self.guard()
        dimensions = (await self.call("list_model_dimensions")).get("data", [])
        if isinstance(dimensions, dict):
            dimensions = dimensions.get("dimensions", [])
        return dimensions

    async def save(self):
        await self.guard()
        await self.call("save_file", expected_document=str(self.path))
        await self.guard()
