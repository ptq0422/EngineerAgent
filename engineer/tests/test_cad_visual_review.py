import base64
import tempfile
from uuid import UUID, uuid4

from pydantic import ValidationError
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from starlette.exceptions import HTTPException

import cad_visual_review as visual
import engineering_runtime as runtime
from engineering_tasks import TaskStore


class VisualReviewTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "archive.dwg"
        self.path.write_bytes(b"saved")
        self.store = Mock()
        self.task = {"id": "task", "owner": "me", "thread": "cad", "revision": 1, "kind": "create", "plan": {},
                     "status": "completed", "result": {"verified": True, "requirements": [{"passed": False}]}}
        self.store.get.return_value = self.task
        self.store.change.side_effect = lambda owner, key, change: change(self.task)
        real = TaskStore(self.root)
        real.checkpoint(self.task, self.task["result"], self.path)
        self.store.recovered_record = real.recovered_record
        self.body = runtime.TaskRequest(user_id="me", thread_id="cad", task_id="task", action="cad_plot")
        self.encoded = base64.b64encode(b"rendered").decode()
        self.enterContext(patch.object(runtime, "STORE", self.store))
        self.enterContext(patch.object(visual, "available_models", return_value=["vision"]))
        self.plot = self.enterContext(patch.object(visual, "render_archive", return_value=(self.encoded, None)))
        self.reader = self.enterContext(patch.object(visual, "read_visual_sources", new_callable=AsyncMock))
        self.reader.return_value = []

    async def test_preview_local_review_separate(self):
        preview = await runtime.request(self.body)
        self.reader.assert_not_called()
        self.assertEqual(preview["image"], self.encoded)
        self.body.action = "cad_review"
        self.body.model_profile = "vision"
        self.body.image_digest = preview["imageDigest"]
        previous = visual.REQUEST_MODEL.get()
        review = await runtime.request(self.body)
        self.assertEqual(previous, visual.REQUEST_MODEL.get())
        self.assertEqual(self.reader.call_args.args[0][0]["image"], preview["image"])
        self.assertEqual(self.task["result"]["visualReview"], review)
        self.assertEqual(review["observations"], [])
        self.assertNotIn("image", review)
        self.assertEqual(self.task["result"]["requirements"], [{"passed": False}])

    async def test_changed_render_or_archive_never_sent(self):
        preview = await runtime.request(self.body)
        self.body.action = "cad_review"
        self.body.model_profile = "vision"
        self.body.image_digest = preview["imageDigest"]
        self.plot.return_value = ("YQ==", None)
        with self.assertRaises(HTTPException):
            await runtime.request(self.body)
        self.path.write_bytes(b"modified")
        self.plot.reset_mock()
        with self.assertRaises(HTTPException):
            await runtime.request(self.body)
        self.plot.assert_not_called()
        self.reader.assert_not_called()

    async def test_wrong_thread_kind_and_incomplete(self):
        for key, value in [("thread", "other"), ("kind", "wps"), ("status", "failed")]:
            with patch.dict(self.task, {key: value}), self.assertRaises(HTTPException):
                await runtime.request(self.body)
        self.plot.assert_not_called()

    async def test_focus_and_source_bound_to_preview(self):
        self.body.plot_focus = (0.5, 0.3)
        self.body.review_attachment = uuid4()
        source = {"path": "上传/数据.xlsx", "sha256": "a"*64, "review_text": "D6=20"}
        self.task["plan"]["drawingParameters"] = [{"evidence": [{"sha256": "a"*64}]}]
        self.plot.return_value = (self.encoded, "YQ==")
        with patch.object(visual, "_cached_attachment", return_value=source):
            preview = await runtime.request(self.body)
            self.assertTrue(preview["reference"]["matched"])
            self.body.action = "cad_review"
            self.body.model_profile = "vision"
            self.body.image_digest = preview["previewDigest"]
            source["review_text"] = "D6=25"
            with self.assertRaises(HTTPException):
                await runtime.request(self.body)
            source["review_text"] = "D6=20"
            self.plot.return_value = (self.encoded, "Yg==")
            with self.assertRaises(HTTPException):
                await runtime.request(self.body)
            self.reader.assert_not_called()
            self.plot.return_value = (self.encoded, "YQ==")
            review = await runtime.request(self.body)
            self.assertEqual(self.reader.call_args.kwargs["reference_text"], "D6=20")
            self.assertEqual(self.reader.call_args.args[0][1]["image"], preview["detail"])
            self.assertNotIn("text", review["source"])
            self.assertNotIn("detail", review)

    async def test_pdf_reference_requires_owner_and_available_page(self):
        import agent_backend as app
        owner = uuid4()
        self.task["owner"] = self.body.user_id = str(owner)
        path = Path(__file__).resolve().parents[1] / "public" / "samples" / "mounting-plate.pdf"
        with patch.object(app, "DATA", self.root):
            upload = await app.extract_chat_attachment(app.ChatAttachment(
                user_id=owner, name=path.name, for_review=True,
                content_base64=base64.b64encode(path.read_bytes()).decode()))
            self.body.review_attachment = UUID(upload["attachmentId"])
            self.task["plan"]["attachmentDigests"] = [{"path": "上传/"+path.name, "sha256": "b"*64}]
            preview = await runtime.request(self.body)
            self.assertFalse(preview["reference"]["matched"])
            self.assertEqual(preview["reference"]["location"], "第 1 页")
            self.body.action = "cad_review"
            self.body.model_profile = "vision"
            self.body.image_digest = preview["previewDigest"]
            review = await runtime.request(self.body)
            self.assertEqual(self.reader.call_args.args[0][-1]["image"], preview["reference"]["image"])
            self.assertNotIn("image", review["source"])
            self.body.review_page = 4
            with self.assertRaises(HTTPException):
                await runtime.request(self.body)
            self.body.review_page = 1
            self.task["owner"] = str(uuid4())
            with self.assertRaises(HTTPException):
                await runtime.request(self.body)
            self.reader.assert_awaited_once()

    def test_invalid_focus(self):
        for point in [[1.2, 0], [0, -0.01], [0, float("nan")], [1]]:
            with self.assertRaises(ValidationError):
                runtime.TaskRequest(user_id="me", plot_focus=point)

    async def test_timeout_and_model_failure_preserve_acceptance(self):
        self.plot.side_effect = TimeoutError()
        with self.assertRaises(HTTPException):
            await runtime.request(self.body)
        self.plot.side_effect = None
        preview = await runtime.request(self.body)
        self.body.action = "cad_review"
        self.body.model_profile = "vision"
        self.body.image_digest = preview["imageDigest"]
        self.reader.side_effect = HTTPException(502, "unavailable")
        previous = visual.REQUEST_MODEL.get()
        with self.assertRaises(HTTPException):
            await runtime.request(self.body)
        self.assertEqual(previous, visual.REQUEST_MODEL.get())
        self.store.change.assert_not_called()
