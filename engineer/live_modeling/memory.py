"""Project live edits onto the same role/content history used by workbench chat."""
import hashlib
import logging
import os
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from context_budget import json_text

log = logging.getLogger(__name__)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class Exchange(BaseModel):
    query: str
    reply: str
    note: bool = False
    documents: list[dict] = Field(default_factory=list)
    observations: list[dict] = Field(default_factory=list)


class Transcript(BaseModel):
    digest: str
    blank: bool
    turns: list[Exchange]


def edit_result(before, after):
    """Record only the committed change. Native picks are valid in one mesh only."""
    start = next((i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]),
                 min(len(before), len(after)))
    changes = []
    for step in after[start:]:
        row = step.model_dump(exclude={"params": {"pick", "targets"}}, exclude_none=True)
        if step.kind == "picked":
            targets = step.params.get("targets") or [step.params.get("pick")]
            row["selection"] = [dict(kind=t["mode"], point=t["point"]) for t in targets if t]
        changes.append(row)
    return json_text(dict(status="已完成", replace_from=start + 1 if start < len(before) else 0,
                          operations=changes))


def conversation(background, turns, current, *, attached=False, failure=None):
    # Keep older material in message content so ContextBudget can shorten it.
    # The last referenced source stays intact for follow-ups without attachments.
    prior = None if attached else next((t for t in reversed(turns) if t.documents or t.observations), None)
    messages = [dict(m.model_dump(), scope="主对话") for m in background]
    def append(turn, scope):
        content = turn.query
        if turn is not prior and (turn.documents or turn.observations):
            content += "\n当轮参考资料：" + json_text(dict(documents=turn.documents, images=turn.observations))
        messages.extend([dict(role="user", content=content, scope=scope),
                         dict(role="assistant", content=turn.reply, scope=scope)])

    for turn in turns:
        append(turn, "实时建模")
    if failure:
        append(failure, "未执行")
    messages.append(dict(role="user", content=current, scope="当前指令"))
    # Explicit constraints must survive the workbench's aggressive history compression.
    return json_text({"messages": messages, "remembered_requirements": [t.query for t in turns if t.note]}), prior


class TranscriptStore:
    """Associate local history with one user's thread, exact path and saved part bytes."""
    def __init__(self, root, thread):
        self.root = root
        self.thread = thread

    def _path(self, path):
        identity = json_text([self.thread, os.path.normcase(str(path.resolve()))])
        return self.root / (hashlib.sha256(identity.encode()).hexdigest() + ".json")

    def load(self, source, digest):
        try:
            data = Transcript.model_validate_json(self._path(source).read_bytes())
            if data.digest == digest:
                return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.warning("Cannot restore live conversation", exc_info=True)
        return None

    def save(self, output, digest, turns, blank):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(output)
        pending = path.with_suffix("." + uuid4().hex)
        try:
            transcript = Transcript(digest=digest, blank=blank, turns=turns)
            pending.write_text(transcript.model_dump_json(), encoding="utf8")
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
