"""Isolated motion interface tests. No SolidWorks process or model writes."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from engineering_tasks import digest
from solidworks_measurement_engine import compile_rule
from solidworks_motion import _angle, inspect_motion, target_pose
from solidworks_motion_plan import MotionStudy

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]


def test_rotation_about_external_pivot_and_unwrapped_turn():
    study = MotionStudy(
        name="rotation",
        driver="shaft",
        reference="block",
        kind="rotary",
        axis="Z",
        start=0,
        end=360,
        initial=0,
        pivot_mm=(10, 0, 0),
        samples=5,
    )
    frames = [target_pose(study, IDENTITY, p) for p in study.positions()]
    assert target_pose(study, IDENTITY, 90)[9:12] == pytest.approx([0.01, -0.01, 0])
    assert sum(_angle(a, b, 2) for a, b in zip(frames, frames[1:])) == pytest.approx(360)
    assert frames[-1] == pytest.approx(IDENTITY)


@pytest.mark.parametrize(
    "failure", ["", "blocked", "middle", "fully", "fixed", "limit_changed", "collision", "drift", "gap",
                "wrong_origin", "group_lag", "wrong_datum"]
)
def test_sample_receipts_use_solver_return_and_discard_copy(tmp_path, failure):
    @asynccontextmanager
    async def service(name):
        yield None

    assembly = tmp_path / "guide.sldasm"
    assembly.write_text("original")
    reference = {"path": str(assembly), "digest": digest(assembly), "dependencies": []}
    instances, models = [], {}
    parts = ["slide", "base", "jaw"] if failure == "group_lag" else ["slide", "base"]
    for part in parts:
        path = tmp_path / (part + ".sldprt")
        path.write_text(part)
        reference["dependencies"].append({"path": str(path), "digest": digest(path)})
        models[part] = {
            "model": part,
            "document": path.name,
            "path": str(path),
            "snapshot": digest(path),
            "configuration": "默认",
            "part": part,
        }
        instances.append(
            {
                "name": part + "-1",
                "file_path": str(path),
                "part": part,
                "dirty": False,
                "suppressed": False,
                "configuration": "默认",
                "transform": IDENTITY.copy(),
            }
        )
    models["3"] = {
        "model": "3",
        "document": assembly.name,
        "snapshot": digest(assembly),
        "configuration": "默认",
        "instances": instances,
    }
    study = MotionStudy(
        name="slide",
        driver="slide",
        reference="base",
        kind="linear",
        axis="Z",
        start=0,
        initial=0,
        end=100,
        samples=3,
        limit=True,
        datum_offset=10,
        initial_origins_mm={"slide": [0, 0, 20]} if failure == "wrong_origin" else {},
        rigid_group=["jaw"] if failure == "group_lag" else [],
        checks=[
            {"requirement": "stroke", "operation": "travel"},
            {"requirement": "extended", "operation": "size", "at": [100]},
            {"requirement": "limits", "operation": "limits"},
            {"requirement": "nohit", "operation": "interference"},
        ],
    )
    manifest = {"parts": [{"id": p} for p in parts], "assembly": {"motions": [study.model_dump()]}}
    params = []
    for key, name, spec in [
        ("stroke", "有效行程", "100 mm"),
        ("extended", "伸出状态整模总长", "150 mm"),
        ("limits", "轴向限位范围", "s=0至100 mm"),
        ("nohit", "采样姿态干涉", "无干涉"),
    ]:
        row = {"id": key, "parameter": name, "specification": spec, "frame": "motion", "axis": "Z"}
        params.append({**row, "rule": compile_rule(row)})
    active = None
    slide = IDENTITY.copy()
    fixed = IDENTITY.copy()
    events, runs = [], []

    async def tool(_, name, input_data=None, **options):
        nonlocal active
        if name == "open_model":
            active = input_data["file_path"]
            assert input_data["read_only"] and active != str(assembly)
            return {}
        if name == "list_open_documents":
            return {"documents": [{"is_active": True, "path": active}] if active else []}
        if name == "close_model":
            assert not input_data["save"]
            active = None
            return {}
        if name == "get_model_info":
            return {"model_info": {"configuration": "默认"}}
        if name == "list_components":
            return {
                "assembly_path": active,
                "instances": [{**i, "transform": t.copy()} for i, t in zip(instances, [slide, fixed, IDENTITY])],
            }
        if name == "get_component_dof":
            return {"status": "fully" if failure == "fully" else "under", "fixed": failure == "fixed"}
        if name == "list_mates":
            return {
                "assembly_path": active,
                "mates": [
                    {
                        "type": "limit_distance",
                        "name": "stroke",
                        "minimum": 10,
                        "maximum": 110,
                        "value": 15 if failure == "wrong_datum" else 10,
                        "suppressed": False,
                        "components": ["slide-1", "base-1"],
                    }
                ],
            }
        if name == "set_component_pose":
            assert input_data["assembly_path"] == active
            target = input_data["transform"][11] * 1000
            assert input_data["limit_drive"] == {
                "kind": "limit_distance",
                "name": "stroke",
                "reference": "base-1",
                "value": target + 10,
            }
            limit = (await tool(None, "list_mates"))["mates"][0]
            limit["value"] = target + 10
            if failure == "limit_changed":
                limit["minimum"] = 0
            if failure != "blocked" and not (failure == "middle" and target == 50):
                slide[:] = input_data["transform"]
            if failure == "drift":
                fixed[11] = 0.01
            return {"method": "limit_mate", "transform": input_data["transform"], "limit": limit}
        if name == "verify_model":
            size = [20, 20, 50 + 1000 * slide[11]]
            return {"measured": {"bounding_box_mm": {"min": [0, 0, 0], "max": size, "size": size}}}
        if name == "check_interference":
            return {
                "data": {
                    "scope": "whole assembly",
                    "interference_count": int(failure == "collision" and slide[11] == 0.05),
                }
            }
        if name == "component_clearance":
            if failure == "gap":
                raise ValueError("missing clearance")
            return {"assembly_path": active, "distance_mm": 0.1}
        raise AssertionError(name)

    updates, summary = asyncio.run(
        inspect_motion(
            manifest,
            models,
            {"3": {"reference": reference}},
            {},
            params,
            service,
            tool,
            tmp_path,
            runs,
            events.append,
        )
    )
    assert active is None and digest(assembly) == reference["digest"]
    assert not list(tmp_path.glob("~acceptance-*"))
    if failure == "wrong_origin":
        assert summary[0]["status"] == "failed"
        assert runs[0]["initialErrors"] and runs[0]["rejectedInitialTransforms"]["slide-1"] == IDENTITY
        assert runs[0]["frames"] == [] and runs[0]["coverage"]["unmeasured"] == 3
        assert updates["limits"]["passed"] is True
        assert all(updates[key]["passed"] is None for key in ("nohit", "stroke", "extended"))
    elif failure == "wrong_datum":
        assert runs[0]["unverifiedDatum"] and runs[0]["coverage"]["reached"] == 0
        assert summary[0]["status"] == "missing" and updates["limits"]["passed"] is True
        assert updates["nohit"]["passed"] is None and "零点" in updates["nohit"]["detail"]
    elif failure == "group_lag":
        assert summary[0]["status"] == "failed"
        assert runs[0]["coverage"]["reached"] == 1
        assert all(f["driverReached"] and not f["reached"] for f in runs[0]["frames"][1:])
        assert updates["extended"]["passed"] is None and "jaw-1" in updates["extended"]["detail"]
        assert updates["nohit"]["passed"] is None
    elif failure == "drift":
        assert summary[0]["status"] == "missing"
    elif failure == "gap":
        assert summary[0]["status"] == "missing"
        assert updates["extended"]["passed"] and updates["stroke"]["passed"] and updates["nohit"]["passed"]
    elif failure == "fixed":
        assert len(runs[0]["frames"]) == 1 and runs[0]["frames"][0]["box"]
        assert updates["limits"]["passed"] and updates["extended"]["passed"] is None
    elif failure == "limit_changed":
        assert updates["limits"]["passed"] and len(runs[0]["frames"]) == 1
        assert summary[0]["status"] == "missing"
        assert "第 2 个姿态" in runs[0]["error"] and "原生限位" in runs[0]["error"]
    elif failure in {"blocked", "middle"}:
        assert summary[0]["status"] == "failed"
        assert len(runs[0]["frames"]) == 3
        assert runs[0]["frames"][1]["box"] is None
        assert "目标 50 mm" in updates["stroke"]["detail"] and "实测 0 mm" in updates["stroke"]["detail"]
        assert updates["stroke"]["passed"] is None
        assert updates["extended"]["passed"] is (True if failure == "middle" else None)
        assert updates["limits"]["passed"] is True
    else:
        assert len(runs[0]["frames"]) == 3 and len(events) >= 3
        assert updates["extended"]["actual"] == 150 and updates["limits"]["passed"] is True
        assert updates["stroke"]["actual"] == 100 and updates["nohit"]["passed"] == (failure in ("", "fully"))
        assert summary[0]["passed"] == (failure in ("", "fully"))


def test_gear_follower_must_match_native_ratio():
    from solidworks_motion import _transmission

    study = MotionStudy(
        name="gears",
        driver="a",
        reference="housing",
        kind="rotary",
        axis="Z",
        start=0,
        end=90,
        initial=0,
        pivot_mm=(0, 0, 0),
        coupling="gear",
        follower="b",
    )
    run = {
        "driver": "a1",
        "follower": "b1",
        "coupling": {"components": ["a1", "b1"], "numerator": 1, "denominator": 2},
    }
    before = [{"name": "b1", "part": "b", "transform": IDENTITY}]
    after = [{**before[0], "transform": target_pose(study, IDENTITY, -45)}]
    assert _transmission(study, run, before, after, 90, IDENTITY, 0)[2]["passed"]
    assert not _transmission(study, run, before, before, 90, IDENTITY, 0)[2]["passed"]


def test_limit_uses_native_datum_and_checks_initial():
    from solidworks_motion import _binding
    from solidworks_motion_plan import validate_motion_build

    study = MotionStudy(
        name="offset",
        driver="rod",
        reference="case",
        kind="linear",
        axis="Z",
        start=0,
        end=100,
        limit=True,
        initial=0,
        datum_offset=20,
    )
    validate_motion_build(
        [study.model_dump()],
        [
            {
                "tool": "add_mate",
                "arguments": {
                    "input_data": {
                        "mate_type": "limit_distance",
                        "minimum": 20,
                        "maximum": 120,
                        "distance": 20,
                    }
                },
            }
        ],
    )
    rows = [{"part": "rod", "name": "r"}, {"part": "case", "name": "b"}]
    mate = {
        "type": "limit_distance",
        "components": ["r", "b"],
        "suppressed": False,
        "minimum": 20,
        "maximum": 120,
        "value": 20,
    }
    run = {}
    _binding(study, rows, [mate], run)
    assert run["limit"]["minimum"] == 0 and run["limit"]["maximum"] == 100
    with pytest.raises(ValueError):
        _binding(study, rows, [{**mate, "value": 15}], {})


def test_nested_part_names_do_not_hide_separate_references():
    from solidworks_assembly_acceptance import _named_parts

    parts = {"P": {"part": "P", "targets": ["活塞"]}, "R": {"part": "R", "targets": ["活塞杆"]}}
    assert _named_parts("滑动过程中活塞杆与前盖同心", parts, set(parts)) == {"R"}
    assert _named_parts("活塞杆、活塞和前盖同心", parts, set(parts)) == {"R", "P"}
    assert _named_parts("P/R 同心", parts, set(parts)) == {"R", "P"}
