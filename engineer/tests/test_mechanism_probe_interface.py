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


@pytest.mark.parametrize("fault", ["", "lateral", "extra", "reference", "missing", "opposite", "datum",
                                   "ambiguous", "unbound", "nonfinite", "wrong_pair"])
def test_limit_flip_requires_one_identified_rigid_translation(fault):
    from solidworks_mechanism import inserted_paths, mirrored_limit, placement_spec

    items = [dict(file_path=p["path"], x=x) for p, x in zip(PARTS, [0, 4, 17])]
    receipts = [dict(file_path=p["path"], component=n) for p, n in zip(PARTS, ["A", "B", "C"])]
    if fault == "ambiguous":
        items.append(items[-1])
    ops = [dict(id="i", tool="insert_components", arguments=dict(components=items))]
    targets = placement_spec([SPEC], ops, PARTS)["targets"]
    instances = inserted_paths(ops, {"i": {"components": receipts}})
    moved = {"C": dict(before=[17, 0, 0], after=[9, 0, 0]), "B": dict(before=[4, 0, 0], after=[-4, 0, 0])}
    mate = dict(native=dict(type="limit_distance", value=4, suppressed=False),
                components=["B", "A"], component_paths=["CARRIAGE.sldprt", "BED.sldprt"], placement_mm=moved)
    if fault == "lateral":
        moved["C"]["after"][1] = 2
    elif fault in ("extra", "reference"):
        moved["A" if fault == "reference" else "D"] = moved["B"]
    elif fault == "missing":
        del moved["C"]
    elif fault == "opposite":
        moved["C"]["after"][0] = 25
    elif fault == "datum":
        moved["C"] = dict(before=[18, 0, 0], after=[10, 0, 0])
    elif fault == "unbound":
        del instances["C"]
    elif fault == "nonfinite":
        moved["B"]["after"][0] = float("nan")
    elif fault == "wrong_pair":
        mate["component_paths"][1] = "unknown.sldprt"
    result = mirrored_limit(mate, targets, instances)
    if fault:
        assert result is None
    else:
        assert result["code"] == "LIMIT_SIDE_MIRRORED"
        assert (result["expected"], result["actual"], result["moved"]) == (4, -4, ["B", "C"])


@pytest.mark.parametrize("fault,code", [
    ("", None), ("drift", "INITIAL_POSE_MISMATCH"), ("rotation", "INITIAL_POSE_MISMATCH"),
    ("wrong_doc", "INITIAL_POSE_UNVERIFIED"), ("collision", "INITIAL_INTERFERENCE_CHECK"),
    ("partial", "INITIAL_INTERFERENCE_CHECK"),
])
def test_initial_layout_never_drives_or_saves(fault, code):
    from solidworks_mechanism_probe import initial_layout_failure

    study = dict(SPEC, initial_origins_mm={"bed": [0, 0, 0]}, initial_bases={"tool": I[:9]})
    config = dict(studies=[study], parts=PARTS, verification={"no_interference": True})
    rows = [dict(name=p["part_id"], file_path=p["path"], transform=I.copy(), configuration="a",
                 suppressed=False) for p in PARTS]
    if fault == "drift":
        rows[0]["transform"][10] = 0.01
    if fault == "rotation":
        rows[2]["transform"][:6] = [-1, 0, 0, 0, -1, 0]

    async def invoke(name, args, *, document_expected):
        assert document_expected == "draft"
        if name == "list_components":
            return dict(assembly_path="other" if fault == "wrong_doc" else "draft", instances=rows)
        assert name == "check_interference" and args["input_data"]["include_hidden"]
        return dict(data=dict(scope="selection" if fault == "partial" else "whole assembly",
                              interference_count=int(fault == "collision")))

    issue = asyncio.run(initial_layout_failure(config, "draft", invoke))
    assert (issue or {}).get("code") == code


def test_executor_discards_incorrect_initial_pose_before_save(tmp_path):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from solidworks_tools import AssemblyDraftDiscarded, execute_sequence

    active = None
    calls = []

    @asynccontextmanager
    async def service(_):
        names = ["create_assembly", "list_components", "save_file", "close_model"]
        yield SimpleNamespace(list_tools=AsyncMock(return_value=[
            SimpleNamespace(name=n, description=n, input_params={}) for n in names
        ]))

    async def tool(_, name, **kwargs):
        nonlocal active
        if name == "list_open_documents":
            return {"documents": [{"path": active, "is_active": True}] if active else []}
        calls.append(name)
        if name == "create_assembly":
            active = "draft"
        elif name == "list_components":
            return dict(assembly_path=active, instances=[
                dict(name=p["part_id"], file_path=p["path"], transform=I, configuration="a",
                     suppressed=False) for p in PARTS
            ])
        elif name == "close_model":
            assert kwargs["input_data"] == {"save": False}
            active = None
        else:
            pytest.fail(name)
        return {"status": "success"}

    target = "slide.sldasm"
    plan = dict(operations=[
        dict(id="new", tool="create_assembly", arguments={}),
        dict(id="save", tool="save_file", arguments={"input_data": {"file_path": {"$output": target}}}),
    ], outputFolder=str(tmp_path), outputNames=[target], assemblyDependencies=[p["path"] for p in PARTS],
        initialLayout=dict(parts=PARTS, studies=[dict(SPEC, initial_origins_mm={"tool": [4, 0, 0]})],
                           verification={}))
    with pytest.raises(AssemblyDraftDiscarded, match="INITIAL_POSE_MISMATCH"):
        asyncio.run(execute_sequence(plan, tmp_path / "report.json", service, tool, AsyncMock()))
    assert calls == ["create_assembly", "list_components", "close_model"] and active is None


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


def transmission_fixture(kind):
    gear = kind == "gear"
    study = MechanismSpec(
        name="drive",
        kind="rotary",
        axis="Z",
        start=0,
        end=90,
        initial=0,
        driver="rotor",
        reference="housing",
        pivot_mm=[0, 0, 0],
        coupling=kind,
        follower="out",
        follower_direction=1,
        follower_axis="Y" if kind == "rack_pinion" else "Z",
    )
    stop = MechanismSpec(
        name="stop",
        kind="rotary" if gear else "linear",
        axis=study.follower_axis,
        start=10,
        end=110,
        initial=20,
        driver="out",
        reference="bed",
        pivot_mm=[0, 0, 0] if gear else None,
        limit=True,
    )
    instances = [dict(part=k, name=k + "-1", transform=I) for k in ("rotor", "out", "housing", "bed")]
    native = [
        dict(
            type=kind,
            name="link",
            components=["rotor-1", "out-1"],
            suppressed=False,
            **({"numerator": 1, "denominator": 2} if gear else {"travel_per_rev_mm": 8}),
        ),
        dict(
            type="limit_angle" if gear else "limit_distance",
            name="stop",
            components=["out-1", "bed-1"],
            suppressed=False,
            minimum=10,
            maximum=110,
            value=20,
        ),
    ]
    return study, instances, native, [study.model_dump(), stop.model_dump()]


@pytest.mark.parametrize("kind", ["screw", "gear", "rack_pinion"])
def test_follower_limit_receipt(kind):
    from solidworks_motion import _binding, verify_follower_limit

    spec, instances, mates, studies = transmission_fixture(kind)
    run = {}
    _binding(spec, instances, mates, run, studies)
    policy = run["transmissionPlan"]
    assert policy["ground"] == "bed-1" and policy["inputMode"] == "temporary_angle"
    assert policy["requiredSpan"] == (45 if kind == "gear" else 2)

    async def call(name, **kw):
        assert name == "set_component_pose" and kw["component"] == "rotor-1"
        assert kw["angular_drive"]["follower_limit"] == "stop" and "limit_drive" not in kw
        return {
            "component": "rotor-1",
            "method": "temporary_angle",
            "assembly_path": "a",
            "angular": {
                "restored": True,
                "removed": True,
                "mate": "link",
                "passiveLimit": {**mates[1], "restored": True, "ground": "bed-1", "value": 21},
            },
        }

    proof = asyncio.run(_drive_pose(call, "a", run, I, 45, draft=True))
    reading = {"unit": policy["outputUnit"], "actual": 1, "passed": True}
    verify_follower_limit(run, proof, reading)
    assert reading["passed"]
    reading["actual"] = 0
    verify_follower_limit(run, proof, reading)
    assert not reading["passed"] and reading["code"] == "LIMIT_POSE_MISMATCH"

    async def failed(name, **kw):
        raw = await call(name, **kw)
        raw["angular"]["passiveLimit"]["restored"] = False
        return raw

    with pytest.raises(ValueError, match="恢复"):
        asyncio.run(_drive_pose(failed, "a", run, I, 45))


@pytest.mark.parametrize(
    "error", ["range", "axis", "ambiguous", "wrong_anchor", "no_binding", "missing", "suppressed"]
)
def test_invalid_stop_bindings_are_rejected(error):
    from solidworks_motion import _binding

    spec, instances, mates, studies = transmission_fixture("screw")
    if error == "range":
        mates[0]["travel_per_rev_mm"] = 390
    if error == "axis":
        studies[-1]["axis"] = "X"
    if error == "ambiguous":
        mates.append({**mates[1], "name": "second"})
    if error == "wrong_anchor":
        mates[1]["components"][1] = "housing-1"
    if error == "missing":
        mates.pop()
    if error == "suppressed":
        mates[1]["suppressed"] = True
    if error == "no_binding":
        studies.pop()
    with pytest.raises(ValueError):
        _binding(spec, instances, mates, {}, studies)


def test_reversal_requires_directional_evidence():
    from solidworks_motion import _binding, _transmission

    spec, instances, mates, studies = transmission_fixture("screw")
    run = {}
    _binding(spec, instances, mates, run, studies)
    moved = deepcopy(instances)
    for mm, code in [
        (0, "FOLLOWER_STALLED"),
        (-1, "TRANSMISSION_REVERSED"),
        (0.4, "TRANSMISSION_RATIO"),
        (1, None),
    ]:
        moved[1]["transform"] = list(I)
        moved[1]["transform"][11] = mm / 1000
        reading = _transmission(spec, run, instances, moved, 45, I, 0)[2]
        assert reading["code"] == code
    draft = {
        "operations": [
            dict(
                id="pitch", tool="add_mate", arguments={"input_data": {"mate_type": "screw", "reverse": True}}
            )
        ]
    }
    assert not reverse_limit(draft, "pitch")["operations"][0]["arguments"]["input_data"]["reverse"]
    assert draft["operations"][0]["arguments"]["input_data"]["reverse"]


def test_initial_angle_is_not_full_span():
    from solidworks_motion import _check
    from solidworks_motion_plan import MotionCheck

    spec, _, _, _ = transmission_fixture("screw")
    check = MotionCheck(requirement="A", operation="driver_angle")
    row = {"id": "A", "parameter": "初始转角", "specification": "0", "rule": {"expected": "0"}}
    frames = [
        {"index": 1, "actual": 0, "target": 0, "reached": True},
        {"index": 2, "actual": 90, "target": 90, "reached": True},
    ]
    result = _check(
        row,
        check,
        dict(id="r", driver="d", unit="deg"),
        frames,
        dict(document="a", model="m", snapshot="s"),
        spec,
    )
    assert result["passed"] and result["actual"] == 0


def test_input_and_output_limits_do_not_drive_together():
    from solidworks_motion import _binding

    spec, instances, mates, studies = transmission_fixture("gear")
    spec.limit = True
    active = dict(
        name="input_angle",
        type="limit_angle",
        components=["rotor-1", "housing-1"],
        suppressed=False,
        minimum=0,
        maximum=90,
        value=0,
    )
    run = {}
    _binding(spec, instances, [*mates, active], run, studies)
    assert run["transmissionPlan"]["inputMode"] == "native_angle"

    async def call(name, **kw):
        assert kw["limit_drive"]["name"] == "input_angle"
        assert kw["angular_drive"]["follower_limit"] == "stop"
        return dict(
            assembly_path="a",
            component="rotor-1",
            method="limit_mate",
            limit={**active, "value": 30},
            angular=dict(
                mate="link",
                restored=True,
                passiveLimit={**mates[1], "ground": "bed-1", "value": 35, "restored": True},
            ),
        )

    proof = asyncio.run(_drive_pose(call, "a", run, I, 30))
    assert proof["limit"]["value"] == 30 and proof["angular"]["passiveLimit"]["value"] == 35


def test_unknown_direction_cannot_hide_an_unreachable_endpoint():
    from solidworks_motion import _binding

    spec, instances, mates, studies = transmission_fixture("gear")
    spec.follower_direction = None
    mates[0].update(numerator=1, denominator=1)
    mates[1]["value"] = studies[-1]["initial"] = 60
    with pytest.raises(ValueError, match="超出"):
        _binding(spec, instances, mates, {}, studies)
