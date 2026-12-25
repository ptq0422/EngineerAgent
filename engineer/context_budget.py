"""Token accounting and automatic compaction for engineering model windows."""
import json
from functools import lru_cache

import tiktoken

CONTEXT_LIMIT = 250_000
COMPACTION_THRESHOLD = 200_000
COMPACTION_TARGET = 180_000
CONTEXT_LIMIT_ERROR = f"本轮必要内容超过 {CONTEXT_LIMIT // 1000}K 上下文上限。请缩短本轮输入或减少引用资料后重试。"
EXCERPT_MARKER = "\n[上下文已压缩，省略部分原文]\n"
IMAGE_TOKENS = 8192


@lru_cache(maxsize=32)
def context_encoding(model):
    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        return tiktoken.get_encoding("cl100k_base")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def estimate_tokens(value, model=""):
    return len(context_encoding(model).encode_ordinary(value if isinstance(value, str) else json_text(value)))


class ContextBudget:
    def __init__(self, model):
        self.encoding = context_encoding(model)
        self.count = lru_cache(maxsize=256)(lambda value: len(self.encoding.encode_ordinary(value)))
        self.compact_query = lru_cache(maxsize=8)(self._compact_query)

    def measure(self, messages, tools):
        parts = {"instructions": 0, "query": 0, "tool_results": 0, "tool_schemas": 0}
        for message in messages:
            key = ("instructions" if message.role in {"system", "developer"} else
                   "tool_results" if message.role == "tool" else "query")
            parts[key] += self._message_tokens(message)
        for tool in tools or ():
            parts["tool_schemas"] += 16 + self.count(json_text(tool.model_dump(exclude_none=True)))
        return {"tokens": 8 + sum(parts.values()), "parts": {key: n for key, n in parts.items() if n}}

    def _message_tokens(self, message):
        tokens = 12 + self.count(message.role + (message.name or ""))
        for part in message.content if isinstance(message.content, list) else [message.content]:
            if isinstance(part, dict) and part.get("type") in {"image_url", "input_image", "image"}:
                image = part.get("image_url")
                detail = image.get("detail") if isinstance(image, dict) else part.get("detail")
                tokens += 512 if detail == "low" else IMAGE_TOKENS
            else:
                tokens += self.count(part if isinstance(part, str) else json_text(part))
        for call in getattr(message, "tool_calls", None) or ():
            tokens += 16 + self.count(json_text(call.model_dump(exclude_none=True)))
        for field in ("tool_call_id", "reasoning_content", "provider_content"):
            if value := getattr(message, field, None):
                tokens += self.count(value if isinstance(value, str) else json_text(value))
        return tokens

    def fit(self, messages, tools):
        before = self.measure(messages, tools)
        if before["tokens"] <= COMPACTION_THRESHOLD:
            return messages, before

        result = list(messages)
        query_index = next((i for i, msg in enumerate(result) if msg.role == "user"), None)
        query = result[query_index].content if query_index is not None else None
        last_tool = max((i for i, msg in enumerate(messages) if msg.role == "tool"), default=-1)
        after = before
        for level in range(3):
            if isinstance(query, str):
                compacted = self.compact_query(query, level)
                if compacted != query:
                    result[query_index] = messages[query_index].model_copy(update={"content": compacted})
            if level:
                for index, message in enumerate(messages):
                    if message.role == "tool" and isinstance(message.content, str):
                        limit = (12_000 if level == 1 else 4_000) if index == last_tool else (4000 if level == 1 else 768)
                        excerpt = self.excerpt(message.content, limit)
                        if excerpt != message.content:
                            result[index] = message.model_copy(update={"content": excerpt})
            after = self.measure(result, tools)
            if after["tokens"] <= COMPACTION_TARGET:
                break
        if after["tokens"] > COMPACTION_TARGET:
            result = self._prune_old_tool_calls(result, after["tokens"] - COMPACTION_TARGET)
            after = self.measure(result, tools)
        return result, {**after, "compacted": after["tokens"] < before["tokens"], "tokensBefore": before["tokens"]}

    def _prune_old_tool_calls(self, messages, excess):
        # Remove a tool exchange only when all its matching results can be
        # removed together. The latest exchange is the model's immediate input.
        starts = [index for index, message in enumerate(messages) if getattr(message, "tool_calls", None)]
        removed = set()
        for start in starts[:-1]:
            call_ids = {call.id for call in messages[start].tool_calls}
            end = start + 1
            results = set()
            while end < len(messages) and messages[end].role == "tool" and messages[end].tool_call_id in call_ids:
                results.add(messages[end].tool_call_id)
                end += 1
            if results != call_ids:
                continue
            removed.update(range(start, end))
            excess -= sum(self._message_tokens(message) for message in messages[start:end])
            if excess <= 0:
                break
        return [message for index, message in enumerate(messages) if index not in removed]

    def excerpt(self, text, limit):
        if self.count(text) <= limit:
            return text
        tokens = self.encoding.encode_ordinary(text)
        remaining = limit - self.count(EXCERPT_MARKER)
        tail = remaining // 4
        return (self.encoding.decode(tokens[:remaining - tail], errors="ignore") + EXCERPT_MARKER
                + self.encoding.decode(tokens[-tail:], errors="ignore"))

    def _compact_query(self, query, level):
        # Engineering requests are JSON envelopes. Current requirements, parameters,
        # acceptance and continuation state stay intact. Tool schemas are reloadable.
        if not query.startswith("{"):
            return query
        try:
            data = json.loads(query)
        except ValueError:
            return query
        if not isinstance(data, dict):
            return query
        changed = False
        if schemas := data.get("solidworks_tool_schemas"):
            if isinstance(schemas, list) and all(isinstance(row, dict) and "name" in row for row in schemas):
                data["solidworks_tool_schemas"] = [compact_tool_definition(row) if "schema" in row else row
                                                    for row in schemas]
                changed = data["solidworks_tool_schemas"] != schemas
        history = data.get("messages")
        if level and isinstance(history, list) and all(isinstance(row, dict) for row in history):
            reduced = self._compact_history(history, level)
            if reduced != history:
                data["messages"] = reduced
                data["history_compacted"] = "较早对话已压缩。以当前用户请求和已确认工程参数为准。"
                changed = True
        if level and isinstance(data.get("continuation"), dict):
            changed = self._compact_continuation(data["continuation"], level) or changed
        return json_text(data) if changed else query

    def _compact_continuation(self, continuation, level):
        changed = False
        for key, limit in (("nearby_operations", 1500 if level == 1 else 512),
                           ("modeling_evidence", 750 if level == 1 else 384)):
            for row in continuation.get(key) or []:
                field = "arguments" if key == "nearby_operations" else "result"
                if not isinstance(row, dict) or field not in row:
                    continue
                original = row[field] if isinstance(row[field], str) else json_text(row[field])
                excerpt = self.excerpt(original, limit)
                if excerpt == original:
                    continue
                row.pop(field)
                row[f"{field}_excerpt"] = excerpt
                changed = True
        if changed:
            continuation["evidence_compacted"] = (
                "用 read_previous_plan 补读完整操作参数，或用 find_solidworks_task_nodes 和 "
                "read_solidworks_task_logs 补查节点证据。"
            )
        return changed

    def _compact_history(self, history, level):
        users = [index for index, row in enumerate(history) if row.get("role") == "user"]
        if not users:
            return history
        current = users[-1]
        recent = users[-3] if len(users) >= 3 else 0
        reduced = []
        for index, row in enumerate(history):
            content = row.get("content")
            if index >= current or not isinstance(content, str):
                reduced.append(row)
                continue
            if level == 1:
                limit = 8000 if index >= recent or index == users[0] else (2048 if row.get("role") == "user" else 768)
            else:
                if index < recent and index != users[0] and index < current - 18:
                    continue
                limit = 4000 if index == users[0] or index >= recent else 768
            reduced.append({**row, "content": self.excerpt(content, limit)})
        return reduced


def compact_tool_definition(row):
    """A tool's identity and required inputs, without the long prose and schema.

    Enough for the model to choose a tool and ask for its full schema; the
    nested JSON schema and multi-paragraph description are what cost the most.
    """
    schema = row.get("schema") or {}
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    inputs = {}
    for name in required or list(properties):
        spec = properties.get(name) or {}
        inputs[name] = spec.get("type") or ("object" if spec.get("properties") else "any")
    return {"name": row["name"],
            "verification": row.get("verification", ""),
            "brief": (row.get("description") or "").split("\n", 1)[0][:120],
            "required_inputs": inputs,
            "full_schema_via": "find_solidworks_tools"}


def compact_capability_index(index):
    """The capability index trimmed to name and a short purpose."""
    return {name: text[:80] for name, text in index.items()}
