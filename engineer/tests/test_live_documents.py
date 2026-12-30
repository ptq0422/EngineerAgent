import asyncio
import base64
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from docx import Document
from openpyxl import Workbook
from PIL import Image
from starlette.exceptions import HTTPException

from document_sources import ChatAttachment, prepare_attachment
from live_modeling.agent import Turn
from live_modeling.document import Part
from live_modeling.geometry import Pick
from live_modeling.references import ReferenceDocument, read_documents
from live_modeling.runtime import LiveModeling, Request, Session


def upload(root, owner, name, data):
    body = ChatAttachment(user_id=owner, name=name, content_base64=base64.b64encode(data).decode())
    return ReferenceDocument.model_validate(prepare_attachment(body, root))


def test_docx_spreadsheet_and_pdf_reuse_existing_readers(tmp_path, monkeypatch):
    owner = uuid4()
    doc = Document()
    doc.add_heading("底板", level=1)
    doc.add_table(rows=1, cols=2).cell(0, 0).text = "长度 120 mm"
    buf = io.BytesIO()
    doc.save(buf)
    word = upload(tmp_path, owner, "要求.docx", buf.getvalue())
    book = Workbook()
    book.active.title = "参数"
    book.active.append(["孔径", 6, "mm"])
    buf = io.BytesIO()
    book.save(buf)
    table = upload(tmp_path, owner, "规格.xlsx", buf.getvalue())
    pdf = Path(__file__).resolve().parents[1] / "public/samples/mounting-plate.pdf"
    drawing = upload(tmp_path, owner, pdf.name, pdf.read_bytes())
    reader = AsyncMock(return_value=[dict(detail="孔位", status="observed")])
    monkeypatch.setattr("live_modeling.references.read_visual_sources", reader)
    rows, observations, notices = asyncio.run(read_documents(
        [word, table, drawing], tmp_path, owner, "读参数"))
    assert len(rows) == 3 and "120 mm" in rows[0]["content"]
    assert "[参数]" in rows[1]["content"] and "B1=6" in rows[1]["content"]
    assert "[第 1 页]" in rows[2]["content"]
    assert observations[0]["detail"] == "孔位" and not notices
    assert reader.await_count == 1 and reader.await_args.args[0][0]["location"] == "第 1 页"
    with pytest.raises(HTTPException):
        asyncio.run(read_documents([drawing], tmp_path, uuid4(), "读参数"))


def test_scan_fails_closed_and_text_fallback_is_visible(tmp_path, monkeypatch):
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buf, format="PDF")
    owner = uuid4()
    scan = upload(tmp_path, owner, "扫描.pdf", buf.getvalue())
    monkeypatch.setattr("live_modeling.references.read_visual_sources", AsyncMock(return_value=[]))
    with pytest.raises(ValueError, match="可靠内容"):
        asyncio.run(read_documents([scan], tmp_path, owner, "按图建模"))
    text = scan.model_copy(update={"content": "直径 30 mm"})
    rows, _, notices = asyncio.run(read_documents([text], tmp_path, owner, "按图建模"))
    assert "30 mm" in rows[0]["content"] and "仅使用正文" in notices[0]


def test_draft_constraints_and_document_only_send(tmp_path):
    async def scenario():
        host = LiveModeling(tmp_path / "live", None, None, None, None)
        session = Session(host, uuid4())
        host.sessions[session.id] = session
        def send(content):
            return Request(action="send", session=session.id, user_id=session.owner,
                           documents=[dict(name="规格.csv", content=content)])
        with pytest.raises(HTTPException):
            await host.control(send("径" * 17000))
        assert session.queue.empty()
        await host.control(send("直径,20"))
        item = session.queue.get_nowait()
        assert "文档" in item[1] and item[4][0].content == "直径,20"
    asyncio.run(scenario())


def test_selected_reference_and_undo_history(tmp_path, monkeypatch):
    async def scenario():
        part = Part(tmp_path, None, lambda *_: None)
        part.path.write_bytes(b"dummy")
        await part.commit([], "", [])
        part.mesh = part.geometry.key = uuid4().hex
        part.geometry.faces = [dict(body="plate", ref="private")]
        part.geometry.read = AsyncMock(return_value=dict(surface="plane", face_id="F", normal=[0,0,1],
                                                         point=[0,0,10], center=[0,0,10]))
        part.geometry.build = AsyncMock(return_value={})
        part.save = part.guard = AsyncMock()
        part.preview = AsyncMock(return_value=True)
        part.read_dimensions = AsyncMock(return_value=[])
        pick = Pick(mesh=part.mesh, face=0, kind="face", point=[0,0,10])
        prompts = []
        async def react(query, prompt, *tools, **kwargs):
            prompts.append(prompt)
            if len(prompts) == 1:
                await next(t for t in tools if t.name == "place_relative").invoke(
                    dict(shape="box", width=38, depth=5))
            return "结束"
        monkeypatch.setattr("live_modeling.agent.run_react", react)
        document = ReferenceDocument(name="凸台.txt", content="型号 A17 宽38 厚5")
        await Turn(part, [pick], documents=[document]).run("以附件为准")
        await Turn(part).decide("检查之前的型号")
        part.index = 0
        await Turn(part).decide("检查之前的型号")
        assert "A17" in prompts[0] and "A17" in prompts[1] and "A17" not in prompts[2]
        assert "A17" not in json.dumps(json.loads((tmp_path / (part.history[1].key+".json")).read_text("utf8")))
    asyncio.run(scenario())


def test_live_queued_model_and_web_tools(tmp_path, monkeypatch):
    from agent_backend import invoke_request
    from agent_models import REQUEST_MODEL

    async def scenario():
        host = LiveModeling(tmp_path, None, None, None, None)
        session = Session(host, uuid4())
        host.sessions[session.id] = session
        part = session.part
        part.folder.mkdir()
        part.path.write_bytes(b"part")
        await part.commit([], "", [])
        session.idle_save = AsyncMock()
        buf = io.BytesIO()
        Image.new("RGB", (30, 30)).save(buf, "PNG")
        picture = dict(name="part.png", data=base64.b64encode(buf.getvalue()).decode())
        url = "https://example.org/spec"
        lookup = AsyncMock(return_value={"hits": [dict(title="Spec", url=url, host="example.org")]})
        monkeypatch.setattr("live_modeling.agent.search_web", lookup)
        monkeypatch.setattr("live_modeling.agent.fetch_document", AsyncMock(return_value={"content": "26 mm"}))
        monkeypatch.setattr("live_modeling.agent.web_visuals", AsyncMock(return_value=(
            [dict(path=url, location="图1", image=picture["data"])], [])))
        models = []

        async def vision(config, urls, question):
            models.append(config.model)
            assert "二维复绘" not in config.instructions
            return '{"observations":[{"image":1,"detail":"26 mm","evidence":"尺寸","status":"observed"}]}'

        async def react(query, prompt, *tools, **kwargs):
            available = {tool.name: tool for tool in tools}
            if REQUEST_MODEL.get()["name"] == "first":
                await available["search_online"].invoke({"query": "spec"})
                await available["read_web_document"].invoke({"url": url})
                await available["inspect_web_images"].invoke({"url": url})
            else:
                assert not {"search_online", "read_web_document", "inspect_web_images"} & available.keys()
            await available["remember_context"].invoke({})
            return "结束"

        monkeypatch.setattr("document_sources.ask_images", vision)
        monkeypatch.setattr("live_modeling.agent.run_react", react)
        for name in ("first", "second"):
            body = Request(action="send", user_id=session.owner, session=session.id, text="记住参数",
                           images=[picture], web_search=name == "first",
                           model_config_override=dict(name=name, url="https://example.org/v1", key="test"))
            await invoke_request(body, host.control)
        for enabled in (True, False):
            await session.execute(*session.queue.get_nowait()[1:])
            assert "已记住" in session.status
            assert bool(session.state()["webSources"]) == enabled
            assert REQUEST_MODEL.get() is None
        assert models == ["first", "first", "second"]
        lookup.assert_awaited_once_with("spec")
    asyncio.run(scenario())
