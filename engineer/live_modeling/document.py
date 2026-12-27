"""One live part and its immutable, command-level restore points."""
import asyncio
import hashlib
import json
import shutil
import logging
from pathlib import Path
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

from starlette.exceptions import HTTPException

from solidworks_live_preview import LivePartPreview
from solidworks_tools import active_document, check_result, same_document
from .features import LABELS, compile_step
from .geometry import Geometry
from .memory import Exchange, edit_result


@dataclass(frozen=True)
class Revision:
    key: str
    steps: list
    dimensions: list
    mesh: str | None
    exchange: Exchange | None
    notes: tuple[Exchange, ...] = ()

    @property
    def query(self):
        return self.exchange.query if self.exchange else ""

    @property
    def observations(self):
        return self.exchange.observations if self.exchange else []

    @property
    def documents(self):
        return self.exchange.documents if self.exchange else []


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
        self.geometry = Geometry(self)
        self.source = self.output = self.exported = None
        self.mesh_index = None
        self.dimensions = []
        self.store = None
        self.background = []
        self.inherited = []
        self.blank_source = False
        self.remembered = None
        self.last_failure = None

    def conversation(self):
        turns = list(self.inherited)
        for revision in self.history[:self.index + 1]:
            if revision.exchange:
                turns.append(revision.exchange)
            turns.extend(revision.notes)
        return turns

    def remember(self, note):
        self.history[self.index] = replace(self.head, notes=(*self.head.notes, note))
        self.last_failure = None

    def configure(self, directory, source):
        self.source = Path(source) if source else None
        if self.source and (self.source.suffix.lower() != ".sldprt" or not self.source.is_file()):
            raise ValueError("请选择已有的 SolidWorks 零件")
        stem = self.source.stem[:60] if self.source else "零件"
        self.output = Path(directory) / f"{stem}-实时-{self.folder.name[:10]}.SLDPRT"

    def _fingerprint(self, path):
        # Hash the immutable copy once for both caches. Only preview reuse has a size cap.
        preview = self.mesh_index is not None and path.stat().st_size <= 64 * 1024 * 1024
        if not self.store and not preview:
            return None, None
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return digest, self.mesh_index / digest if preview else None

    def prepare_source(self):
        self.folder.mkdir(parents=True)
        shutil.copyfile(self.source, self.path)
        try:
            digest, entry = self._fingerprint(self.path)
            if self.store and (transcript := self.store.load(self.source, digest)):
                self.inherited = transcript.turns
                self.blank_source = transcript.blank
            if not entry or not entry.is_file():
                return
            session, mesh = (UUID(token).hex for token in entry.read_text("ascii").split())
            origin = self.folder.parent / session
            for ext in (".bin", ".faces.json"):
                shutil.copyfile(origin / (mesh + ext), self.folder / (mesh + ext))
            self.geometry.load(mesh)
            self.mesh = self.geometry.key
        except (OSError, ValueError):
            # Missing/evicted cache entries must never prevent opening the document.
            return

    async def publish_idle(self):
        if not self.output or not self.history or self.dirty:
            return
        revision = self.head
        publish_file = self.exported != revision.key
        if not publish_file and (not self.store or self.remembered is revision):
            return
        snapshot = self.folder / (revision.key + ".SLDPRT")
        turns = self.conversation() if self.store else []

        def write():
            if publish_file:
                self.output.parent.mkdir(parents=True, exist_ok=True)
                pending = self.output.with_name("." + self.folder.name + ".tmp")
                try:
                    shutil.copyfile(snapshot, pending)
                    pending.replace(self.output)
                finally:
                    pending.unlink(missing_ok=True)
            digest, entry = self._fingerprint(snapshot)
            if entry and publish_file and revision.mesh and self.geometry.key == revision.mesh:
                try:
                    entry.parent.mkdir(parents=True, exist_ok=True)
                    tmp = entry.with_suffix("." + self.folder.name)
                    tmp.write_text(f"{self.folder.name} {revision.mesh}", encoding="ascii")
                    tmp.replace(entry)
                except OSError:
                    logging.getLogger(__name__).warning("Could not index preview", exc_info=True)
            return digest

        digest = await asyncio.to_thread(write)
        self.exported = revision.key
        if self.store:
            await asyncio.to_thread(self.store.save, self.output, digest, turns, not revision.mesh)
        self.remembered = revision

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
        if self.index < 0 and self.source:
            if not self.path.exists():
                await asyncio.to_thread(self.prepare_source)
            await self.call("open_model", file_path=str(self.path))
            await self.guard()
            self.bound = True
            if self.blank_source:
                await self.commit([], "", [])
                return
            if not await self.preview("save_file"):
                raise ValueError("无法打开所选零件的三维预览")
            self.publish("正在缓存零件尺寸…")
            await self.commit([], "", await self.read_dimensions())
        elif self.index < 0:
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
            self.geometry.details.clear()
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
        self.geometry.load(self.mesh)
        self.dimensions = revision.dimensions
        self.publish()

    async def move(self, delta):
        target = self.index + delta
        if not 0 <= target < len(self.history):
            raise ValueError("没有可撤销的操作" if delta < 0 else "没有可恢复的操作")
        await self.guard()
        await self.restore(self.history[target])
        self.index = target
        self.last_failure = None

    async def commit(self, steps, query, dimensions, observations=None, documents=None):
        key = uuid4().hex
        exchange = None
        if query:
            before = self.head.steps if self.history else []
            exchange = Exchange(query=query, reply=edit_result(before, steps),
                                observations=observations or [], documents=documents or [])
        revision = Revision(key, steps, dimensions, self.mesh, exchange)
        await asyncio.to_thread(shutil.copyfile, self.path, self.folder / (key + ".SLDPRT"))
        (self.folder / (key + ".json")).write_text(json.dumps({
            "steps": [step.model_dump() for step in steps], "dimensions": dimensions,
            "mesh": self.mesh, "query": query, "observations": observations}, ensure_ascii=False), encoding="utf8")
        self.history[self.index + 1:] = [revision]
        self.index += 1
        self.last_failure = None
        self.dimensions = dimensions
        self.dirty = False

    async def preview(self, operation):
        if "live_geometry" in self.catalog:
            try:
                await self.geometry.refresh()
                return True
            except Exception:
                logging.getLogger(__name__).warning("Using STL fallback", exc_info=True)
        # SolidWorks SaveAs can export just the selected faces after a cut.
        await self.guard()
        await self.call("set_selection", clear=True)
        key = uuid4().hex
        snapshot = LivePartPreview(self.folder / (key + ".stl"), self.tool, lambda _: None)
        await snapshot.snapshot(self.client, self.catalog, operation, 1, str(self.path))
        if snapshot.published:
            self.mesh = key
            self.geometry.load(key)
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
        dimensions = list(self.dimensions)
        refresh_all = False
        for step, (name, params) in zip(steps[start:], compiled[start:]):
            if stopped():
                raise InterruptedError
            self.publish("正在" + LABELS[step.kind] + "…")
            await self.guard()
            if stopped():
                raise InterruptedError
            self.dirty = True
            result = await self.geometry.edit(params) if name == "picked" else await self.call(name, **params)
            info = result.get("model_info") or {}
            if info.get("sketch_active") or info.get("rebuild_status") in ("failed", "error"):
                raise ValueError("特征未完成重建")
            if stopped():
                raise InterruptedError
            self.preview_ok = await self.preview(name)
            if stopped():
                raise InterruptedError
            change = result.get("dimension_update") or {}
            if name == "set_dimension" and change.get("new_value") is not None:
                full = change["name"]
                value = float(change["new_value"])
                if not any(row.get("full_name") == full for row in dimensions):
                    refresh_all = True
                dimensions = [dict(row, value=value, value_mm=value, system_value=value / 1000)
                              if row.get("full_name") == full else row for row in dimensions]
            elif step.kind in ("hole", "corners") or (
                    step.kind == "picked" and (params.get("action") == "hole" or
                    params.get("shape") in ("hole", "slot_box", "cut_polygon")) and not params.get("depth")):
                continue  # Through cuts have no depth dimension.
            elif not refresh_all:
                feature = next((result[k].get("name") for k in ("extrusion", "fillet", "chamfer", "cut_extrude")
                                if isinstance(result.get(k), dict) and result[k].get("name")), None)
                new_rows = self.geometry.latest if self.geometry.key == self.mesh and self.mesh else []
                if new_rows and not {d.get("full_name") for d in dimensions}.intersection(
                        d.get("full_name") for d in new_rows) and (
                        feature in (None, "Fillet", "Chamfer") or any(d.get("feature") == feature for d in new_rows)):
                    dimensions.extend(new_rows)
                    continue
                if feature in ("Fillet", "Chamfer"):
                    feature = None
                refresh_all = not feature
                if feature:
                    try:
                        dimensions.extend(await self.read_dimensions(feature))
                    except HTTPException:
                        refresh_all = True
        self.dimensions = await self.read_dimensions() if refresh_all else dimensions
        return self.dimensions

    async def read_dimensions(self, feature=None):
        dimensions = (await self.call("list_model_dimensions", **({"feature_name": feature} if feature else {}))).get("data", [])
        if isinstance(dimensions, dict):
            dimensions = dimensions.get("dimensions", [])
        return dimensions

    async def save(self):
        await self.guard()
        await self.call("save_file", expected_document=str(self.path))
        await self.guard()
