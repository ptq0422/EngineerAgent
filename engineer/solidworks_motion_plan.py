"""Motion studies are bounded assembly solver requests. No code supplied by the planner is executed."""

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MotionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    requirement: str
    operation: Literal[
        "travel",
        "driver_angle",
        "follower_travel",
        "lead",
        "ratio",
        "limits",
        "size",
        "bounds",
        "interference",
        "interface",
        "position",
        "clearance",
    ]
    at: list[float] = Field(
        default_factory=list,
        max_length=25,
        description="所需姿态的驱动值，空数组表示所有采样姿态。位移行程和限位留空。",
    )


class MechanismSpec(BaseModel):
    """Shared joint definition for assembly compilation, probes and acceptance."""

    rigid_group: list[str] = Field(default_factory=list, description="与驱动件保持相对位姿的其他零件 ID")
    stationary: list[str] = Field(default_factory=list, description="除参考件外必须静止的零件 ID")
    initial_origins_mm: dict[str, tuple[float, float, float]] = Field(
        default_factory=dict, description="零件 ID 对应保存初态的零件原点总装坐标，勿填面坐标"
    )
    initial_bases: dict[str, tuple[float, ...]] = Field(
        default_factory=dict, description="有方向依据时给出各零件初态局部 XYZ 单位轴在总装中的九个分量"
    )
    drive_mode: Literal["auto", "free", "limit", "dimension"] = Field(
        default="auto", description="明确要求自由滑动或自由转动用 free。普通距离或角度尺寸驱动用 dimension"
    )
    follower_direction: Literal[1, -1] | None = Field(default=None, description="从动量相对驱动量的符号")
    joint: Literal["prismatic", "revolute", "cylindrical"] | None = Field(
        None, description="相对支承的自由度。移动用 prismatic，转动用 revolute，同轴转动和移动用 cylindrical。传动另填 coupling"
    )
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
    coupling: Literal["gear", "screw", "rack_pinion"] | None = Field(
        None, description="驱动件和从动件之间的传动关系，独立于 joint"
    )
    follower_axis: Literal["X", "Y", "Z"] | None = Field(
        default=None, description="从动件旋转轴或齿条/螺母移动轴"
    )
    follower_instance: str | None = None
    follower: str | None = Field(default=None, description="传动副另一零件 ID，螺旋副可为固定螺母")
    checks: list[MotionCheck] = Field(default_factory=list, max_length=160)

    @model_validator(mode="before")
    @classmethod
    def legacy_transmission(cls, data):
        # Previous saved jobs duplicated the transmission type in joint.
        if isinstance(data, dict) and data.get("joint") in ("gear", "screw", "rack_pinion"):
            if data["joint"] != data.get("coupling"):
                raise ValueError("旧版传动类型与 coupling 不一致。")
            return {**data, "joint": None}
        return data

    @model_validator(mode="after")
    def valid(self):
        if (
            self.start >= self.end
            or not self.start <= self.initial <= self.end
            or self.driver == self.reference
        ):
            raise ValueError("运动区间须递增且包含保存初态，驱动件不得是固定参考件。")
        if self.joint is None:
            self.joint = "prismatic" if self.kind == "linear" else "revolute"
        if (
            (self.joint == "prismatic" and self.kind != "linear")
            or (self.joint == "revolute" and self.kind != "rotary")
        ):
            raise ValueError("运动副与驱动方式不匹配。")
        if self.follower_direction and not self.coupling:
            raise ValueError("仅传动副能指定从动方向。")
        if self.drive_mode == "limit" and not self.limit or self.drive_mode == "dimension" and self.limit:
            raise ValueError("普通尺寸驱动和限位驱动须与配合类型一致。")
        members = [self.driver, self.reference, *self.rigid_group, *self.stationary]
        if len(set(members)) != len(members) or self.follower and self.follower in self.rigid_group:
            raise ValueError("运动组和固定组的成员不得冲突或重复。")
        if self.follower in self.stationary and self.coupling in ("gear", "rack_pinion"):
            raise ValueError("从动件不能同时指定为静止件。")
        for basis in self.initial_bases.values():
            if len(basis) != 9 or any(
                abs(sum(basis[i + k] * basis[j + k] for k in range(3)) - (i == j)) > 1e-6
                for i in (0, 3, 6)
                for j in (0, 3, 6)
            ):
                raise ValueError("初始方向应为九个正交单位轴分量。")
            a, b, c, d, e, f, g, h, i = basis
            if a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g) < 0:
                raise ValueError("初始坐标轴须为右手坐标系。")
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
        if self.datum_offset and not self.limit and self.drive_mode != "dimension":
            raise ValueError("基准偏移只适用于原生限位或尺寸驱动。")
        if self.limit or self.drive_mode == "dimension":
            low, high = self.start + self.datum_offset, self.end + self.datum_offset
            if low < 0 or not math.isfinite(high) or (self.kind == "rotary" and high > 180):
                raise ValueError(f"{self.name} 的原生读数区间 [{low:g}, {high:g}] 不可用。距离须非负，"
                                 "平面角须在 0～180°。请核实真实基准偏移，无尺寸或限位要求时可规划自由导向。")
        for check in self.checks:
            if any(not self.start <= pos <= self.end for pos in check.at):
                raise ValueError("测量姿态超出运动范围。")
            if check.operation == "lead" and self.coupling not in {"screw", "rack_pinion"}:
                raise ValueError("每转位移需绑定螺旋或齿轮齿条副。")
            if check.operation == "ratio" and self.coupling != "gear":
                raise ValueError("转角比需绑定齿轮副。")
            if check.operation == "driver_angle" and self.kind != "rotary":
                raise ValueError("驱动转角需绑定旋转轴。")
            if check.operation == "follower_travel" and not self.coupling:
                raise ValueError("从动行程需绑定传动副。")
            if (
                check.operation in {"limits", "travel", "driver_angle", "lead", "ratio", "follower_travel"}
                and check.at
            ):
                raise ValueError("限位与行程应核对完整区间。")
            if check.operation == "limits" and not self.limit:
                raise ValueError("验收限位必须建立原生限位。")
        if len(self.positions()) < 3:
            raise ValueError("运动区间小于有效采样分辨率。")
        if len(self.positions()) > 64:
            raise ValueError("单次运动最多 64 个采样点，请缩小区间。")
        return self

    @property
    def strategy(self):
        if self.drive_mode == "free":
            return "free"
        if self.limit:
            return "limit"
        if self.drive_mode == "dimension":
            return "dimension"
        return "transmission" if self.coupling else "free"

    def positions(self):
        n = self.samples - 1
        if self.kind == "rotary":
            n = max(n, math.ceil((self.end - self.start) / 60))
        if n > 63:
            raise ValueError("单次旋转采样过多。")
        values = {self.start, self.initial, self.end, *(v for check in self.checks for v in check.at)}
        if self.coupling in {"screw", "rack_pinion"} and self.end - self.start >= 360:
            values.add(self.start + 360)
        values.update(self.start + i * (self.end - self.start) / n for i in range(1, n))
        return sorted(set(round(v, 9) for v in values))


MotionStudy = MechanismSpec  # compatibility with existing stored plans


def validate_motion_plan(studies, parts, interfaces):
    seen = set()
    if sum(len(s.positions()) for s in studies) > 128:
        raise ValueError("每个总装最多 128 个运动采样点。")
    for study in studies:
        if any(
            k not in parts
            for k in (
                study.driver,
                study.reference,
                study.follower,
                study.clearance_part,
                *study.rigid_group,
                *study.stationary,
                *study.initial_origins_mm,
                *study.initial_bases,
            )
            if k
        ):
            raise ValueError("运动计划须引用已登记的零件 ID。")
        if study.coupling and study.follower != study.reference:
            for other in studies:
                if (
                    not other.limit
                    or other.driver != study.follower
                    or other.instance != study.follower_instance
                ):
                    continue
                expected_kind = "rotary" if study.coupling == "gear" else "linear"
                if other.kind != expected_kind:
                    continue
                if other.reference == study.driver or other.axis != (study.follower_axis or study.axis):
                    raise ValueError("传动从动端与其限位工况必须轴向一致，并使用独立的固定基准。")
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
