"""Task-local SolidWorks MCP requests, replies, and native server logs."""
import codecs
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from time import time
from uuid import uuid4


CURRENT_TRACE = ContextVar("solidworks_task_trace", default=None)
logger = logging.getLogger(__name__)


class SolidWorksTrace:
    def __init__(self, directory):
        self.directory = directory
        self.step = None

    def new_session(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory / f"session-{uuid4().hex}.log"

    def _node_file(self, source, step):
        key = sha256(step.encode("utf-8")).hexdigest()
        return self.directory / f"{key}.{source}.log"

    @contextmanager
    def call(self, session, name, arguments):
        step = self.step
        call_id = uuid4().hex
        start = session.stat().st_size if session and session.exists() else 0
        identity = {"call": call_id, "node": step, "tool": name,
                    "session": session.stem if session else None}

        def append(values):
            line = json.dumps({**identity, "timestamp": time(), **values}, ensure_ascii=False, default=str) + "\n"
            with (self.directory / "mcp.jsonl").open("a", encoding="utf-8", newline="\n") as out:
                out.write(line)
            if step:
                with self._node_file("mcp", step).open("a", encoding="utf-8", newline="\n") as out:
                    out.write(line)

        try:
            append({"event": "request", "arguments": arguments})
        except OSError:
            logger.warning("Could not persist SolidWorks MCP request", exc_info=True)
        outcome = {}
        try:
            yield outcome
        except BaseException as exc:
            outcome.update(exception=type(exc).__name__, error=getattr(exc, "detail", None) or str(exc))
            raise
        finally:
            try:
                end = session.stat().st_size if session and session.exists() else start
                append({"event": "response", "comStart": start, "comEnd": end, **outcome})
                if step and session and end > start:
                    with session.open("rb") as source, self._node_file("com", step).open("ab") as out:
                        out.write(f"\n--- {name} {call_id} [{start}:{end}] ---\n".encode())
                        source.seek(start)
                        remaining = end - start
                        while remaining and (chunk := source.read(min(remaining, 65536))):
                            out.write(chunk)
                            remaining -= len(chunk)
            except OSError:
                logger.warning("Could not persist SolidWorks MCP response and COM trace", exc_info=True)

    def read(self, source, *, node=None, session=None, offset=0, limit=12000):
        sessions = {path.stem: path for path in sorted(self.directory.glob("session-*.log"))}
        if source == "com" and not (node or session) and len(sessions) == 1:
            session = next(iter(sessions))
        if session:
            path = sessions.get(session) if source == "com" and node is None else None
        elif node:
            path = self._node_file(source, node)
        else:
            path = self.directory / "mcp.jsonl" if source == "mcp" else None
        if path is None or not path.is_file():
            return {"text": "", "next_offset": None, "sessions": list(sessions),
                    "available": False,
                    **({"message": "多个 COM 会话，请从 sessions 中选择会话，或指定原任务图节点 ID。"}
                       if source == "com" and not (node or session) and sessions else {})}
        with path.open("rb") as stream:
            stream.seek(min(offset, path.stat().st_size))
            data = stream.read(limit + 1)
        more = len(data) > limit
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        text = decoder.decode(data[:limit], final=not more)
        consumed = min(len(data), limit) - len(decoder.getstate()[0])
        return {"text": text, "next_offset": offset + consumed if more else None,
                "sessions": list(sessions), "available": True}

    def failure_details(self, node, tool):
        """Pair the last actual invocation with its own response, excluding executor probes."""
        path = self._node_file("mcp", node)
        if not path.is_file():
            return {}
        details = {}
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("tool") != tool:
                    continue
                if row.get("event") == "request":
                    args = row.get("arguments", {})
                    encoded = json.dumps(args, ensure_ascii=False)
                    details = {"call": row["call"], "actual_arguments": args if len(encoded) <= 3200 else
                               {"preview": encoded[:3200], "truncated": True, "digest": sha256(encoded.encode()).hexdigest()}}
                elif row.get("event") == "response" and details and details["call"] == row.get("call"):
                    result = row.get("result") or {}
                    if isinstance(result, dict):
                        details["response"] = {k: str(result[k])[:600] for k in ("status", "message", "error_type", "hint") if k in result}
                        data = result.get("data")
                        if isinstance(data, dict) and "failed_index" in data and isinstance(data.get("completed"), list):
                            details["batch"] = {"failed_index": data["failed_index"], "tool": data.get("failed_tool"),
                                                "node": data.get("node"), "completed": len(data["completed"]),
                                                "last_completed": json.dumps(data["completed"][-1:], ensure_ascii=False)[:700]}
                    if row.get("error"):
                        details["exception"] = str(row["error"])[:600]
        return details

    def modeling_evidence(self, steps):
        evidence = []
        for node in steps:
            path = self._node_file("mcp", node)
            if not path.is_file():
                continue
            latest = {}
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("event") != "response" or row.get("tool") == "list_open_documents":
                        continue
                    result = row.get("result")
                    if not isinstance(result, dict):
                        result = {"error": row.get("error")} if row.get("error") else {}
                    if isinstance(result.get("bodies"), list):
                        result = {**result, "bodies": result["bodies"][:8]}
                    latest[row["tool"]] = {"node": node, "tool": row["tool"],
                                           "result": json.dumps(result, ensure_ascii=False)[:1900]}
            evidence.extend(latest.values())
        return evidence
