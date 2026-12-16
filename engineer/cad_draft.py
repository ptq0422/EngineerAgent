"""Request-local edits to an unvalidated CAD drafting tool submission."""

from copy import deepcopy
import json
import re
from typing import Literal, get_args

from pydantic import BaseModel, Field

DraftSection = Literal["features", "views", "operations", "annotations", "requirements", "point_links", "hole_patterns"]


def expand_feature_rows(plan):
    """Decode short tool input before binding, draft patches and normal validation."""
    if not isinstance(plan, dict) or not isinstance(plan.get("features"), list):
        return plan
    def unpack(row):
        if isinstance(row, list) and len(row) in (4, 5) and isinstance(row[3], dict):
            item = dict(id=row[0], kind=row[1], view=row[2], geometry=row[3])
            if len(row) == 5:
                item["properties"] = row[4]
            return item
        return row
    return {**plan, "features": [unpack(row) for row in plan["features"]]}


class DraftChange(BaseModel):
    section: DraftSection | None = Field(default=None, description="仅在多个分组使用同一 ID 时需要指定。")
    id: str = Field(min_length=1, max_length=100)
    values: dict = Field(min_length=1, max_length=25,
                         description="仅填写改动字段。对象内递归合并，列表整体替换，null 删除字段。")


class DraftPatch(BaseModel):
    revision: int = Field(ge=1)
    changes: list[DraftChange] = Field(min_length=1, max_length=40)


class DraftRead(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=15)


def _merge(target, values):
    for key, value in values.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            _merge(target[key], value)
        else:
            target[key] = deepcopy(value)


class DrawingDraft:
    def __init__(self):
        self.revision = 0
        self.payload = None

    def remember(self, payload):
        self.revision += 1
        self.payload = deepcopy(payload) if isinstance(payload.get("plan"), dict) else None

    def read(self, ids):
        if self.payload is None:
            raise ValueError("本轮没有可读取的二维图纸草稿。")
        return [row for row in self._objects() if row["object"]["id"] in ids]

    def _objects(self):
        return [
            {"section": section, "object": item}
            for section in get_args(DraftSection)
            for item in self._records(section)
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]

    def error_context(self, error):
        if self.payload is None:
            return {}
        objects = self._objects()
        mentions = set(re.findall(r"[\w.-]+", error))
        for section, number in re.findall(r"(\w+)\.(\d+)", error):
            rows = self._records(section)
            if int(number) < len(rows) and isinstance(row := rows[int(number)], dict):
                if isinstance(row.get("id"), str):
                    mentions.add(row["id"])
        direct = [row for row in objects if row["object"]["id"] in mentions]
        references = {row["object"].get("target") for row in direct if isinstance(row["object"].get("target"), str)}
        for row in direct:
            expected = json.dumps(row["object"].get("expected", {}), ensure_ascii=False)
            references.update(re.findall(r'"([\w.-]+):[\w.-]+"', expected))
        related = [row for row in objects if row not in direct and (
            row["object"]["id"] in references
            or row["section"] in {"annotations", "operations"} and references.intersection(
                re.findall(r"[\w.-]+", json.dumps(row["object"].get("inputs", {}), ensure_ascii=False)))
        )]
        return {"draft_revision": self.revision, "draft_related_objects": (direct + related)[:12]}

    def _records(self, section):
        rows = self.payload["plan"].get(section)
        return rows if isinstance(rows, list) else []

    def apply(self, patch):
        if self.payload is None or patch.revision != self.revision:
            raise ValueError("草稿版本已变化，请读取当前草稿版本后重新提交局部修改。")
        candidate = deepcopy(self.payload)
        for change in patch.changes:
            sections = [change.section] if change.section else get_args(DraftSection)
            matches = []
            for section in sections:
                rows = candidate["plan"].get(section)
                if isinstance(rows, list):
                    matches.extend(row for row in rows if isinstance(row, dict) and row.get("id") == change.id)
            if len(matches) != 1:
                raise ValueError(f"草稿中未找到唯一对象 {change.id}，请按 ID 读取后核对。")
            if "id" in change.values:
                raise ValueError("局部修改使用原对象 ID；如需重命名，请提交完整计划并更新引用。")
            _merge(matches[0], change.values)
        return candidate
