"""Source-backed conditions and repeat-component checks, with no desktop or network."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

from solidworks_assembly_acceptance import OccurrenceIndex, check_component_group, check_component_origin
from solidworks_inspection_skills import describe_checks
from solidworks_project import acceptance_summary
from solidworks_requirement_acceptance import review_exceptions
from solidworks_requirement_plan import RequirementAnalysis, measurement_table, supported_requirements


def test_condition_roles_do_not_depend_on_titles():
    text = "尺寸统一采用 mm。比较窗口 ±0.05 mm。座板长度 80。两侧边界 Y=±4 mm。"
    draft = RequirementAnalysis.model_validate({
        "conditions": [
            dict(source_id="s", kind="unit", parameter="标尺", quantity="length",
                 specification="mm", quote="尺寸统一采用 mm"),
            dict(source_id="s", kind="tolerance", parameter="比较窗口", quantity="length",
                 specification="±0.05 mm", quote="比较窗口 ±0.05 mm"),
        ],
        "parameters": [
            dict(source_id="s", parameter=label, specification=spec, quote=quote, quantity="length",
                 observation=dict(kind="geometry", subject="座板", reading=label))
            for label, spec, quote in [("长度", "80", "座板长度 80"), ("两侧边界", "Y=±4 mm", "两侧边界 Y=±4 mm")]
        ], "orders": [],
    })
    table = supported_requirements(draft, {"s": {"label": "sheet", "text": text}})
    assert [r["id"] for r in table["parameters"]] == ["P001", "P002"]
    assert all(r["comparison"]["tolerance"] == .05 for r in table["parameters"])
    assert all("id" not in c and "rule" not in c for c in table["conditions"])
    legacy = measurement_table({"parameters": [
        dict(parameter="长度验收偏差", specification="±0.05 mm"),
        dict(parameter="任意比较依据", specification="0.3", criteria=True),
        dict(parameter="平面度", specification="0.02 mm"),
    ]})
    assert [r["parameter"] for r in legacy["parameters"]] == ["平面度"]


def fixture(coords=(50, -50)):
    jobs = {"shaft": dict(filename="Shaft.sldprt", instance_groups=["轴", "A", "B"])}
    members = [dict(name=f"Shaft-{i}", file_path="Shaft.sldprt", part="shaft", configuration="std",
                    suppressed=False, dirty=False, transform=[1,0,0,0,1,0,0,0,1,0,y/1000,0,1,0,0,0])
               for i, y in enumerate(coords)]
    models = {"1": dict(part="shaft", configuration="std"),
              "2": dict(model="2", document="Machine.sldasm", snapshot="v1", instances=members)}
    return models, jobs


def checks():
    return measurement_table({"parameters": [
        dict(target=key, group="轴", parameter=role + prop, frame="assembly", axis=axis, specification=spec)
        for key, role, y in [("A", "前轴", "-50 mm"), ("B", "后轴", "50 mm")]
        for prop, axis, spec in [("实例数", None, "1"), ("原点 Y", "Y", y)]
    ]})["parameters"]


def test_single_binding_for_count_and_origins_independent_of_tree_order():
    rows = checks()
    models, jobs = fixture()
    index = OccurrenceIndex(models, jobs, "Y 从前轴指向后轴。", rows)
    for i, row in enumerate(rows):
        check = check_component_origin if i % 2 else check_component_group
        result = check(row, models, jobs, index=index)
        assert result["passed"] is True
        assert result["evidence"][0]["instance"] == ("Shaft-1" if i < 2 else "Shaft-0")
    for basis in ["", "Y 从前轴指向后轴。Y 从后轴指向前轴。"]:
        index = OccurrenceIndex(models, jobs, basis, rows)
        assert check_component_group(rows[0], models, jobs, index=index)["passed"] is None
    jobs["shaft"]["instance_groups"] = ["前轴", "后轴"]
    older = dict(rows[0], target="Shaft", group="前轴")
    assert check_component_group(older, models, jobs)["passed"] is None
    jobs["shaft"]["instance_groups"] = ["轴", "A", "B"]
    models, jobs = fixture((0, 0))
    assert check_component_origin(rows[1], models, jobs, "Y 从前轴指向后轴。")["passed"] is None


def test_structured_order_of_three_and_real_mismatch():
    models, jobs = fixture((45, -20, 3))
    row = dict(target="Shaft", parameter="滑动件位置", axis="Y", specification="45 mm", frame="assembly",
               observation=dict(kind="component_origin", subject="滑动件", reading="位置", occurrence="乙"),
               orders=[dict(part="Shaft", axis="Y", labels=["甲","乙","丙"], quote="沿 Y 正向依次为甲、乙、丙")])
    item, = measurement_table({"parameters": [row]})["parameters"]
    result = check_component_origin(item, models, jobs)
    assert result["actual"] == 3 and result["passed"] is False


def test_agent_acceptance_counts_as_passed_and_preserves_original_evidence():
    models, jobs = fixture()
    rows = checks()
    index = OccurrenceIndex(models, jobs, "Y 从前轴指向后轴。", rows)
    report = [dict(rows[0], status="failed", passed=False, actual=2, unit="count", evidence=[{"id": "group"}]),
              dict(rows[1], status="missing", passed=None, reasonCode="assembly_scope", detail="缺少绑定")]
    reply = {"reviews": [
        dict(requirement="P001", action="accept", reason="原计数为整组，前轴只有 Shaft-1 一个。"),
        dict(requirement="P002", action="accept", reason="按 Y 方向确认前轴为 Shaft-1，原点为 −50 mm。"),
    ]}
    with patch("solidworks_requirement_acceptance.run_react", AsyncMock(return_value=json.dumps(reply))):
        asyncio.run(review_exceptions(report, models, (), None, None, occurrences=index))
    trace = describe_checks(report)
    for row, review, record in zip(report, reply["reviews"], trace):
        assert row["passed"] is True and row["status"] == "passed"
        assert record["agentReview"] == review["reason"] and record["reviewCorrection"]["action"] == "accept"
        assert "nextStep" not in row["inspection"] and "detail" not in row and "reasonCode" not in row
    assert report[0]["actual"] == 2 and report[0]["evidence"] == [{"id": "group"}]
    assert trace[0]["reviewCorrection"]["before"]["passed"] is False
    assert trace[1]["reviewCorrection"]["before"]["detail"] == "缺少绑定" and "actual" not in report[1]
    result = {"requirementAcceptance": report, "modelChecks": [{"tool": "verify_model", "result": {"verdict": "pass"}}]}
    assert acceptance_summary({}, result)["status"] == "passed"


def test_accept_requires_a_reason_and_cannot_supply_a_replacement_reading():
    report = [dict(id=key, status="missing", passed=None) for key in ("A", "B", "C")]
    reply = {"reviews": [dict(requirement="A", action="accept", reason="  "),
                         dict(requirement="B", action="accept", reason="合格", actual=40),
                         dict(requirement="C", action="accept", reason="实测与原文一致。")]}
    with patch("solidworks_requirement_acceptance.run_react", AsyncMock(return_value=json.dumps(reply))):
        asyncio.run(review_exceptions(report, {}, (), None, None))
    assert all(r["status"] == "missing" and r["reviewError"] and "actual" not in r for r in report[:2])
    assert report[2]["passed"] is True


def test_review_rebinds_from_a_verbatim_direction_without_changing_the_target():
    models, jobs = fixture()
    rows = checks()
    basis = "沿 Y 正向依次为前轴、后轴"
    index = OccurrenceIndex(models, jobs, basis, rows)
    for quote, expected in [(basis, True), ("沿 Y 正向依次为后轴、前轴", False)]:
        report = [dict(rows[0], status="failed", passed=False, actual=2, unit="count"),
                  dict(rows[1], status="missing", passed=None, reasonCode="assembly_scope")]
        reply = {"reviews": [dict(requirement="P001", reason="复核代号", action="rebind",
                                  order=dict(part="Shaft", axis="Y", labels=["前轴","后轴"], quote=quote))]}
        with patch("solidworks_requirement_acceptance.run_react", AsyncMock(return_value=json.dumps(reply))):
            asyncio.run(review_exceptions(report, models, (), None, None, occurrences=index))
        assert report[0]["passed"] is expected
        if expected:
            assert report[0]["actual"] == 1 and report[0]["reviewCorrection"]["before"]["actual"] == 2
            assert report[1]["actual"] == -50
        else:
            assert report[0]["actual"] == 2 and report[0]["reviewError"]
