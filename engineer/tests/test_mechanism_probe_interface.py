"""Mechanism contracts only. No application, model generation or workflow."""

import asyncio
from copy import deepcopy

import pytest
from pydantic import ValidationError

from solidworks_mechanism import AssemblyVerification, compile_joints, probe_spec
from solidworks_mechanism_probe import inspect_draft, probe_positions
from solidworks_motion_plan import MechanismSpec
from solidworks_motion import _drive_pose, group_readings, target_pose
from solidworks_parallel import ParallelAssemblyOperations, reverse_limit

I = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
PARTS = [dict(part_id=p, path=p + ".SLDPRT", quantity=1) for p in ("bed", "carriage", "tool")]
SPEC = dict(
    name="X travel",
    driver="carriage",
    reference="bed",
    kind="linear",
    axis="X",
    direction=-1,
    start=0,
    end=30,
    initial=0,
    datum_offset=4,
    limit=True,
    rigid_group=["tool"],
)


def test_typed_verification_and_joint_recipe():
    v = AssemblyVerification(bounding_box_mm={"z": 3, "x": 1, "y": 2})
    assert v.inputs(3) == dict(component_count=3, bounding_box_mm=[1, 2, 3], no_interference=True)
    with pytest.raises(ValidationError):
        AssemblyVerification(bbox_mm=[1, 2, 3])
    with pytest.raises(ValidationError):
        AssemblyVerification(no_interference=False)
    draft = ParallelAssemblyOperations(
        operations=[
            dict(
                id="insert",
                tool="insert_components",
                arguments={
                    "input_data": {"components": [dict(file_path=p["path"], x=0, y=0, z=0) for p in PARTS]}
                },
            ),
            dict(id="save", tool="save_file"),
        ],
        joints=[dict(left="bed", right="carriage", mate="limit_distance", a=[1, 2, 3], b="Right Plane")],
    )
    compile_joints(draft, PARTS, [SPEC])
    ops = draft.model_dump()["operations"]
    joint = ops[1]["arguments"]["input_data"]
    assert joint["component_b"] == {"$result": "insert#/components/1/component"}
    assert (joint["minimum"], joint["maximum"], joint["distance"]) == (4, 34, 4)
    cfg = probe_spec([SPEC], ops, PARTS, v.inputs(3))
    assert "tool" in cfg["studies"][0]["initial_origins_mm"]
    repair = reverse_limit({"operations": ops}, "joint_1")
    assert repair["operations"][1]["arguments"]["input_data"]["reverse"] and not joint.get("reverse")
    assert reverse_limit({"operations": ops}, "insert") is None


@pytest.mark.parametrize(
    "fault", ["", "reverse", "interference", "group", "stuck", "fixed", "datum", "version"]
)
def test_probe_contract(fault):
    cfg = dict(studies=[deepcopy(SPEC)], parts=PARTS, verification={})
    if fault == "datum":
        cfg["studies"][0]["initial_origins_mm"] = {"carriage": [1, 0, 0]}
    state = []
    pos = 0
    calls = []

    async def call(name, **kw):
        nonlocal pos
        calls.append(name)
        limit = dict(
            components=["bed", "carriage"],
            name="travel",
            type="limit_distance",
            minimum=4,
            maximum=34,
            value=4 + pos,
            suppressed=False,
            alignment=0,
            reverse=False,
        )
        if name == "list_components":
            rows = []
            for p in PARTS:
                part = p["part_id"]
                m = I.copy()
                if part != "bed" and not (part == "tool" and fault == "group"):
                    m[9] = pos / 1000 * (1 if fault == "reverse" else -1)
                rows.append(
                    dict(
                        name=part,
                        configuration="bad" if pos and fault == "version" else "a",
                        file_path=p["path"],
                        suppressed=False,
                        transform=m,
                    )
                )
            return dict(assembly_path="draft", instances=rows)
        if name == "list_mates":
            return dict(assembly_path="draft", mates=[limit])
        if name == "get_component_dof":
            return dict(status="fully", fixed=fault == "fixed")
        if name == "set_component_pose":
            assert kw["draft_probe"] and kw["assembly_path"] == "draft"
            limit["value"] = kw["limit_drive"]["value"]
            pos = 0 if fault == "stuck" else limit["value"] - 4
            return dict(method="limit_mate", limit=limit)
        if name == "check_interference":
            return dict(data=dict(scope="whole assembly", interference_count=int(fault == "interference")))
        raise AssertionError(name)

    probe = inspect_draft(cfg, "draft", call, state.append)
    if fault:
        with pytest.raises(ValueError):
            asyncio.run(probe)
        assert (state[-1].get("reverseMate") == "travel") == (fault == "reverse")
        if fault == "fixed":
            assert "set_component_pose" not in calls
    else:
        summary = asyncio.run(probe)
        assert summary["status"] == "passed" and pos == 0
        assert {s["actual"] for s in summary["steps"]} == {0, 1, 30}
        assert all(s["groups"][0]["passed"] for s in summary["steps"])


def test_rotating_rigid_group_and_unwrapped_sampling():
    study = MechanismSpec(
        name="arm",
        driver="shaft",
        reference="bed",
        kind="rotary",
        axis="Y",
        start=0,
        end=360,
        initial=60,
        pivot_mm=(5, 2, 4),
        rigid_group=["arm"],
    )
    points = probe_positions(study, 2)
    assert points[-1] == 60 and 0 in points and 360 in points
    assert max(abs(b - a) for a, b in zip(points, points[1:])) <= 61
    before = [dict(name="end", part="arm", transform=I)]
    after = [dict(before[0], transform=target_pose(study, I, 150))]
    assert group_readings(study, before, after, 150, 0)[0]["passed"]
    assert not group_readings(study, before, before, 150, 0)[0]["passed"]


def test_free_drive_never_changes_mate_and_dimension_drive_verifies_value():
    dim = dict(type="distance", name="span", datumOffset=4, value=4, components=["a", "b"])
    run = dict(driver="a", reference="b", limit=dim, strategy="free")

    async def call(_, **kw):
        if run["strategy"] == "free":
            assert "limit_drive" not in kw
            return {}
        assert kw["limit_drive"]["value"] == 9
        return dict(method="dimension", limit={**dim, "value": 9})

    assert asyncio.run(_drive_pose(call, "copy", run, I, 5))["method"] == "SetTransformAndSolve3"
    run["dimension"] = run.pop("limit")
    run["strategy"] = "dimension"
    assert asyncio.run(_drive_pose(call, "copy", run, I, 5))["dimension"]["value"] == 9


@pytest.mark.parametrize(
    ("joint", "expected"),
    [
        ("prismatic", ["concentric", "parallel", "limit_distance"]),
        ("revolute", ["concentric", "coincident", "limit_angle"]),
        ("cylindrical", ["concentric"]),
        ("rigid", ["concentric", "coincident", "parallel"]),
    ],
)
def test_joint_expansion_preserves_free_axes(joint, expected):
    from solidworks_mechanism import JointRecipe, expand_joint

    args = dict(left="bed", right="carriage", mate=joint, a=[1, 2, 3], b=[2, 3, 4])
    if joint in ("prismatic", "rigid"):
        args["clock"] = dict(a="Front Plane", b="Front Plane")
    if joint in ("revolute", "rigid"):
        args["seat"] = dict(a=[1, 1, 0], b=[2, 3, 0])
    if joint in ("prismatic", "revolute"):
        args["travel"] = dict(a="Right Plane", b="Right Plane")
    spec = SPEC if joint != "revolute" else dict(SPEC, kind="rotary", pivot_mm=[0, 0, 0])
    assert [j.mate for j in expand_joint(JointRecipe.model_validate(args), [spec])] == expected
