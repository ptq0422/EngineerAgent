import asyncio
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from starlette.exceptions import HTTPException

import agent_backend as app
from cad_plan_audit import audit_requests, checkpoint, request_rows
from cad_request_audit import RequestAudit
from engineering_tasks import TaskStore


class RequestAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(Path(folder.name))
        self.body = app.ChatRequest(user_id=uuid4(), request_id="request-1", thread_id="one",
            messages=[dict(role="user", content="按新版 Excel 更新当前图纸，另改私密参数")])

    async def test_mixed_instructions_and_missing_attachment_leave_no_task(self):
        from workflow_routing import WorkflowStep

        async def route(app, body, origin, *args):
            return origin, [WorkflowStep(action="cad_revision", request=origin.content)]

        with patch.object(app, "STORE", self.store), patch("chat_workflows._semantic_steps", route):
            for text in [self.body.messages[0].content, "按新版 Excel 更新当前图纸"]:
                self.body.messages[0].content = text
                with self.assertRaises(HTTPException):
                    await app.invoke_request(self.body, app.chat)
        rows = request_rows(self.store.path)
        self.assertEqual(["instruction", "selection"], [r["stage"] for r in rows])
        self.assertEqual(["rejected"] * 2, [r["outcome"] for r in rows])
        self.assertNotIn("私密参数", str(rows))
        self.assertEqual(rows[1:], request_rows(self.store.path, rows[0]["cursor"]))
        self.assertEqual(0, checkpoint(self.store.path))

    def test_failure_cancellation_and_non_cad(self):
        for exception in (asyncio.CancelledError(), RuntimeError("secret")):
            audit = RequestAudit(self.store, self.body, None)
            with self.assertRaises(type(exception)), audit.recording():
                audit.start("create")
                raise exception
        ordinary = RequestAudit(self.store, self.body, None)
        with ordinary.recording():
            ordinary.result({"text": "hello"})
        rows = request_rows(self.store.path)
        self.assertEqual(["cancelled", "error"], [r["outcome"] for r in rows])
        self.assertNotIn("secret", str(rows))

    def test_clarification_and_delivery_use_one_request_with_live_status(self):
        owner = self.body.user_id
        first = RequestAudit(self.store, self.body, None)
        with first.recording():
            first.start("create")
            first.result({"workflowClarification": {"groups": ["cad"]}})
        task = self.store.create(owner, "one", "cad:request-1", "create", {})
        second = RequestAudit(self.store, self.body, None)
        with second.recording():
            second.start("create")
            second.result({"engineeringTasks": [task]})
        self.store.confirm(owner, task["id"], 1)
        self.store.state(task, "completed", result={"verified": True, "savedPath": "test.dwg"})
        conflict = RequestAudit(self.store, self.body.model_copy(update={"request_id": "request-2"}), None)
        with self.assertRaises(HTTPException), conflict.recording():
            conflict.start("excel")
            conflict.data["cells"] = ["CAD 验收!G2"]
            raise HTTPException(422, "blocked")
        rows = request_rows(self.store.path)
        self.assertTrue(rows[1]["linked"][0]["confirmed"])
        with redirect_stdout(StringIO()) as out:
            audit_requests(rows)
        self.assertIn("独立请求 2", out.getvalue())
        self.assertIn("完成并校验 1/1", out.getvalue())
        self.assertIn("整批拦截", out.getvalue())
        self.assertIn("G2", out.getvalue())

    def test_old_database_stays_read_only(self):
        legacy = self.store.root / "legacy.db"
        sqlite3.connect(legacy).close()
        self.assertEqual([], request_rows(legacy))
        self.assertEqual(0, legacy.stat().st_size)
