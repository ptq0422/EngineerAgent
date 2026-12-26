import asyncio
import base64
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from live_modeling.document import Part
from live_modeling.geometry import Geometry, Pick, quick_pick, store_mesh
from live_modeling.runtime import Session


def test_native_mesh_ranges_and_stale_selection(tmp_path):
    vertices = struct.pack("<18f", *range(18))
    key, _ = store_mesh(tmp_path, dict(vertices=base64.b64encode(vertices),
                                       faces=[dict(end=1, ref="abc"), dict(end=2, ref="xyz")]))
    assert (tmp_path / f"{key}.bin").read_bytes() == struct.pack("<III", 2, 1, 2) + vertices
    part = SimpleNamespace(folder=tmp_path, mesh=key)
    cache = Geometry(part)
    cache.load(key)
    pick = Pick(mesh=key, face=1, kind="edge", point=[0, 1, 2])
    assert cache.resolve(pick) == dict(reference="xyz", mode="edge", point=[0, 1, 2])
    part.mesh = uuid4().hex
    with pytest.raises(ValueError, match="重新点选"):
        cache.resolve(pick)


def test_direct_edit_is_narrow():
    assert quick_pick("倒圆角 2 mm") == dict(action="fillet", size=2)
    assert quick_pick("倒角1.5") == dict(action="chamfer", size=1.5)
    assert quick_pick("在这里打一个直径8的通孔") == dict(action="hole", size=8)
    assert quick_pick("倒圆角2，然后打孔") is None


def test_early_preview_is_scoped_and_revalidated(tmp_path):
    async def scenario():
        host = SimpleNamespace(folder=tmp_path / "live", tool=None)
        owner = uuid4()
        saved = Session(host, owner).part
        saved.configure(tmp_path, None)
        saved.folder.mkdir(parents=True)
        saved.path.write_bytes(b"part file")
        mesh = dict(vertices=base64.b64encode(struct.pack("<9f", *range(9))),
                    faces=[dict(end=1, ref="same")])
        saved.geometry.read = AsyncMock(return_value=mesh)
        await saved.geometry.refresh()
        await saved.commit([], "initial", [])
        await saved.publish_idle()

        def reopen(user):
            part = Session(host, user).part
            part.configure(tmp_path, saved.output)
            part.prepare_source()
            return part

        assert reopen(uuid4()).mesh is None
        part = reopen(owner)
        assert part.mesh == saved.mesh
        part.geometry.read = AsyncMock(return_value=mesh)
        await part.geometry.refresh()
        assert part.mesh == saved.mesh
        part.geometry.read = AsyncMock(return_value=dict(mesh, faces=[dict(end=1, ref="changed")]))
        await part.geometry.refresh()
        assert part.mesh != saved.mesh
        saved.output.write_bytes(b"modified externally")
        assert reopen(owner).mesh is None

    asyncio.run(scenario())


def test_idle_save_deduplicates_preserves_source_and_tracks_undo(tmp_path):
    async def scenario():
        session = Session(SimpleNamespace(folder=tmp_path / "cache", tool=None), uuid4())
        part = session.part
        part.folder.mkdir(parents=True)
        source = tmp_path / "original.SLDPRT"
        source.write_bytes(b"original")
        part.configure(tmp_path, source)
        part.path.write_bytes(b"v1")
        await part.commit([], "1", [])
        await session.idle_save()
        assert not part.output.exists()
        session.busy = False
        session.queue.put_nowait("more")
        await session.idle_save()
        assert not part.output.exists()
        session.queue.get_nowait()
        await session.idle_save()
        assert part.output.read_bytes() == b"v1"
        part.path.write_bytes(b"v2")
        await part.commit([], "2", [])
        await session.idle_save()
        assert part.output.read_bytes() == b"v2"
        part.index = 0
        await session.idle_save()
        assert part.output.read_bytes() == b"v1" and source.read_bytes() == b"original"
    asyncio.run(scenario())


def test_dimension_update_does_not_scan_tree(tmp_path):
    from live_modeling.features import Step
    async def scenario():
        part = Part(tmp_path, AsyncMock(), lambda *_: None)
        part.catalog = {"set_dimension": {"name": "set_dimension", "schema": {}}}
        part.dimensions = [dict(full_name="D1@Boss", value_mm=10)]
        part.guard = AsyncMock()
        part.preview = AsyncMock(return_value=True)
        part.call = AsyncMock(return_value=dict(dimension_update=dict(name="D1@Boss", new_value=20)))
        step = Step(kind="set_dimension", params=dict(name="D1@Boss", value=20))
        rows = await part.apply([step, step], 1, lambda: False)
        assert rows[0]["value_mm"] == 20
        part.call.assert_awaited_once_with("set_dimension", name="D1@Boss", value=20)
    asyncio.run(scenario())
