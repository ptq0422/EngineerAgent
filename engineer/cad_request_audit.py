"""Request-level CAD audit. Store identifiers and decisions, never chat text or credentials."""
import asyncio
from contextlib import contextmanager
import json
import logging
import sqlite3
from uuid import uuid4

from starlette.exceptions import HTTPException

from agent_activity import CURRENT
from engineering_tasks import now


class UnboundChange(ValueError):
    def __init__(self, cells, message):
        self.cells = sorted(cells)
        super().__init__(message)


class RequestAudit:
    def __init__(self, store, body, origin):
        self.store = store
        self.owner, self.thread = str(body.user_id), body.thread_id
        self.key = (origin.request_id if origin else None) or body.request_id or uuid4().hex
        self.data = dict(started=now(), outcome="running", attachmentCount=len(body.attachment_ids))
        self.row = None

    def start(self, route):
        self.data["route"] = route
        if self.row is None:
            self._save()

    def _save(self):
        try:
            with self.store.connect() as db:
                payload = json.dumps(self.data)
                if self.row is None:
                    self.row = db.execute(
                        "INSERT INTO cad_requests(owner,thread,request_key,document) VALUES(?,?,?,?)",
                        (self.owner, self.thread, self.key, payload)).lastrowid
                else:
                    db.execute("UPDATE cad_requests SET document=? WHERE id=?", (payload, self.row))
        except sqlite3.Error:
            logging.exception("CAD request audit write failed")

    def result(self, response):
        tasks = response.get("engineeringTasks") or []
        if len(tasks) == 1:
            task = tasks[0]
            plan = task["plan"]
            if plan.get("cadReportSource"):
                self.start("report")
            elif plan.get("excelRevision"):
                self.start("excel")
            elif task["kind"] == "create" and plan.get("revisionBase"):
                self.start("revision")
        if not self.data.get("route") and any(t["kind"] in ("create", "modify") for t in tasks):
            self.start("cad")
        self.data["tasks"] = [t["id"] for t in tasks]
        self.data["outcome"] = ("planned" if tasks else "clarification" if response.get("workflowClarification")
                                else "delivered" if response.get("cadId") else "no_plan")

    @contextmanager
    def recording(self):
        try:
            yield
        except asyncio.CancelledError:
            self.data["outcome"] = "cancelled"
            raise
        except HTTPException as exc:
            self.data.update(http=exc.status_code, outcome="blocked" if self.data.get("cells") else
                             "rejected" if 400 <= exc.status_code < 500 else "error")
            raise
        except Exception as exc:
            self.data.update(outcome="error", error=type(exc).__name__)
            raise
        finally:
            if self.data.get("route"):
                context = CURRENT.get()
                self.data["events"] = [{"name": e["name"], "status": e["status"]}
                                       for e in (context[0] if context else []) if e.get("name") and e.get("kind") == "tool"]
                self.data["ended"] = now()
                self._save()
