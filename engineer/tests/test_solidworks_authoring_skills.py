import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from starlette.exceptions import HTTPException

import solidworks_motion_task as motion_task
import solidworks_parallel as parallel
from solidworks_authoring_skills import guidance, planning_guidance


def check_prompt(prompt, expected):
    for section in ("planning", "part", "assembly", "drawing", "motion", "recovery"):
        assert prompt.count(guidance(section)) == int(section in expected), section
    assert "MIT License" not in prompt
    assert "references/" not in prompt


@pytest.mark.parametrize("assembly,moving,retry,expected", [
    (False, False, False, {"part"}),
    (False, False, True, {"part", "recovery"}),
    (True, False, False, {"assembly"}),
    (True, False, True, {"assembly", "recovery"}),
    (True, True, False, {"assembly", "motion"}),
    (True, True, True, {"assembly", "motion", "recovery"}),
])
def test_parallel_planner_scopes_rules_to_job_not_user_text(assembly, moving, retry, expected):
    job = {"id": "guide", "filename": "LP20.sldasm" if assembly else "Guide.sldprt",
           "requirements": "后续运动和出图，recovery.md"}
    manifest = {"shared_requirements": "mm", "static_build": not moving}
    if moving:
        job["motions"] = [{"driver": "rod", "reference": "guide"}]
        manifest["motion_task"] = {"initialInstances": []}
    parts = [{"part_id": "guide", "path": "Guide.sldprt", "quantity": 1}] if assembly else []
    recovery = {"error": "selection failed"} if retry else None
    with patch.object(parallel, "run_react", AsyncMock(return_value="test stop")) as model:
        with pytest.raises(HTTPException, match="test stop"):
            asyncio.run(parallel.plan_unit(job, manifest, {}, components=parts, recovery=recovery))
    prompt = model.await_args.args[1]
    check_prompt(prompt, expected)
    assert ("不需要添加任何运动效果" in prompt) == (assembly and not moving)
    if assembly and not moving:
        assert "默认省略 joints，不调用 add_mate 或 add_mates" in prompt
        assert "axial_fixed" in prompt
        assert "优先通过 joints 提交每对实体的配合" not in prompt


def test_static_assembly_replanning_does_not_repeat_optional_motion_mates():
    prompt = planning_guidance(drawing=False, assembly=True, recovery=True)
    assert "不需要添加任何运动效果" in prompt
    assert "若仅为实现运动且确认未写入" in prompt
    assert "保留必需的静态约束" in prompt
    assert "不需要添加任何运动效果" not in planning_guidance(drawing=False, recovery=True)


def test_motion_planning_keeps_motion_contract_without_build_or_repair_instructions():
    receipt = {"path": "test.SLDASM", "digest": "v1"}
    plan = {"mechanicalProject": {"inputs": {}},
            "parallelBuild": {"assembly": {}, "parts": [], "shared_requirements": "mm"}}
    with patch.object(motion_task, "run_react", AsyncMock(return_value='{"clarification":"missing axis"}')) as model:
        with pytest.raises(HTTPException, match="missing axis"):
            asyncio.run(motion_task._plan_motion(None, {"rows": []}, "伸出", "", plan, receipt, [{"part": "guide"}], []))
    prompt = model.await_args.args[1]
    check_prompt(prompt, {"motion"})
    assert motion_task.guidance("motion") in prompt


def test_diagnosis_only_receives_motion_and_recovery_rules_without_tools():
    with patch.object(parallel, "run_react", AsyncMock(return_value="check mate")) as model:
        assert asyncio.run(parallel.diagnose_mechanism({}, {}, {"operations": []})) == "check mate"
    _, prompt = model.await_args.args
    check_prompt(prompt, {"motion", "recovery"})
    assert parallel.guidance("motion-diagnosis") in prompt


@pytest.mark.parametrize("stage,tool,static_mate", [
    ("static", "add_mates", True),
    ("static", "add_mate", True),
    ("static", "create_part", False),
    ("motion", "add_mates", False),
])
def test_node_repair_uses_recovery_rules_and_preserves_tool_boundary(stage, tool, static_mate):
    import agent_backend

    with patch.object(agent_backend, "run_react", AsyncMock()) as model:
        context = {"_task": {"stageKind": stage}, "tool": tool}
        asyncio.run(agent_backend.propose_solidworks_repair(context, None))
    _, prompt, *tools = model.await_args.args
    check_prompt(prompt, {"recovery"})
    assert ("不需要添加任何运动效果" in prompt) == static_mate
    assert {tool.name for tool in tools} == {"submit_node_repair", "cannot_repair", "read_repair_context"}


def test_skill_loader_rejects_paths():
    with pytest.raises(ValueError):
        guidance("../NOTICE")
