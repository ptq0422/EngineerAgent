import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from starlette.exceptions import HTTPException

from solidworks_authoring_skills import planning_guidance
from solidworks_geometry_guard import (
    check_cut, check_cut_direction, part_contract, verify_snapshot, verify_step,
)
from solidworks_graph import compile_graph
from solidworks_requirement_plan import prepare_static
from solidworks_tools import (
    closed_sketch_arguments, convert, save_partial_progress, validate_arguments, validate_sequence,
)


def part():
    return part_contract({"id": "sample"}, [
        {"id": "dim", "target": "sample", "frame": "part", "parameter": "外形尺寸",
         "specification": "X=60 mm、Y=30 mm、Z=12 mm"},
        {"id": "groove", "target": "sample", "frame": "part", "parameter": "通槽",
         "specification": "沿 X 贯通，槽宽 8 mm、槽深 5 mm，开口面 +Z"},
        {"id": "layout", "target": "sample", "frame": "assembly", "parameter": "外形尺寸",
         "specification": "X=900、Y=200、Z=50"},
    ])


def test_axis_swap_rejected_before_holes():
    op = {"tool": "create_extruded_profile"}
    with pytest.raises(HTTPException, match="XYZ"):
        verify_step(part(), op, {"measured_change": {"solid_body_count_before": 0,
                    "bounding_box_after_mm": [60, 12, 30]}}, [op])


def test_stock_dimensions_do_not_restrict_a_later_boss():
    contract = part_contract({"id": "pin"}, [{"target": "pin", "frame": "part", "parameter": "主体外形",
                                             "specification": "X=12 mm、Y=12 mm、Z=55 mm"}])
    op = {"tool": "create_extrusion"}
    with pytest.raises(HTTPException, match="XYZ"):
        verify_step(contract, op, {"measured_change": {"solid_body_count_before": 0,
                    "bounding_box_after_mm": [12, 55, 12]}}, [op])
    verify_snapshot(contract, {"geometry": {"bounding_box_mm": {"size": [12, 12, 68]}}})


def test_end_plane_through_cut_and_open_face_blind_cut():
    slot = part()["slots"][0]
    before = {"solid": ("solid", (-30, -15, -6, 30, 15, 6), 21600)}
    through = {"depth": 5, "end_condition": "ThroughAllBoth"}
    check_cut_direction(slot, through, {"plane": "Right"}, before)
    check_cut_direction(slot, {"depth": 5}, {"face_point": [3, 2, 6]}, before)
    with pytest.raises(HTTPException, match="槽底"):
        check_cut_direction(slot, through, {"face_point": [3, 2, 6]}, before)
    with pytest.raises(HTTPException, match="槽深"):
        check_cut({"tool": "create_cut_profile"}, {"feature": {"depth": 4}}, slot)
    with pytest.raises(HTTPException, match="冲突"):
        check_cut({"tool": "create_cut_extrude", "description": "盲切 5 mm"}, through, None)


def test_volume_and_topology_are_independent_checks():
    op = {"tool": "create_cut_extrude", "measurement_ids": ["groove"]}
    result = {"measured_change": {"bounding_box_after_mm": [60, 30, 12]},
              "body_verification": {"before_count": 1, "after_count": 1,
                                    "target_volume_before_mm3": 21600, "target_volume_after_mm3": 19200}}
    verify_step(part(), op, result, [op])
    result["body_verification"]["after_count"] = 2
    with pytest.raises(HTTPException, match="分成"):
        verify_step(part(), op, result, [op])
    result["body_verification"].update(after_count=1, target_volume_after_mm3=19300)
    with pytest.raises(HTTPException, match="体积"):
        verify_step(part(), op, result, [op])


def test_saved_slot_floor_checked_even_if_volume_matches():
    face = {"type": "plane", "normal": [0, 0, 1], "box_mm": [-30, -4, 1, 30, 4, 1]}
    raw = {"geometry": {"solid_body_count": 1, "volume_mm3": 19200,
                        "bounding_box_mm": {"size": [60, 30, 12], "max": [30, 15, 6]}},
           "topology": {"faces": {"faces": [face]}}}
    verify_snapshot(part(), raw)
    face["box_mm"] = [-30, -4, 2, 30, 4, 2]
    with pytest.raises(HTTPException, match="槽底"):
        verify_snapshot(part(), raw)
    raw["geometry"]["solid_body_count"] = 2
    with pytest.raises(HTTPException, match="实体数"):
        verify_snapshot(part(), raw)


@pytest.mark.parametrize("kind", ["add_line", "add_rectangle"])
def test_degenerate_batch_after_reference_resolution(kind):
    ref = {"$result": "map#/p"}
    args = {"input_data": {"entities": [{"tool": kind, "params": {
        "x1": 1, "x2": ref, "y1": 0, "y2": 0 if kind == "add_line" else 5}}]}}
    tool = {"name": "create_cut_profile", "schema": {}}
    validate_arguments(tool, args, allow_unresolved=True)
    with pytest.raises(HTTPException, match="entities"):
        validate_arguments(tool, convert(args, {"map"}, set(), {"map": {"p": 1}}))


def test_sketch_uses_exit_result_only_after_close_and_in_same_document():
    start = {"id": "open", "tool": "create_sketch"}
    close = {"id": "close", "tool": "exit_sketch"}
    args = {"input_data": {"sketch_name": {"$result": "open#/sketch/name"}}}
    replies = {"open": {"sketch": {"name": "Sketch1"}}, "close": {"sketch": {"name": "Outline"}}}

    def resolve(rows):
        return closed_sketch_arguments("create_cut_extrude", args, rows, replies)

    assert resolve([start]) == args
    assert resolve([start, close])["input_data"]["sketch_name"] == "Outline"
    assert resolve([start, close, {"tool": "create_part"}]) == args
    replies["close"] = {"warning": "empty sketch"}
    with pytest.raises(HTTPException, match="empty sketch"):
        resolve([start, close])


@pytest.mark.parametrize("tool,inputs,error", [
    ("transform_points", {"source": "part", "target": "sketch", "points_mm": [[0, 0, 0]], "sketch": "Top"}, "基准面"),
    ("create_cut_profile", {"sketch": {"plane": "Front"}}, "feature.depth"),
    ("create_hole_group", {"feature": {"sketch_name": "bad"}}, "feature.sketch_name"),
])
def test_invalid_plan_fields(tool, inputs, error):
    with pytest.raises(HTTPException, match=error):
        validate_sequence([{"id": "op", "tool": tool, "arguments": {"input_data": inputs}}],
                          {tool: {"name": tool, "schema": {}}})


def test_unambiguous_compound_sketch_name_is_moved_without_overwriting():
    tool = "create_cut_profile"
    catalog = {tool: {"name": tool, "schema": {}}}
    args = {"sketch": {"plane": "Right"}, "feature": {"depth": 7, "sketch_name": "Profile"}}
    op = {"id": "slot", "tool": tool, "arguments": {"input_data": args}}
    validate_sequence([op], catalog)
    normalized = op["arguments"]["input_data"]
    assert normalized["sketch"]["sketch_name"] == "Profile"
    assert normalized["feature"] == {"depth": 7}
    args["sketch"]["sketch_name"] = "Conflict"
    op["arguments"] = {"input_data": args}
    with pytest.raises(HTTPException, match="feature.sketch_name"):
        validate_sequence([op], catalog)


def test_unknown_dependency_is_identified():
    with pytest.raises(HTTPException, match="obsolete"):
        compile_graph([{"id": "op", "arguments": {}, "depends_on": ["obsolete"]}])


def test_missing_rule_deferred_for_checklist():
    plan = {"parallelBuild": {"assembly": {"interfaces": [{"requirement": "r", "operation": "coaxial"}]}},
            "modelRequirements": {"parameters": [{"id": "r", "parameter": "同轴", "specification": "两轴同轴",
                                                   "checklist": True}]}}
    prepare_static(plan)
    assert "r" in plan["parallelBuild"]["staticDeferred"]
    assert not plan["parallelBuild"]["assembly"]["interfaces"]


@pytest.mark.parametrize("case", ["restored", "ambiguous", "changed"])
def test_checkpoint_requires_unique_original_and_rechecks_focus(tmp_path, case):
    source = "UnsavedPart"
    calls = []

    async def invoke(name, args, **kwargs):
        calls.append(name)
        if name == "save_as":
            Path(args["input_data"]["file_path"]).write_bytes(b"checkpoint")
        if name == "list_open_documents":
            return {"documents": [{"title": source}] * (2 if case == "ambiguous" else 1)}
        return {}

    inspect = AsyncMock(side_effect=[source, "Other", source if case == "restored" else "Other"])
    task = save_partial_progress(tmp_path / "job.json", [{"id": "cut"}], 1, {}, {}, [], invoke, inspect, source)
    if case == "restored":
        assert asyncio.run(task)
        assert calls[-1] == "activate_document"
    else:
        with pytest.raises(HTTPException, match="原文档"):
            asyncio.run(task)
        assert not (tmp_path / "job.resume/latest.json").exists()
        if case == "ambiguous":
            assert "activate_document" not in calls


def test_reactivated_document_must_have_same_body_measurements(tmp_path):
    source = "UnsavedPart"
    before = {"name": "Boss", "volume_mm3": 80, "bounding_box_mm": {"min": [0, 0, 0], "max": [4, 5, 4]}}
    results = {"cut": {"body_report": {"bodies": [before]}}}

    async def invoke(name, args, **kwargs):
        if name == "save_as":
            Path(args["input_data"]["file_path"]).write_bytes(b"checkpoint")
        if name == "list_open_documents":
            return {"documents": [{"title": source, "is_active": True}]}
        if name == "list_bodies":
            return {"bodies": [{**before, "volume_mm3": 70}]}
        return {}

    inspect = AsyncMock(side_effect=[source, "Other", source, source])
    with pytest.raises(HTTPException, match="体积"):
        asyncio.run(save_partial_progress(tmp_path / "job.json", [{"id": "cut"}], 1, results,
                                          {}, [], invoke, inspect, source))
    assert not (tmp_path / "job.resume/latest.json").exists()


def test_explicit_multiple_bodies_and_legacy_plane_inventory():
    contract = part_contract({"id": "unit"}, [{"target": "unit", "frame": "part", "parameter": "实体数量",
                                               "specification": "2 个"}])
    op = {"tool": "create_cut_profile"}
    verify_step(contract, op, {"measured_change": {"solid_body_count_before": 1,
                                                  "solid_body_count_after": 2}}, [op])
    verify_snapshot(contract, {"geometry": {"solid_body_count": 2}})
    verify_snapshot(part(), {"geometry": {"solid_body_count": 1, "bounding_box_mm": {
        "size": [60, 30, 12], "max": [30, 15, 6]}},
        "planes": {"faces": [{"type": "plane", "normal": [0, 0, 1], "box_mm": [-30, -4, 1, 30, 4, 1]}]}})


def test_planning_includes_geometry_guidance():
    prompt = planning_guidance(drawing=False)
    for term in ("ThroughAllBoth", "Blind", "exit_sketch", "depends_on", "槽深", "实体数"):
        assert term in prompt

