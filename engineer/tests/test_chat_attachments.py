import asyncio
import base64
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
from docx import Document
from openpyxl import Workbook
from PIL import Image

from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_backend import ChatAttachment, extract_chat_attachment
from document_sources import chat_reference_documents, load_visuals, read_visual_sources, source_catalog, workspace_visuals
from web_visuals import public_target, web_visuals
from agent_activity import track
from document_sources import load_parameter_sources


class ChatAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.owner = uuid4()
        override = patch("agent_backend.DATA", self.data)
        override.start()
        self.addCleanup(override.stop)

    async def upload(self, name, content):
        return await extract_chat_attachment(ChatAttachment(user_id=self.owner, name=name,
                                     content_base64=base64.b64encode(content).decode("ascii")))

    async def test_pdf_provides_page_text_and_an_owner_scoped_image(self):
        path = Path(__file__).resolve().parents[1] / "public" / "samples" / "mounting-plate.pdf"
        result = await self.upload(path.name, path.read_bytes())
        self.assertIn("[第 1 页]", result["content"])
        attachment_ids = [UUID(result["attachmentId"])]
        images, notices = load_visuals(self.data, self.owner, attachment_ids)
        self.assertEqual("第 1 页", images[0]["location"])
        self.assertEqual([], notices)
        with self.assertRaises(HTTPException):
            load_visuals(self.data, uuid4(), attachment_ids)

    async def test_docx_provides_text_tables_and_embedded_images(self):
        pic, buffer = io.BytesIO(), io.BytesIO()
        Image.new("RGB", (80, 50), "white").save(pic, format="PNG")
        pic.seek(0)
        document = Document()
        document.add_heading("工程要求", level=1)
        document.add_table(rows=1, cols=2).rows[0].cells[0].text = "尺寸记录"
        document.add_picture(pic)
        document.save(buffer)
        result = await self.upload("说明.docx", buffer.getvalue())
        self.assertIn("[工程要求]\n尺寸记录", result["content"])
        images, _ = load_visuals(self.data, self.owner, [UUID(result["attachmentId"])])
        self.assertEqual("插图 1", images[0]["location"])

    async def test_xlsx_keeps_worksheet_and_cell_addresses_through_blank_rows_and_columns(self):
        buffer = io.BytesIO()
        workbook = Workbook()
        workbook.active.title = "规格"
        workbook.active["C4"] = "孔径"
        workbook.active["E4"] = 16
        workbook.active["AA9"] = 0
        workbook.active["E3"] = "数值"
        workbook.active["F3"] = "单位"
        workbook.active["F4"] = "mm"
        workbook.active["E5"] = 4
        workbook.active["F5"] = "个"
        workbook.save(buffer)
        result = await self.upload("规格.xlsx", buffer.getvalue())
        self.assertEqual(("规格.xlsx", "[规格]\nE3=数值 | F3=单位\nC4=孔径 | E4=16 | F4=mm\nE5=4 | F5=个\nAA9=0"),
                         (result["name"], result["content"]))
        attachment_id = UUID(result["attachmentId"])
        manifest, = load_parameter_sources(self.data, self.owner, [attachment_id])["上传/规格.xlsx"].values()
        self.assertEqual({"规格": {"E4": 16, "E5": 4, "AA9": 0}}, manifest["numeric_cells"])
        catalog = source_catalog([{"path": "外部引用/规格.xlsx", "content": "[规格]\nAA9=0"}],
                                 [], {"上传/规格.xlsx": {"v1": manifest}})
        self.assertEqual(["上传/规格.xlsx"], [s["path"] for s in catalog if s.get("numeric_sheet")])
        self.assertEqual({"规格": {"E4": "mm", "E5": "count"}}, manifest["cell_units"])
        self.assertEqual(([], []), load_visuals(self.data, self.owner, [attachment_id]))

    async def test_archived_workbook_reference_is_reopened_for_a_later_request(self):
        buffer = io.BytesIO()
        workbook = Workbook()
        workbook.active.title = "运动参数"
        workbook.active["B3"] = "滑台行程"
        workbook.active["C3"] = 160
        workbook.active["D3"] = "mm"
        workbook.save(buffer)
        workspace = self.data / "workspace"
        external = workspace / "外部引用"
        external.mkdir(parents=True)
        (external / "M15-K.xlsx").write_bytes(buffer.getvalue())
        result = await self.upload("M15-K.xlsx", buffer.getvalue())
        reference = {"kind": "document", "path": "外部引用/M15-K.xlsx", "attachmentId": result["attachmentId"]}

        documents = chat_reference_documents(self.data, self.owner, [reference], [workspace])

        self.assertIn("[运动参数]", documents[0]["content"])
        self.assertIn("C3=160", documents[0]["content"])
        self.assertEqual("外部引用/M15-K.xlsx", documents[0]["path"])

    async def test_units_in_value_headers_are_scoped(self):
        workbook = Workbook()
        for row in [("数值 (mm)", "备注"), (10, 12), ("数值（厘米）", None), (2, None),
                    ("数值", None), (4, None), ("数值(mm)", "单位"), (8, "cm")]:
            workbook.active.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        result = await self.upload("尺寸.xlsx", buffer.getvalue())
        sources = load_parameter_sources(self.data, self.owner, [UUID(result["attachmentId"])])
        manifest, = sources["上传/尺寸.xlsx"].values()
        self.assertEqual(manifest["cell_units"], {"Sheet": {"A2": "mm", "A4": "cm"}})

    async def test_scan_without_text_can_be_sent_for_visual_reading(self):
        buffer = io.BytesIO()
        Image.new("RGB", (100, 120), "white").save(buffer, format="PDF")
        result = await self.upload("扫描件.pdf", buffer.getvalue())
        self.assertEqual("", result["content"])
        images, _ = load_visuals(self.data, self.owner, [UUID(result["attachmentId"])])
        self.assertEqual("第 1 页", images[0]["location"])
        def recognize(request):
            self.assertIn(b"data:image/jpeg;base64,", request.content)
            content = '{"observations":[{"image":1,"detail":"孔径字样模糊","evidence":"左下角标注","status":"uncertain"}]}'
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        session = httpx.MockTransport(recognize)
        config = SimpleNamespace(api_base="http://vision.local/v1", api_key="test")
        with patch("document_sources.model_configs", return_value=(config, SimpleNamespace(model_name="vision"))), \
             patch.object(httpx.HTTPTransport, "handle_request", side_effect=session.handle_request):
            observations = await read_visual_sources(images, "读取孔径")
        self.assertEqual("uncertain", observations[0]["status"])
        self.assertEqual([{"id": 1, "path": "上传/扫描件.pdf", "location": "第 1 页"}], source_catalog([], observations))

    async def test_rejects_path_like_filename(self):
        body = ChatAttachment(user_id=uuid4(), name="../spec.pdf",
                              content_base64=base64.b64encode(b"fixture").decode("ascii"))
        with self.assertRaises(HTTPException) as error:
            await extract_chat_attachment(body)
        self.assertEqual(422, error.exception.status_code)

    async def test_visual_review_keeps_images_in_source_order(self):
        images = [
            {"path": "DWG", "location": "全图", "image": "YQ=="},
            {"path": "资料", "location": "第4页 图1", "image": "Yg=="},
        ]

        def recognize(request):
            payload = json.loads(request.content)
            system, user = payload["messages"]
            self.assertEqual("对照两张图", system["content"])
            question, drawing, reference = user["content"]
            self.assertIn("规格表", question["text"])
            self.assertIn("图像 2 · 资料 · 第4页 图1", question["text"])
            self.assertTrue(drawing["image_url"]["url"].endswith("YQ=="))
            self.assertTrue(reference["image_url"]["url"].endswith("Yg=="))
            answer = '{"observations":[{"image":2,"detail":"截面","evidence":"图1","status":"observed"}]}'
            return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

        config = SimpleNamespace(api_base="http://vision.local/v1", api_key="test")
        with patch("document_sources.model_configs", return_value=(config, SimpleNamespace(model_name="vision"))), \
             patch.object(httpx.HTTPTransport, "handle_request", side_effect=recognize) as calls:
            rows = await read_visual_sources(images, "核对", review_prompt="对照两张图", reference_text="规格表")
        self.assertEqual(1, calls.call_count)
        self.assertEqual(("资料", "第4页 图1"), (rows[0]["path"], rows[0]["location"]))

    async def test_responses_mode_uses_image_inputs_and_reads_output_text(self):
        def recognize(request):
            payload = json.loads(request.content)
            self.assertEqual("/v1/responses", request.url.path)
            self.assertFalse(payload["store"])
            self.assertEqual("input_image", payload["input"][0]["content"][-1]["type"])
            self.assertIn("按视图记录", payload["instructions"])
            self.assertIn("定性观察", payload["instructions"])
            self.assertIn("不要按比例推算", payload["instructions"])
            text = '{"observations":[{"image":1,"detail":"俯视外轮廓左端收窄","evidence":"俯视图左端","status":"observed"}]}'
            return httpx.Response(200, json={"output": [{"type": "reasoning"}, {
                "type": "message", "content": [{"type": "output_text", "text": text}],
            }]})

        session = httpx.MockTransport(recognize)
        config = SimpleNamespace(api_base="http://vision.local/v1", api_key="test", api_mode="responses")
        with patch("document_sources.model_configs", return_value=(config, SimpleNamespace(model_name="vision"))), \
             patch.object(httpx.HTTPTransport, "handle_request", side_effect=session.handle_request):
            observations = await read_visual_sources(
                [{"path": "图纸.pdf", "location": "第 1 页", "image": "test"}], "按图复绘", cad_drawing=True,
            )
        self.assertEqual("俯视外轮廓左端收窄", observations[0]["detail"])
        self.assertEqual("第 1 页", observations[0]["location"])

    @patch("model_retry.DELAYS", (0, 0, 0, 0))
    async def test_visual_channel_rate_limit_names_the_failure(self):
        def recognize(request):
            return httpx.Response(429, json={"error": {"type": "rate_limit_error"}})

        session = httpx.MockTransport(recognize)
        config = SimpleNamespace(api_base="http://vision.local/v1", api_key="test", api_mode="responses")
        with patch("document_sources.model_configs", return_value=(config, SimpleNamespace(model_name="vision"))), \
             patch.object(httpx.HTTPTransport, "handle_request", side_effect=session.handle_request):
            with self.assertRaises(HTTPException) as error:
                await read_visual_sources([{"path": "图纸.pdf", "location": "第 1 页", "image": "test"}], "读尺寸")
        self.assertEqual(429, error.exception.status_code)
        self.assertIn("识读被模型通道限流", error.exception.detail)

    @patch("model_retry.DELAYS", (0, 0, 0, 0))
    async def test_visual_gateway_failure_is_visible_in_activity(self):
        session = httpx.MockTransport(
            lambda request: httpx.Response(503, json={"error": {"type": "api_error"}}))
        config = SimpleNamespace(api_base="http://vision.local/v1", api_key="test", api_mode="responses")
        with patch("document_sources.model_configs", return_value=(config, SimpleNamespace(model_name="vision"))), \
             patch.object(httpx.HTTPTransport, "handle_request", side_effect=session.handle_request), track(self.owner, uuid4()) as events:
            with self.assertRaises(HTTPException) as error:
                await read_visual_sources([{"path": "图纸.pdf", "location": "第 1 页", "image": "test"}], "读尺寸")
        self.assertIn("HTTP 503", error.exception.detail)
        self.assertEqual(4, sum(e["name"] == "retry_model" for e in events))
        self.assertEqual("failed", events[0]["status"])
        self.assertEqual(error.exception.detail, events[0]["detail"])

    async def test_rejects_corrupt_document(self):
        with self.assertRaises(HTTPException) as error:
            await self.upload("scan.pdf", b"fixture")
        self.assertEqual(422, error.exception.status_code)

    async def test_workspace_image_reads_scoped_relative_path(self):
        workspace = self.data / "workspace"
        images = workspace / "reference"
        images.mkdir(parents=True)
        Image.new("RGB", (50, 30), "blue").save(images / "shape.png")
        Image.new("RGB", (50, 30), "red").save(self.data / "outside.png")
        files, notices = workspace_visuals(workspace, ["reference/shape.png", "../outside.png"])
        self.assertEqual(["reference/shape.png"], [file["path"] for file in files])
        self.assertEqual(1, len(notices))
        self.assertTrue(base64.b64decode(files[0]["image"]).startswith(b"\xff\xd8"))

    async def test_web_image_uses_public_address_and_resolves_relative_source(self):
        picture = io.BytesIO()
        Image.new("RGB", (50, 30), "blue").save(picture, format="PNG")
        url = "https://example.com/manual/index.html"
        def upstream(request):
            self.assertEqual("93.184.215.14", request.url.host)
            self.assertEqual("example.com", request.headers["host"])
            self.assertEqual("example.com", request.extensions["sni_hostname"])
            if request.url.path == "/manual/index.html":
                return httpx.Response(200, headers={"Content-Type": "text/html"},
                                      text='<img src="figures/layout.png" alt="Controller layout">')
            self.assertEqual("/manual/figures/layout.png", request.url.path)
            return httpx.Response(200, headers={"Content-Type": "image/png"}, content=picture.getvalue())
        session = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        loop = asyncio.get_running_loop()
        getaddrinfo = AsyncMock(return_value=[(2, 1, 6, "", ("93.184.215.14", 443))])
        with patch.object(loop, "getaddrinfo", getaddrinfo), patch("web_visuals.httpx.AsyncClient", return_value=session):
            images, notices = await web_visuals(url)
        self.assertEqual([], notices)
        self.assertEqual(("Controller layout", url, "https://example.com/manual/figures/layout.png"),
                         (images[0]["location"], images[0]["path"], images[0]["image_url"]))
        with self.assertRaises(ValueError):
            await public_target("https://127.0.0.1/private")


if __name__ == "__main__":
    unittest.main()
