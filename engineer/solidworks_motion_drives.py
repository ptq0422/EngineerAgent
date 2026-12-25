"""Bind selected-assembly drive steps to native features without guessing by order."""

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from solidworks_motion import _instance, _rigid, _rotate
from solidworks_motion_plan import MotionStudy


class DriveBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    motion: int = Field(ge=1, description="job.motions 中的序号，从 1 开始")
    role: Literal["drive", "coupling"] = "drive"
    operation: str | None = Field(None, min_length=1, description="新增驱动的 add_mate 操作 id")
    existing: str | None = Field(None, min_length=1, description="复用 staticMates 中的原生配合名")

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.operation) == bool(self.existing):
            raise ValueError("驱动配合必须且只能指定 operation 或 existing。")
        return self


_PLANES = {"right plane": 0, "右视基准面": 0, "top plane": 1, "上视基准面": 1,
           "front plane": 2, "前视基准面": 2}


class RigidGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    anchor: str = Field(min_length=1, description="刚性组基件的原生实例名")
    members: list[str] = Field(min_length=1, description="直接刚性随动的实例名，不含子运动副")


class PassiveJoint(BaseModel):
    """A support relative to a carrier. It never adds a driver or a sampling track."""

    model_config = ConfigDict(extra="forbid", strict=True)
    component: str = Field(min_length=1, description="被动件实例名，可为传动从动端或刚性组基件")
    reference: str = Field(min_length=1, description="承载该件的直接支座实例名，允许随上级机构运动")
    joint: Literal["revolute", "prismatic", "cylindrical"] = "revolute"
    axis: Literal["X", "Y", "Z"] = Field(description="保存初态的总装轴向，转动副的轴线经过被动件原点")


def mechanism_plan(studies, rows, definitions):
    """Resolve part-based joint definitions once, preserving repeated occurrences by name."""
    specs = [MotionStudy.model_validate(s) for s in studies]
    known = {r["name"] for r in rows}
    fixed = definitions.get("fixed_group", [])
    if not isinstance(fixed, list) or any(not isinstance(n, str) or n not in known for n in fixed):
        raise ValueError("固定组必须用已保存的实例名。")
    if not isinstance(definitions.get("rigid_groups", []), list):
        raise ValueError("刚性组必须按实例登记。")
    groups = [RigidGroup.model_validate(g) for g in definitions.get("rigid_groups", [])]
    joints, transmissions = [], []
    moving, independent = set(), set()
    for i, spec in enumerate(specs, 1):
        driver = _instance(rows, spec.driver, spec.instance)["name"]
        reference = _instance(rows, spec.reference, spec.reference_instance)["name"]
        moving.add(driver)
        joints.append({"type": f"{spec.joint}_joint",
                       "motion": i, "driver": driver, "reference": reference, "axis": spec.axis})
        if spec.coupling:
            follower = _instance(rows, spec.follower, spec.follower_instance)["name"]
            independent.add(follower)
            if spec.coupling != "screw" or follower != reference:
                moving.add(follower)
            transmissions.append({"motion": i, "type": spec.coupling, "driver": driver, "follower": follower})
        if spec.rigid_group and not any(g.anchor == driver for g in groups):
            groups.append(RigidGroup(anchor=driver, members=[
                _instance(rows, p)["name"] for p in spec.rigid_group]))
    if not isinstance(definitions.get("passive_joints", []), list):
        raise ValueError("被动运动副须按实例登记。")
    passive = [PassiveJoint.model_validate(item) for item in definitions.get("passive_joints", [])]
    active = {j["driver"] for j in joints}
    parents = {n: g.anchor for g in groups for n in g.members}
    for link in passive:
        child, parent = link.component, link.reference
        if child not in known or parent not in known or child == parent:
            raise ValueError(f"被动运动副 {child} / {parent} 须为不同的已保存实例。")
        if child in active or child in parents:
            raise ValueError(f"{child} 的被动运动副与主动驱动、刚性随动或其他支承重复。")
        parents[child] = parent
        moving.add(child)
    for link in passive:
        seen, node = set(), link.component
        while node in parents:
            if node in seen:
                raise ValueError(f"{link.component} 的被动支承关系成环。")
            seen.add(node)
            node = parents[node]
    anchors = {g.anchor for g in groups}
    members = [n for g in groups for n in g.members]
    if (not (anchors | set(members)) <= known or len(members) != len(set(members))
            or len(groups) != len(anchors) or set(members) & (anchors | moving | independent)):
        raise ValueError("刚性组须使用唯一实例，不能锁定子轴、传动从动件或其他组基件。")
    moving.update(members)
    if moving.intersection(fixed):
        raise ValueError("固定组与运动实例冲突。")
    return {"fixed_group": sorted(set(fixed)), "rigid_groups": [g.model_dump() for g in groups],
            "passive_joints": [link.model_dump() for link in passive],
            "joints": joints, "transmissions": transmissions, "floating": sorted(moving)}


def apply_mechanism(draft, source, catalog):
    """Emit only missing state changes and reuse the confirmed direct follower groups."""
    plan = source.get("mechanism")
    if not plan:
        return
    desired = {n: True for n in plan["fixed_group"]}
    desired.update({n: False for n in plan["floating"]})
    declared = {g.anchor: g for g in draft.rigid_groups}
    if len(declared) != len(draft.rigid_groups):
        raise ValueError("同一刚性组基件请合并成员。")
    for group in plan["rigid_groups"]:
        anchor = group["anchor"]
        if anchor in declared and set(declared[anchor].members) != set(group["members"]):
            raise ValueError(f"{anchor} 的刚性组与确认的任务单不一致。")
        declared[anchor] = RigidGroup.model_validate(group)
    draft.rigid_groups = list(declared.values())
    known = {r["name"] for r in source["initialInstances"]}
    for g in draft.rigid_groups:
        for n in g.members:
            if n not in known or desired.get(n) is True:
                raise ValueError(f"{n} 未找到或已属于固定组。")
            desired[n] = False
    fixed = {row["name"]: row.get("fixed") for row in source["initialInstances"]}
    for op in draft.operations:
        if op.tool not in ("set_component_state", "set_component_states"):
            continue
        args = op.arguments.get("input_data", op.arguments)
        if not isinstance(args, dict) or not isinstance(args.get("components", []), list):
            raise ValueError("组件状态参数无效。")
        for change in args.get("components", [args]):
            if not isinstance(change, dict):
                raise ValueError("状态变更须使用组件对象。")
            name = change.get("component")
            if not isinstance(name, str) or name not in known:
                raise ValueError("组件状态须使用保存的实例名称。")
            if change.get("fixed") is not None:
                if name in desired and change["fixed"] != desired[name]:
                    raise ValueError(f"{name} 的固定状态与已确认运动关系冲突。")
                fixed[name] = change["fixed"]
    changes = [{"component": n, "fixed": value} for n, value in desired.items() if fixed[n] is not value]
    if changes:
        if "set_component_states" not in catalog:
            raise ValueError("当前连接缺少 set_component_states，请显式设置运动组的固定状态。")
        wrapped = "input_data" in catalog["set_component_states"]["schema"].get("properties", {})
        data = {"components": changes}
        draft.operations.insert(1, type(draft.operations[0])(
            id="nativeGroupStates", tool="set_component_states", description="设置固定组与运动组",
            arguments={"input_data": data} if wrapped else data))


def _datum(row, axis):
    transform = _rigid(row["transform"])
    for k, plane in enumerate(("Right Plane", "Top Plane", "Front Plane")):
        if abs(abs(transform[3*k + axis]) - 1) < 1e-10:
            return plane
    raise ValueError(f"{row['name']} 的局部基准面与总装轴不平行，请改用明确的实体配合。")


def expand_native_groups(draft, source, studies, catalog):
    """Compile rigid groups, active guides and unpowered supports into native mates."""
    passive = [PassiveJoint.model_validate(item)
               for item in (source.get("mechanism") or {}).get("passive_joints", [])]
    if not draft.rigid_groups and not draft.linear_guides and not passive:
        return
    rows = source["initialInstances"]
    instances = {i["name"]: i for i in rows}
    specs = [MotionStudy.model_validate(s) for s in studies]
    joints = [(_instance(rows, s.driver, s.instance)["name"],
               _instance(rows, s.reference, s.reference_instance)["name"]) for s in specs]
    drivers = {a for a, _ in joints}
    drivers.update(_instance(rows, s.follower, s.follower_instance)["name"] for s in specs if s.follower)
    drivers.update(link.component for link in passive)
    occupied = set()
    suppressed = set()
    fixed = {name: row.get("fixed") for name, row in instances.items()}
    for op in draft.operations:
        args = op.arguments.get("input_data", op.arguments)
        if not isinstance(args, dict):
            raise ValueError("操作参数必须为对象。")
        if op.tool == "suppress_feature":
            suppressed.add(args.get("name"))
        elif op.tool in ("set_component_states", "set_component_state"):
            for item in args.get("components", [args]):
                if isinstance(item, dict) and isinstance(item.get("component"), str) and "fixed" in item:
                    fixed[item["component"]] = item["fixed"]
        elif op.tool == "add_mate" and not any(link.operation == op.id for link in draft.drives):
            occupied.add(frozenset(str(args.get("component_" + k)) for k in "ab"))
    for mate in source["staticMates"]:
        if not mate.get("suppressed") and mate.get("name") not in suppressed:
            occupied.add(frozenset(mate.get("components") or []))

    generated = []

    def constrain(a, b, axes, label, *, rotary_axis=None, slide=False):
        pair = frozenset((a, b))
        if label == "刚性组" and any(
                m.get("type") == "lock" and m.get("suppressed") is False and m.get("name") not in suppressed
                and frozenset(m.get("components") or []) == pair for m in source["staticMates"]):
            return
        if a == b or a not in instances or b not in instances or pair in occupied:
            raise ValueError(f"{a} / {b} 实例无效或已有约束，请复用原配合或仅补缺少的配合。")
        occupied.add(pair)
        wrapped = "input_data" in catalog.get("add_mate", {}).get("schema", {}).get("properties", {})
        if label == "刚性组" and "add_mates" in catalog and not catalog["add_mates"].get("blocked"):
            data = {"component_a": a, "component_b": b, "mate_type": "lock"}
            generated.append(type(draft.operations[0])(
                id=f"nativeMate{len(generated)+1}", tool="add_mate", description=f"{label} · {a} / {b}"[:100],
                arguments={"input_data": data} if wrapped else data))
            return
        for axis in axes:
            # Two transverse plane pairs would lock shaft rotation. Locate its origin
            # relative to the carrier instead. Only the axial planes constrain orientation.
            point = rotary_axis is not None and axis != rotary_axis
            left, right = instances[a], instances[b]
            if not point and left["transform"][9+axis] > right["transform"][9+axis]:
                left, right = right, left
            gap = round(abs(right["transform"][9+axis] - left["transform"][9+axis]) * 1000, 9)
            data = {"component_a": left["name"], "component_b": right["name"],
                    "entity_a": "Origin" if point else _datum(left, axis), "entity_b": _datum(right, axis),
                    "mate_type": "distance" if gap else "coincident", "alignment": "closest"}
            if slide and axis == rotary_axis:
                data["mate_type"] = "parallel"
            elif gap:
                data["distance"] = gap
            generated.append(type(draft.operations[0])(
                id=f"nativeMate{len(generated)+1}", tool="add_mate",
                description=f"{label} · {a} / {b} · {'XYZ'[axis]}"[:100],
                arguments={"input_data": data} if wrapped else data))

    members = set()
    anchors = {g.anchor for g in draft.rigid_groups}
    for group in draft.rigid_groups:
        for name in group.members:
            if name in members or name in drivers or name in anchors or fixed.get(name) is not False:
                raise ValueError(f"{name} 必须是唯一、浮动且无独立驱动的直接随动件。")
            members.add(name)
            constrain(group.anchor, name, range(3), "刚性组")
    for number in draft.linear_guides:
        if not 1 <= number <= len(specs) or specs[number-1].joint != "prismatic":
            raise ValueError("linear_guides 只能引用从 1 开始的直线移动副序号。")
        spec = specs[number-1]
        constrain(*joints[number-1], [i for i, axis in enumerate("XYZ") if axis != spec.axis], "直线导向")
    for link in passive:
        if fixed.get(link.component) is not False:
            raise ValueError(f"请先释放被动件 {link.component}。")
        axis = "XYZ".index(link.axis)
        across = [i for i in range(3) if i != axis]
        if link.joint == "prismatic":
            constrain(link.component, link.reference, across, "被动移动副")
        else:
            constrain(link.component, link.reference, [axis, *across],
                      "被动圆柱副" if link.joint == "cylindrical" else "被动转动副",
                      rotary_axis=axis, slide=link.joint == "cylindrical")
    first = next((i for i, op in enumerate(draft.operations)
                  if op.tool in ("add_mate", "rebuild_model", "save_as")), len(draft.operations))
    if any(op.tool in ("set_component_state", "set_component_states", "suppress_feature")
           for op in draft.operations[first:]):
        raise ValueError("抑制及固定状态变更应在运动副创建之前完成。")
    draft.operations[first:first] = generated


def _plane(args, side, row):
    pose = _rigid(row["transform"])
    point = args.get("face_" + side)
    if point is not None:
        if not isinstance(point, list) or len(point) != 3 or any(type(v) not in (int, float) for v in point):
            raise ValueError("驱动配合须提供可核对的零件局部面点。")
        return [pose[9+i] * 1000 + sum(point[j] * pose[3*j+i] for j in range(3)) for i in range(3)], None
    axis = _PLANES.get(str(args.get("entity_" + side, "Front Plane")).strip().casefold())
    if axis is None:
        return None, None
    return [v * 1000 for v in pose[9:12]], pose[3*axis:3*axis+3]


def _check_geometry(spec, args, driver, reference):
    side = "a" if args["component_a"] == driver["name"] else "b"
    p, u = _plane(args, side, driver)
    q, v = _plane(args, "b" if side == "a" else "a", reference)
    axis = "XYZ".index(spec.axis)
    # Unknown named planes and face normals need the read-only solver probe.
    if spec.kind == "linear":
        if any(n and abs(n[axis]) < 1 - 1e-7 for n in (u, v)):
            raise ValueError(f"{spec.name} 驱动面法向与 {spec.axis} 轴不一致，不能绑定横向定位配合。")
        if p is None or q is None:
            return
        gap = p[axis] - q[axis]
        if spec.direction * gap < -1e-6:
            raise ValueError(f"{spec.name} 沿指定正向移动时面距减小，请核实配合基准与方向。")
    elif not u or not v:
        return
    for position in (spec.initial, spec.start, spec.end, *spec.positions()):
        delta = (position - spec.initial) * spec.direction
        wanted = position + spec.datum_offset
        if spec.kind == "linear":
            reading = abs(gap + delta)
        else:
            normal = _rotate(u, axis, delta)
            dot = sum(a*b for a, b in zip(normal, v))
            reading = math.degrees(math.acos(min(1, max(-1, dot))))
        if abs(reading - wanted) > 1e-5:
            raise ValueError(f"{spec.name} 在 {position:g} 的几何读数 {reading:g} 与计划 {wanted:g} 不符，"
                             "请核对基准偏移、方向和完整行程。")


def _check_mate(binding, mate):
    if (not mate or mate.get("suppressed") is not False or mate.get("error")
            or mate.get("type") != binding["type"]
            or sorted(mate.get("components") or [], key=str) != sorted(binding["components"])):
        raise ValueError(f"{binding['study']} 必须绑定未抑制的 {binding['type']} 和指定实例对。")
    for key, expected in binding["readings"].items():
        actual = mate.get(key)
        if type(actual) not in (float, int) or not math.isclose(actual, expected, rel_tol=0, abs_tol=1e-6):
            raise ValueError(f"{binding['study']} 驱动配合 {key} 应为 {expected:g}，实际为 {actual}，请核对基准偏移和行程。")


def connected_to_reference(driver, reference, fixed, mates):
    """Do not treat an ungrounded cluster of followers as a native guide."""
    links = {name: set() for name in fixed}
    ground = {name for name, state in fixed.items() if state is True}
    for components in mates:
        names = links.keys() & set(components or ())
        for name in names:
            links[name].update(names)
    seen, pending = set(), {driver}
    while pending:
        name = pending.pop()
        if name == reference:
            return True
        seen.add(name)
        pending.update(links[name] - seen)
        if name in ground:
            pending.update(ground - seen)
    return False


def compile_drives(studies, source, operations, drives):
    instances = source["initialInstances"]
    by_name = {i["name"]: i for i in instances}
    fixed = {name: i.get("fixed") for name, i in by_name.items()}
    suppressed, added = set(), {}
    for op in operations:
        args = op["arguments"].get("input_data", op["arguments"])
        if op["tool"] == "suppress_feature":
            suppressed.add(args["name"])
        elif op["tool"] in ("set_component_state", "set_component_states"):
            for change in args.get("components", [args]):
                if not isinstance(change, dict) or not isinstance(change.get("component"), str) or change["component"] not in fixed:
                    raise ValueError("状态变更须使用保存的确切实例名。")
                if change.get("fixed") is not None:
                    fixed[change["component"]] = change["fixed"]
        elif op["tool"] == "add_mate":
            if any(not isinstance(args.get(k), str) or args[k] not in by_name for k in ("component_a", "component_b")):
                raise ValueError(f"{op['id']} 须使用保存的确切实例名。")
            added[op["id"]] = args

    relations = [m.get("components") for m in source["staticMates"]
                 if m.get("suppressed") is False and not m.get("error") and m.get("name") not in suppressed]
    relations.extend((a["component_a"], a["component_b"]) for a in added.values())
    pending = {(d.motion, d.role): d for d in drives}
    if len(pending) != len(drives):
        raise ValueError("同一工况同一角色不能重复绑定。")
    compiled = []
    for number, raw in enumerate(studies, 1):
        spec = MotionStudy.model_validate(raw)
        driver = _instance(instances, spec.driver, spec.instance)
        reference = _instance(instances, spec.reference, spec.reference_instance)
        moving = [driver, *(i for i in instances if i["part"] in spec.rigid_group)]
        for row in moving:
            if fixed[row["name"]] is not False:
                raise ValueError(f"{spec.name} 请先释放运动实例 {row['name']}。")

        pair = {driver["name"], reference["name"]}
        if any(a.get("mate_type") == "lock" and {a["component_a"], a["component_b"]} == pair
               for a in added.values()) or any(
                m.get("type") == "lock" and not m.get("suppressed") and m.get("name") not in suppressed
                and set(m.get("components") or []) == pair for m in source["staticMates"]):
            raise ValueError(f"{spec.name} 的驱动件与参考件不能锁定在一起。")
        if not connected_to_reference(driver["name"], reference["name"], fixed, relations):
            raise ValueError(f"{spec.name} 缺少原生运动配合，请为驱动件建立导向或转轴。")

        expected = []
        if spec.limit or spec.drive_mode == "dimension":
            field = "distance" if spec.kind == "linear" else "angle"
            values = {"value": spec.initial + spec.datum_offset}
            if spec.limit:
                values.update(minimum=spec.start + spec.datum_offset, maximum=spec.end + spec.datum_offset)
            expected.append(("drive", ("limit_" if spec.limit else "") + field, reference, values))
        if spec.coupling:
            follower = _instance(instances, spec.follower, spec.follower_instance)
            expected.append(("coupling", spec.coupling, follower, {}))
        for role, kind, other, values in expected:
            link = pending.pop((number, role), None)
            if not link:
                raise ValueError(f"工况 {number} {spec.name} 缺少 {role} 标识，请在 drives 绑定 {kind}。")
            binding = {"study": f"motion-{number}", "role": role, "type": kind,
                       "components": [driver["name"], other["name"]], "readings": values}
            if link.operation:
                args = added.get(link.operation)
                if not args:
                    raise ValueError(f"{spec.name} 的 operation 必须引用本工作单的 add_mate。")
                mate = {**args, "type": args.get("mate_type"), "suppressed": False,
                        "components": [args["component_a"], args["component_b"]],
                        "value": args.get("distance" if spec.kind == "linear" else "angle", 0)}
                _check_mate(binding, mate)
                if role == "drive":
                    _check_geometry(spec, args, driver, reference)
                binding["operation"] = link.operation
            else:
                matches = [m for m in source["staticMates"] if m.get("name") == link.existing]
                if len(matches) != 1 or link.existing in suppressed:
                    raise ValueError(f"{spec.name} 的 existing 须是副本中唯一保留的原生配合名。")
                _check_mate(binding, matches[0])
                binding["existing"] = link.existing
            compiled.append(binding)

        if spec.kind == "linear":
            axis = "XYZ".index(spec.axis)
            for node, args in added.items():
                a, b = args["component_a"], args["component_b"]
                if ({a, b} != {driver["name"], reference["name"]}
                        or args.get("mate_type", "coincident") not in ("coincident", "distance")
                        or any(d.motion == number and d.operation == node for d in drives)):
                    continue
                normals = [_plane(args, side, by_name[name])[1] for side, name in (("a", a), ("b", b))]
                if all(n and abs(n[axis]) > 1e-7 for n in normals):
                    raise ValueError(f"{spec.name} 的定位配合 {node} 会锁住 {spec.axis} 轴。")
    if pending:
        raise ValueError("drives 引用了不存在的工况或不适用的驱动角色，纯自由运动无需绑定尺寸。")
    return compiled


def native_inventory(rows):
    indexed = {m["name"]: m for m in rows if m.get("name")}
    if len(indexed) != len(rows):
        raise ValueError("原生配合清单缺少名称或出现重名。")
    return indexed


def resolve_drives(bindings, created, inventory):
    names = {}
    for binding in bindings:
        name = binding.get("existing") or created.get(binding["operation"])
        _check_mate(binding, inventory.get(name))
        names.setdefault(binding["study"], {})[binding["role"]] = name
    return names
