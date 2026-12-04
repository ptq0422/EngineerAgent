import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_backend import ChatAttachment, extract_chat_attachment


class ChatAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_extracts_supported_document_into_request_context(self):
        body = ChatAttachment(user_id=uuid4(), name="图纸说明.pdf",
                              content_base64=base64.b64encode(b"fixture").decode("ascii"))
        with patch("agent_backend.file_chunks", return_value=[{"section": "第 1 页", "text": "尺寸说明"}]) as extract:
            result = await extract_chat_attachment(body)
        self.assertEqual({"name": "图纸说明.pdf", "content": "[第 1 页]\n尺寸说明"}, result)
        self.assertTrue(Path(extract.call_args.args[0]).name.endswith(".pdf"))
        self.assertFalse(Path(extract.call_args.args[0]).exists())

    async def test_rejects_path_like_filename(self):
        body = ChatAttachment(user_id=uuid4(), name="../spec.pdf",
                              content_base64=base64.b64encode(b"fixture").decode("ascii"))
        with self.assertRaises(HTTPException) as error:
            await extract_chat_attachment(body)
        self.assertEqual(422, error.exception.status_code)

    async def test_rejects_empty_extracted_content(self):
        body = ChatAttachment(user_id=uuid4(), name="scan.pdf",
                              content_base64=base64.b64encode(b"fixture").decode("ascii"))
        with patch("agent_backend.file_chunks", return_value=[]):
            with self.assertRaises(HTTPException) as error:
                await extract_chat_attachment(body)
        self.assertEqual(422, error.exception.status_code)


if __name__ == "__main__":
    unittest.main()
