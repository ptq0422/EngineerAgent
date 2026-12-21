"""Motion studies are bounded assembly solver requests. No code supplied by the planner is executed."""

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MotionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    requirement: str
    operation: Literal[
        "travel", "limits", "size", "bounds", "interference", "interface", "position", "clearance"
    ]
    at: list[float] = Field(
        default_factory=list,
        max_length=25,
        description="所需姿态的驱动值，空数组表示所有采样姿态。位移行程和限位留空。",
    )


class MotionStudy(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80)
    driver: str = Field(description="浮动驱动件 ID")
    instance: str | None = Field(default=None, description="多实例时指定确切组件名")
    reference: str = Field(description="静止参考零件 ID")
    reference_instance: str | None = None
    kind: Literal["linear", "rotary"]
    axis: Literal["X", "Y", "Z"] = Field(description="总装坐标轴")
    direction: Literal[1, -1] = 1
    pivot_mm: tuple[float, float, float] | None = Field(default=None, description="旋转轴经过的总装坐标，mm")
    start: float
    end: float
    initial: float = Field(description="保存初态对应的驱动值，平移 mm，旋转 deg")
    samples: int = Field(default=9, ge=3, le=49)
    clearance_part: str | None = Field(
        default=None, description="测量驱动件与此零件的最近表面距离，默认静止参考件"
    )
    clearance_instance: str | None = None
    limit: bool = Field(default=False, description="要求原生限位配合，须直接连接 driver 和 reference")
    datum_offset: float = Field(
        default=0, description="配合读数减运动坐标的固定基准偏移，mm 或 deg，须有装配基准依据"
    )
    coupling: Literal["gear", "screw", "rack_pinion"] | None = None
    follower_axis: Literal["X", "Y", "Z"] | None = Field(
        default=None, description="从动件旋转轴或齿条/螺母移动轴"
    )
    follower_instance: str | None = None
    follower: str | None = Field(default=None, description="传动副另一零件 ID，螺旋副可为固定螺母")
    checks: list[MotionCheck] = Field(default_factory=list, max_length=160)

    @model_validator(mode="after")
    def valid(self):
        if (
            self.start >= self.end
            or not self.start <= self.initial <= self.end
            or self.driver == self.reference
        ):
            raise ValueError("运动区间须递增且包含保存初态，驱动件不得是固定参考件。")
        if self.kind == "rotary" and self.pivot_mm is None:
            raise ValueError("旋转运动需要 pivot_mm。")
        if self.coupling and (not self.follower or self.follower == self.driver):
            raise ValueError("传动副需要不同的 follower。")
        if self.coupling == "rack_pinion" and self.follower_axis is None:
            raise ValueError("齿条需指定 follower_axis。")
        if self.coupling in ("gear", "rack_pinion") and self.follower == self.reference:
            raise ValueError("齿轮或齿条从动件不能是静止基准。")
        if self.clearance_part == self.driver and self.clearance_instance == self.instance:
            raise ValueError("最近距离需要两个不同组件。")
        if self.coupling and self.kind != "rotary":
            raise ValueError("传动副请从旋转轴驱动。")
        if self.datum_offset and not self.limit:
            raise ValueError("基准偏移只适用于原生限位。")
        if self.limit and self.start + self.datum_offset < 0:
            raise ValueError("原生限位须使用非负的配合读数，以 direction 表示反向。")
        for check in self.checks:
            if any(not self.start <= pos <= self.end for pos in check.at):
                raise ValueError("测量姿态超出运动范围。")
            if check.operation in {"limits", "travel"} and check.at:
                raise ValueError("限位与行程应核对完整区间。")
            if check.operation == "limits" and not self.limit:
                raise ValueError("验收限位必须建立原生限位。")
        if len(self.positions()) < 3:
            raise ValueError("运动区间小于有效采样分辨率。")
        if len(self.positions()) > 64:
            raise ValueError("单次运动最多 64 个采样点，请缩小区间。")
        return self

    def positions(self):
        n = self.samples - 1
        if self.kind == "rotary":
            n = max(n, math.ceil((self.end - self.start) / 60))
        if n > 63:
            raise ValueError("单次旋转采样过多。")
        values = {self.start, self.initial, self.end, *(v for check in self.checks for v in check.at)}
        values.update(self.start + i * (self.end - self.start) / n for i in range(1, n))
        return sorted(set(round(v, 9) for v in values))


def validate_motion_plan(studies, parts, interfaces):
    seen = set()
    if sum(len(s.positions()) for s in studies) > 128:
        raise ValueError("每个总装最多 128 个运动采样点。")
    for study in studies:
        if any(
            k not in parts for k in (study.driver, study.reference, study.follower, study.clearance_part) if k
        ):
            raise ValueError("运动计划须引用已登记的零件 ID。")
        for check in study.checks:
            if check.requirement in seen:
                raise ValueError("一个运动测项只允许绑定一次，多个位置写入同一 at 数组。")
            if check.operation == "interface" and check.requirement not in interfaces:
                raise ValueError("逐姿态接口测量还需填写相同 ID 的 assembly.interfaces 绑定。")
            seen.add(check.requirement)


def validate_motion_build(studies, operations):
    mates = [
        op["arguments"].get("input_data", op["arguments"]) for op in operations if op["tool"] == "add_mate"
    ]
    for study in studies:
        if study.get("limit"):
            offset = study.get("datum_offset", 0)

            def matches(value, target):
                return isinstance(value, (int, float)) and math.isclose(value, target + offset, abs_tol=1e-8)

            kind = "limit_angle" if study["kind"] == "rotary" else "limit_distance"
            if not any(
                m.get("mate_type") == kind
                and matches(m.get("minimum"), study["start"])
                and matches(m.get("maximum"), study["end"])
                and matches(m.get("angle" if kind == "limit_angle" else "distance", 0), study["initial"])
                for m in mates
            ):
                raise ValueError(f"必须按运动计划建立 {kind}，minimum、maximum 及初态须匹配。")
        if study.get("coupling") and not any(m.get("mate_type") == study["coupling"] for m in mates):
            raise ValueError("总装缺少运动计划指定的传动副。")
