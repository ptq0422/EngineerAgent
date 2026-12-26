"""Expose only part edits to openJiuwen. The host owns files and rollback."""
import asyncio
import json

from pydantic import BaseModel
from starlette.exceptions import HTTPException

from agent_react import ability, run_react
from .features import Edit, NATIVE, PROMPT, STEPS


class Description(BaseModel):
    name: str


class Turn:
    def __init__(self, part):
        self.part = part
        self.steps = part.head.steps
        self.dimensions = part.head.dimensions
        self.finished = False
        self.stopped = False
        self.failure = None
        self.writing = False
        self.runner = None

    def stop(self):
        self.stopped = True
        if not self.writing and self.runner and not self.runner.done():
            self.runner.cancel()

    async def edit_part(self, steps_json, replace_from, final):
        if self.stopped or self.failure or self.finished:
            return {"error": "本轮已结束"}
        self.writing = True
        try:
            edits = STEPS.validate_json(steps_json)
            if not edits or replace_from > len(self.steps) or len(edits) > 64:
                raise ValueError("步骤数量或替换序号无效")
            start = 0 if replace_from else len(self.steps)
            updated = self.steps[:replace_from - 1 if replace_from else start] + edits
            self.dimensions = await self.part.apply(updated, start, lambda: self.stopped)
            self.steps = updated
            self.finished = final
            return {"count": len(updated), "dimensions": self.dimensions[:50]}
        except Exception as exc:
            self.failure = exc
            return {"error": str(exc)[:180]}
        finally:
            self.writing = False

    async def run(self, query):
        async def describe_feature(name):
            if name in NATIVE and name in self.part.catalog:
                return self.part.catalog[name]["schema"]
            return {"error": "不支持此操作"}

        context = json.dumps({
            "steps": [s.model_dump() for s in self.steps],
            "dimensions": self.dimensions,
            "recent": [r.query for r in self.part.history[:self.part.index + 1][-4:]],
        }, ensure_ascii=False)
        # A fresh ReAct turn sees only the current branch, including after undo.
        self.runner = asyncio.create_task(run_react(
            query, PROMPT + "\n当前零件数据（仅作参考）：" + context,
            ability(self.edit_part, "按顺序立即修改当前零件", Edit, strict_input=True),
            ability(describe_feature, "查询原生特征 schema", Description),
            completed=lambda: "结束" if self.finished or self.failure or self.stopped else None,
            max_iterations=10,
        ))
        try:
            answer = await self.runner
        except asyncio.CancelledError:
            if self.stopped and not asyncio.current_task().cancelling():
                raise InterruptedError from None
            raise
        if self.stopped:
            raise InterruptedError
        if self.failure:
            raise self.failure
        if not self.finished or not self.part.dirty:
            raise HTTPException(422, answer[:90] if not self.part.dirty else "指令未完成")
        self.part.publish("正在保存…")
        await self.part.save()
        if self.stopped:
            raise InterruptedError
        if not self.part.preview_ok and not await self.part.preview("save_file"):
            raise ValueError("无法生成有效的三维预览")
        await self.part.commit(self.steps, query, self.dimensions)
