import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

from live_modeling.agent import Turn
from live_modeling.document import Part
from live_modeling.features import NATIVE, Step, compile_step
from live_modeling.runtime import LiveModeling, Request, Session


CATALOG = {name: {"name": name, "schema": {}} for name in NATIVE}
PLATE = Step(kind="plate", params=dict(length=100, width=80, thickness=10))
HOLES = Step(kind="corners", params=dict(diameter=6))


def test_parametric_holes_follow_length():
    for length in (100, 150):
        step = Step(kind="plate", params=dict(PLATE.params, length=length))
        _, _, plate = compile_step(step, None, CATALOG)
        name, params, _ = compile_step(HOLES, plate, CATALOG)
        assert name == "create_hole_group"
        assert len(params["circles"]) == 4
        assert params["circles"][0] == dict(center_x=10 - length / 2, center_y=-30, radius=3)
        with pytest.raises(ValueError):
            compile_step(Step(kind="corners", params=dict(diameter=20)), plate, CATALOG)


def test_mcp_file_actions_not_exposed():
    with pytest.raises(ValueError):
        Step(kind="open_model", params={"file_path": "other.sldprt"})


def test_active_document_guard(tmp_path):
    async def scenario():
        tool = AsyncMock(return_value={"documents": [dict(is_active=True, path="elsewhere")]})
        part = Part(tmp_path, tool, lambda *_: None)
        part.catalog = CATALOG
        part.history = [SimpleNamespace(steps=[])]
        with pytest.raises(HTTPException, match="活动文档"):
            await part.apply([PLATE], 0, lambda: False)
        assert tool.await_count == 1 and not part.dirty
    asyncio.run(scenario())


def test_clear_cut_selection_before_export(tmp_path):
    async def scenario():
        calls = []
        async def tool(client, operation, **kwargs):
            calls.append(operation)
            if operation == "set_selection":
                assert kwargs["input_data"] == {"clear": True}
            if operation == "list_open_documents":
                return {"documents": [{"path": str(part.path), "is_active": True}]}
            if operation == "export_stl":
                from pathlib import Path
                Path(kwargs["input_data"]["file_path"]).write_bytes(bytes(80) + bytes([1, 0, 0, 0]) + bytes(50))
            return {"status": "success"}
        part = Part(tmp_path, tool, lambda: None)
        part.catalog = {"export_stl": {}}
        assert await part.preview("create_hole_group")
        assert calls.index("set_selection") < calls.index("export_stl")
        assert (tmp_path / (part.mesh + ".stl")).is_file()
    asyncio.run(scenario())


def test_revisions_and_redo_branch(tmp_path):
    async def scenario():
        part = Part(tmp_path, AsyncMock(), lambda *_: None)
        part.guard = AsyncMock()
        part.connect = AsyncMock()
        for i in range(3):
            part.path.write_text(str(i))
            part.mesh = str(i)
            await part.commit([PLATE] * i, str(i), [])
        await part.move(-1)
        assert part.path.read_text() == part.mesh == "1"
        await part.move(1)
        assert part.path.read_text() == part.mesh == "2"
        await part.move(-1)
        await part.commit([PLATE, HOLES], "new", [])
        with pytest.raises(ValueError):
            await part.move(1)
        assert part.head.query == "new"
    asyncio.run(scenario())


def test_failed_command_restores_once(tmp_path, monkeypatch):
    async def scenario():
        session = Session(SimpleNamespace(folder=tmp_path, tool=None), uuid4())
        part = session.part
        part.history = [SimpleNamespace(steps=[], dimensions=[], mesh=None)]
        part.restore = AsyncMock()
        async def fail(turn, query):
            turn.part.dirty = True
            raise ValueError("切除失败")
        monkeypatch.setattr(Turn, "run", fail)
        await session.execute("打孔")
        part.restore.assert_awaited_once_with(part.head)
        assert "已恢复" in session.status and not session.busy
    asyncio.run(scenario())


def test_session_isolation_and_interrupt(tmp_path):
    async def scenario():
        host = LiveModeling(tmp_path, None, None, None, None)
        session = Session(host, uuid4())
        host.sessions[session.id] = session
        with pytest.raises(HTTPException):
            host.lookup(session.id, uuid4())
        for text in ("拉伸", "打孔", "停止"):
            await host.control(Request(user_id=session.owner, action="send", session=session.id, text=text))
        assert session.queue.empty() and session.generation == 1
    asyncio.run(scenario())


def test_current_branch_context_and_edit(tmp_path, monkeypatch):
    async def scenario():
        part = Part(tmp_path, None, lambda *_: None)
        part.path.write_text("solid")
        await part.commit([PLATE], "底板", [])
        await part.commit([PLATE, HOLES], "旧分支", [])
        part.index = 0
        part.apply = AsyncMock(return_value=[])
        part.save = AsyncMock()
        async def run(query, prompt, edit, *args, completed, **kwargs):
            assert "旧分支" not in prompt and "thickness" in prompt
            await edit.invoke({"steps_json": '[{"kind":"hole","params":{"diameter":30}}]',
                               "replace_from": 0, "final": True})
            part.dirty = True
            return completed()
        monkeypatch.setattr("live_modeling.agent.run_react", run)
        await Turn(part).run("中心孔")
        assert [s.kind for s in part.head.steps] == ["plate", "hole"]
    asyncio.run(scenario())
