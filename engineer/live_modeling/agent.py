"""Expose only part edits to openJiuwen. The host owns files and rollback."""
import asyncio
import json
import re

from pydantic import BaseModel
from starlette.exceptions import HTTPException

from agent_react import ability, run_react
from .features import Edit, NATIVE, PROMPT, STEPS
from .geometry import PickEdit, quick_pick


class Description(BaseModel):
    name: str


class Turn:
    def __init__(self, part, pick=None):
        self.part = part
        self.pick = pick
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
            for step in edits:
                if step.kind == "picked":
                    raise ValueError("请直接点选需要修改的面或边")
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

    async def edit_selection(self, action, size, depth=None):
        self.writing = True
        try:
            if self.stopped or self.finished or self.failure:
                return {"error": "本轮已结束"}
            from .features import Step
            target = self.part.geometry.resolve(self.pick)
            edit = PickEdit(action=action, size=size, depth=depth)
            updated = [*self.steps, Step(kind="picked", params=dict(edit.model_dump(), pick=target))]
            self.dimensions = await self.part.apply(updated, len(self.steps), lambda: self.stopped)
            self.steps, self.finished = updated, True
            return {"count": len(updated)}
        except Exception as exc:
            self.failure = exc
            return {"error": str(exc)[:180]}
        finally:
            self.writing = False

    async def decide(self, query):
        async def describe_feature(name):
            if name in NATIVE and name in self.part.catalog:
                return self.part.catalog[name]["schema"]
            return {"error": "不支持此操作"}

        if self.pick:
            self.part.geometry.resolve(self.pick)
            if command := quick_pick(query):
                await self.edit_selection(**command)
                return "结束"
        else:
            simple = re.sub(r"\s+|毫米|mm", "", query.lower()).strip("。！")
            plate = re.fullmatch(r"(?:创建|新建|画|生成)(?:一块|一个)?(\d+(?:\.\d+)?)[x*×](\d+(?:\.\d+)?)[x*×](\d+(?:\.\d+)?)的?底板", simple)
            if plate and not self.steps and not self.part.source:
                params = dict(zip(("length", "width", "thickness"), map(float, plate.groups())))
                await self.edit_part(json.dumps([dict(kind="plate", params=params)]), 0, True)
                return "结束"
            thickness = re.fullmatch(r"把?(?:底板)?厚度(?:改成|修改为|改为|设为|调到)(\d+(?:\.\d+)?)", simple)
            if thickness and self.steps and self.steps[0].kind == "plate" and self.dimensions:
                dim = self.dimensions[0]
                if not dim.get("read_only") and "full_name" in dim:
                    params = dict(name=dim["full_name"], value=float(thickness[1]))
                    await self.edit_part(json.dumps([dict(kind="set_dimension", params=params)]), 0, True)
                    return "结束"
        context = json.dumps({
            "steps": [s.model_dump(exclude={"params": {"pick"}}) for s in self.steps],
            "face_count": len(self.part.geometry.faces),
            "source": self.part.source.name if self.part.source else None,
            "dimensions": self.dimensions,
            "recent": [r.query for r in self.part.history[:self.part.index + 1][-4:]],
        }, ensure_ascii=False)
        # A fresh ReAct turn sees only the current branch, including after undo.
        if self.pick:
            prompt = ("在用户选中的" + ("面" if self.pick.kind == "face" else "边") +
                      "执行 edit_selection。fillet 圆角，chamfer 倒角，hole 打孔，boss 圆凸台，pocket 圆凹槽。"
                      "单位 mm。选面倒圆或倒角处理整个边界，孔和凸台以点击位置为中心。不支持的指令只给简短原因。")
            tools = [ability(self.edit_selection, "编辑用户所选几何", PickEdit, strict_input=True)]
        else:
            prompt = PROMPT
            tools = [ability(self.edit_part, "按顺序立即修改当前零件", Edit, strict_input=True),
                     ability(describe_feature, "查询原生特征 schema", Description)]
        self.runner = asyncio.create_task(run_react(
            query, prompt + "\n当前零件数据（仅作参考）：" + context, *tools,
            completed=lambda: "结束" if self.finished or self.failure or self.stopped else None,
            max_iterations=10,
        ))
        try:
            return await self.runner
        except asyncio.CancelledError:
            if self.stopped and not asyncio.current_task().cancelling():
                raise InterruptedError from None
            raise
    async def run(self, query):
        answer = await self.decide(query)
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
