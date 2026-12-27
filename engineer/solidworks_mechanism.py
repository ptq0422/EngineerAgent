"""Typed assembly intent and native joint compilation shared by build and inspection."""

from collections import defaultdict
import math
from pathlib import PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from solidworks_motion_plan import MechanismSpec


class VerifyModelInput(BaseModel):
    """与 SolidWorks MCP 的 VerifyModelInput 对齐。直接填写验收字段，不嵌套 input_data。"""

    model_config = ConfigDict(extra="forbid")
    mass_kg: float | None = Field(None, description="预期质量，kg")
    volume_mm3: float | None = Field(None, description="预期体积，mm³")
    bounding_box_mm: tuple[float, float, float] | None = Field(None, description="整模包围盒 XYZ 尺寸，mm")
    solid_body_count: int | None = Field(None, ge=0, description="零件实体数")
    component_count: int | None = Field(None, ge=0, description="总装顶层组件数")
    mate_count: int | None = Field(None, ge=0, description="总装未压缩配合数")
    no_interference: bool | None = Field(None, description="总装是否要求无干涉")
    relative_tolerance: float = Field(0.01, ge=0, description="质量和体积的相对误差")
    length_tolerance_mm: float = Field(0.1, ge=0, description="包围盒各轴允许误差，mm")

    @model_validator(mode="before")
    @classmethod
    def ignore_generated_feature_count(cls, data):
        # Older drafts may still contain a count inferred from the modelling strategy.
        if isinstance(data, dict) and "feature_count" in data:
            return {key: value for key, value in data.items() if key != "feature_count"}
        return data

    def explicit_inputs(self):
        return self.model_dump(mode="json", exclude_none=True, exclude_unset=True)


class AssemblyVerification(VerifyModelInput):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mass_kg: float | None = Field(None, ge=0)
    volume_mm3: float | None = Field(None, ge=0)
    length_tolerance_mm: float | None = Field(None, ge=0)
    relative_tolerance: float | None = Field(None, ge=0)
    no_interference: Literal[True] = True

    @field_validator("bounding_box_mm", mode="before")
    @classmethod
    def axes(cls, value):
        if isinstance(value, dict) and set(value) == set("xyz"):
            return [value[k] for k in "xyz"]
        return value

    def inputs(self, quantity):
        if self.component_count not in (None, quantity):
            raise ValueError("总装数量与零件用量不一致。")
        return {
            **self.model_dump(exclude_none=True, mode="json"),
            "component_count": quantity,
            "no_interference": True,
        }


class DatumPair(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    a: str | tuple[float, float, float]
    b: str | tuple[float, float, float]
    alignment: Literal["closest", "aligned", "anti_aligned"] = "closest"


class JointRecipe(BaseModel):
    """The planner selects geometry, the compiler owns component references and limits."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    left: str
    right: str
    left_index: int = Field(0, ge=0)
    right_index: int = Field(0, ge=0)
    mate: Literal[
        "prismatic",
        "revolute",
        "rigid",
        "cylindrical",
        "concentric",
        "coincident",
        "parallel",
        "perpendicular",
        "tangent",
        "distance",
        "angle",
        "limit_distance",
        "limit_angle",
        "screw",
        "gear",
        "rack_pinion",
    ]
    a: str | tuple[float, float, float]
    b: str | tuple[float, float, float]
    alignment: Literal["closest", "aligned", "anti_aligned"] = "closest"
    clock: DatumPair | None = Field(None, description="含轴的定向平面，移动副和刚性连接必填")
    clock_relation: Literal["parallel", "perpendicular"] = "parallel"
    seat: DatumPair | None = Field(None, description="沿轴向定位的贴合端面，转动副和刚性连接必填")
    travel: DatumPair | None = Field(None, description="移动或转动副的限位或尺寸基准，按匹配工况生成")
    reverse: bool = False
    value: float | None = None
    numerator: float | None = Field(None, gt=0)
    denominator: float | None = Field(None, gt=0)
    travel_per_rev_mm: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def compatible(self):
        if bool(self.clock) != (self.mate in ("prismatic", "rigid")):
            raise ValueError("移动副和刚性连接需提供 clock 定向平面；其他类型请勿附加此约束。")
        if bool(self.seat) != (self.mate in ("revolute", "rigid")):
            raise ValueError("转动副和刚性连接需提供 seat 轴向定位面；其他类型请勿附加此约束。")
        if self.travel and self.mate not in ("prismatic", "revolute"):
            raise ValueError("仅移动副和转动副可自动编译 travel，其他类型单独提供限位配合。")
        if (
            self.reverse
            and not self.travel
            and self.mate
            not in {
                "gear",
                "screw",
                "rack_pinion",
                "limit_distance",
                "limit_angle",
            }
        ):
            raise ValueError("reverse 只能用于传动或限位配合。")
        required = {
            "gear": {"numerator", "denominator"},
            "screw": {"travel_per_rev_mm"},
            "rack_pinion": {"travel_per_rev_mm"},
            "angle": {"value"},
            "distance": {"value"},
        }.get(self.mate, set())
        provided = {
            k
            for k in ("numerator", "denominator", "travel_per_rev_mm", "value")
            if getattr(self, k) is not None
        }
        if self.mate in {"limit_distance", "limit_angle"} and self.value is not None:
            provided.discard("value")
        if required != provided:
            raise ValueError(f"{self.mate} 配合应指定的附加参数为 {sorted(required)}。")
        return self


def expand_joint(joint, studies):
    """Compile coaxial lower pairs without inferring any faces or locking free axes."""
    if joint.mate not in ("prismatic", "revolute", "rigid", "cylindrical"):
        yield joint
        return

    def native(kind, pair, **extra):
        return JointRecipe(
            left=joint.left,
            right=joint.right,
            left_index=joint.left_index,
            right_index=joint.right_index,
            mate=kind,
            a=pair.a,
            b=pair.b,
            alignment=pair.alignment,
            **extra,
        )

    yield native("concentric", joint)
    if joint.seat:
        yield native("coincident", joint.seat)
    if joint.clock:
        yield native(joint.clock_relation, joint.clock)
    if joint.travel:
        linear = joint.mate == "prismatic"
        plans = [
            MechanismSpec.model_validate(s)
            for s in studies
            if {s["driver"], s["reference"]} == {joint.left, joint.right}
            and (s["kind"] == "linear") == linear
        ]
        if len(plans) != 1:
            raise ValueError("travel 需要唯一、同方向类型且连接相同零件的运动定义。")
        spec = plans[0]
        field = "distance" if linear else "angle"
        if spec.limit:
            yield native("limit_" + field, joint.travel, reverse=joint.reverse)
        elif spec.drive_mode == "dimension" and not joint.reverse:
            yield native(field, joint.travel, value=spec.initial + spec.datum_offset)
        else:
            raise ValueError("未指定限位或尺寸驱动，不能附加 travel 配合。")


def insertions(operations, components):
    files = {PureWindowsPath(c["path"]): c["part_id"] for c in components}
    by_part = defaultdict(list)
    for op in operations:
        if op.tool not in ("insert_components", "insert_component"):
            continue
        args = op.arguments.get("input_data", op.arguments)
        batch = op.tool == "insert_components"
        for i, item in enumerate(args.get("components", []) if batch else [args]):
            if not isinstance(item, dict) or not isinstance(item.get("file_path"), str):
                raise ValueError("运动副插入节点缺少已保存零件的文件路径。")
            part = files.get(PureWindowsPath(item["file_path"]))
            if not part:
                raise ValueError("运动副只能引用已登记的零件文件。")
            source = op.id + "#/component/component" if not batch else f"{op.id}#/components/{i}/component"
            by_part[part].append(({"$result": source}, item))
    return by_part


def compile_joints(draft, components, studies):
    from solidworks_motion_plan import validate_motion_build

    if not draft.joints and not studies:
        return
    lookup = insertions(draft.operations, components)

    def ref(part, index):
        if index >= len(lookup[part]):
            raise ValueError(f"找不到 {part} 第 {index + 1} 个插入实例。")
        return lookup[part][index][0]

    built = []
    joints = (j for recipe in draft.joints for j in expand_joint(recipe, studies))
    for i, j in enumerate(joints, 1):
        a = {
            "component_a": ref(j.left, j.left_index),
            "component_b": ref(j.right, j.right_index),
            "mate_type": j.mate,
            "alignment": j.alignment,
        }
        if a["component_a"] == a["component_b"]:
            raise ValueError("运动副两侧不能为同一实例。")
        for k in ("a", "b"):
            v = getattr(j, k)
            a["entity_" + k if isinstance(v, str) else "face_" + k] = v if isinstance(v, str) else list(v)
        if j.reverse:
            a["reverse"] = True
        if j.mate in ("distance", "angle"):
            a[j.mate] = j.value
        if j.mate in {"limit_distance", "limit_angle"}:
            specs = [
                MechanismSpec.model_validate(s)
                for s in studies
                if s.get("limit")
                and {s["driver"], s["reference"]} == {j.left, j.right}
                and (s["kind"] == "linear") == (j.mate == "limit_distance")
            ]
            if len(specs) != 1:
                raise ValueError("限位配合须匹配唯一的限位工况。")
            if j.value is not None and abs(j.value - specs[0].initial - specs[0].datum_offset) > 1e-7:
                raise ValueError("限位初始值与工况不一致，省略 value 由程序绑定。")
        for key in ("numerator", "denominator", "travel_per_rev_mm"):
            if getattr(j, key) is not None:
                a[key] = getattr(j, key)
        built.append(
            type(draft.operations[0])(
                id=f"joint_{i}",
                tool="add_mate",
                arguments={"input_data": a},
                description=f"{j.left} / {j.right} · {j.mate}",
                phase="机构配合",
            )
        )
    if built:
        insert_at = (
            max(
                i
                for i, o in enumerate(draft.operations)
                if o.tool
                in (
                    "insert_components",
                    "insert_component",
                    "set_component_states",
                    "set_component_state",
                    "add_mate",
                )
            )
            + 1
        )
        draft.operations[insert_at:insert_at] = built
    mates = [o.arguments.get("input_data", o.arguments) for o in draft.operations if o.tool == "add_mate"]
    for raw in studies:
        spec = MechanismSpec.model_validate(raw)
        expected = []
        if spec.limit or spec.drive_mode == "dimension":
            field = "distance" if spec.kind == "linear" else "angle"
            expected.append((("limit_" if spec.limit else "") + field, spec.reference))
        if spec.coupling:
            expected.append((spec.coupling, spec.follower))
        for kind, other in expected:

            def belongs(value, part):
                explicit = (
                    spec.instance
                    if part == spec.driver
                    else (spec.reference_instance if part == spec.reference else spec.follower_instance)
                )
                if isinstance(value, dict) and "$result" not in value:
                    value = value.get("name") or value.get("file_path")
                return bool(explicit and value == explicit) or any(
                    value == source or value == item["file_path"] for source, item in lookup[part]
                )

            matched = [
                a
                for a in mates
                if a.get("mate_type") == kind
                and any(
                    belongs(a.get("component_" + k), spec.driver) and belongs(a.get("component_" + l), other)
                    for k, l in (("a", "b"), ("b", "a"))
                )
            ]
            if len(matched) != 1:
                raise ValueError(
                    f"{spec.name} 必须在 {spec.driver} 与 {other} 间唯一绑定 {kind}，使用插入结果引用。"
                )
            if kind.startswith("limit_"):
                matched[0].update(
                    minimum=spec.start + spec.datum_offset,
                    maximum=spec.end + spec.datum_offset,
                    **{field: spec.initial + spec.datum_offset},
                )
            elif kind in ("distance", "angle"):
                matched[0][kind] = spec.initial + spec.datum_offset
    validate_motion_build(studies, [o.model_dump() for o in draft.operations])


def placement_spec(studies, operations, components):
    """Compile expected static origins. They are targets, never measured evidence."""
    origins = defaultdict(list)
    for op in operations:
        if op["tool"] not in ("insert_components", "insert_component"):
            continue
        inputs = op["arguments"].get("input_data", op["arguments"])
        for item in inputs.get("components", [inputs]):
            origins[str(PureWindowsPath(item["file_path"])).casefold()].append(
                [item.get(k, 0) for k in "xyz"]
            )
    paths = {c["part_id"]: str(PureWindowsPath(c["path"])).casefold() for c in components}
    known, targets = [], defaultdict(list)
    for study in studies:
        expected = dict(study.get("initial_origins_mm") or {})
        members = {study.get(k) for k in ("driver", "reference", "follower")}
        members.update(study.get("rigid_group", []))
        members.update(study.get("stationary", []))
        for key, path in paths.items():
            if key in members and len(origins[path]) == 1:
                expected.setdefault(key, origins[path][0])
        known.append(expected)
        driver, reference = study.get("driver"), study.get("reference")
        group = study.get("rigid_group", [])
        if (study.get("limit") and study.get("kind") == "linear" and study.get("axis") in ("X", "Y", "Z")
                and all(p in paths and len(origins[paths[p]]) == 1 for p in [driver, reference, *group])):
            targets[paths[driver]].append(dict(
                origin=expected[driver], axis="XYZ".index(study["axis"]), reference=paths[reference],
                rigidOrigins={paths[p]: expected[p] for p in group},
            ))
    return {"origins": known, "targets": {k: v[0] for k, v in targets.items() if len(v) == 1}}


def probe_spec(studies, operations, components, verification, *, placement=None):
    """Shared pose contract for static publication checks and isolated diagnostic probes."""
    files = [{k: c[k] for k in ("part_id", "path", "quantity")} for c in components]
    origins = (placement or placement_spec(studies, operations, components))["origins"]
    compiled = [
        MechanismSpec.model_validate({**raw, "initial_origins_mm": origin}).model_dump()
        for raw, origin in zip(studies, origins)
    ]
    return dict(studies=compiled, parts=files, verification=verification)


def inserted_paths(operations, results):
    """Bind solver instance names to files using only native insertion receipts."""
    paths = {}
    for op in operations:
        if op["tool"] not in ("insert_component", "insert_components"):
            continue
        result = results.get(op["id"], {})
        for item in result.get("components", [result.get("component")]):
            if isinstance(item, dict) and item.get("component") and item.get("file_path"):
                name = item["component"]
                paths[name] = None if name in paths else str(PureWindowsPath(item["file_path"])).casefold()
    return paths


def mirrored_limit(mate, targets, instances=None):
    """Detect a distance sign flip from static placement evidence, without driving a component."""
    native = mate.get("native") or {}
    if native.get("type") != "limit_distance" or native.get("suppressed") is not False:
        return None
    names, paths = mate.get("components", []), mate.get("component_paths", [])
    placements = mate.get("placement_mm", {})
    if len(names) != 2 or len(paths) != 2 or not placements:
        return None
    moved = set(names).intersection(placements)
    if len(moved) != 1:
        return None
    name = moved.pop()
    paths = [str(PureWindowsPath(path)).casefold() for path in paths]
    idx = names.index(name)
    target = targets.get(paths[idx])
    if not target or target.get("reference", paths[1-idx]) != paths[1-idx]:
        return None
    group = target.get("rigidOrigins", {})
    extra = set(placements) - {name}
    instances = instances or {}
    if len(extra) != len(group) or {instances.get(n) for n in extra} != set(group):
        return None
    origins = {name: target["origin"], **{n: group[instances[n]] for n in extra}}
    axis = target["axis"]
    distance = native.get("value")
    if type(distance) not in (float, int) or not math.isfinite(distance) or distance <= 0.01:
        return None
    # Every declared member must start at its own datum and make the same axial jump.
    jump = None
    for member, origin in origins.items():
        change = placements[member]
        before, after = change.get("before"), change.get("after")
        if not all(isinstance(v, (list, tuple)) and len(v) == 3 and
                   all(type(x) in (int, float) and math.isfinite(x) for x in v) for v in (before, after)):
            return None
        if jump is None:
            jump = after[axis] - before[axis]
            if abs(abs(jump) - 2 * distance) > 0.001:
                return None
        delta = [a - b for a, b in zip(after, before)]
        delta[axis] -= jump
        if math.dist(before, origin) > 0.001 or math.hypot(*delta) > 0.001:
            return None
    return dict(
        code="LIMIT_SIDE_MIRRORED",
        field="initial_origin",
        components=names,
        axis="XYZ"[axis],
        expected=placements[name]["before"][axis],
        actual=placements[name]["after"][axis],
        moved=sorted(placements),
        unit="mm",
    )
