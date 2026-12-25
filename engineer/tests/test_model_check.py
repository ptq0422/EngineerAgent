import asyncio
from unittest.mock import AsyncMock, patch

from engineering_tasks import digest
import solidworks_model_check as check


def test_grouped_dimensions_and_assembly_are_independent(tmp_path):
    part, assembly = tmp_path / "底板.sldprt", tmp_path / "夹具.sldasm"
    part.touch()
    assembly.touch()
    request = check.check_request([{"role": "user", "content": "底板 12×8×1.6 cm，装配共 2 件，行程 30 mm"}], [], "校核")
    data = {"part": [["底板", "外形尺寸", "12×8×1.6 cm", 1], ["底板", "质量", "9 kg", 1]],
            "assembly": [["", "实例总数", "2 件", 1]], "motion": [["", "行程", "30 mm", 1]]}
    raw = {"model_path": str(part), "geometry": {"bounding_box_mm": {"size": [120, 80, 15]}}}
    with (patch.object(check, "_ask_inspector", AsyncMock(return_value=data)) as extract,
          patch("solidworks_requirement_acceptance.inspect_saved_models", AsyncMock(return_value=[raw])),
          patch.object(check, "inspect_saved_models", AsyncMock(return_value=[{"geometry": {"component_count": 2}}]))):
        result = asyncio.run(check.run_model_check(request, [part, assembly], None, None))
    extract.assert_awaited_once()
    assert result["counts"] == {"passed": 1, "failed": 1, "missing": 1, "unsupported": 1}
    assert [c["status"] for c in result["rows"][0]["checks"]] == ["passed", "passed", "failed"]


def test_motion_uses_measured_span_and_rejects_changed_dependencies(tmp_path):
    part, assembly = tmp_path / "p.sldprt", tmp_path / "a.sldasm"
    part.touch()
    assembly.touch()
    snapshot = digest(assembly)
    frames = [{"actual": 2, "target": 0, "reached": True}, {"actual": 31, "target": 30, "reached": True}]
    evidence = {"parts": [{"id": "p", "path": str(part)}], "componentVersions": {"p": digest(part)},
                "nativePreview": {"snapshot": snapshot, "runs": [{"name": "滑台", "kind": "linear", "frames": frames,
                                                              "total": 2, "snapshot": snapshot}]}}
    request = check.check_request([{"role": "user", "content": "滑台行程 30 mm"}], [], "运动", motion_only=True)
    data = {"motion": [["滑台", "行程", "30 mm", 1]], "part": [["", "长度", "30 mm", 1]]}
    with patch.object(check, "_ask_inspector", AsyncMock(return_value=data)):
        row, = asyncio.run(check.run_model_check(request, [assembly], None, None, evidence=evidence))["rows"]
        assert row["status"] == "failed" and row["checks"][0]["actual"] == 29
        part.write_bytes(b"changed")
        row, = asyncio.run(check.run_model_check(request, [assembly], None, None, evidence=evidence))["rows"]
        assert row["status"] == "missing"


def test_hole_group_expands_without_model_or_planning_rules():
    rows = check.expand({"parameter": "安装孔", "target": "底板", "id": 1, "specification": "4×Φ8.5 通孔",
                         "capability": "part"}, [])
    assert [c["rule"]["op"] for c in rows] == ["count", "diameter", "through"]
    assert rows[1]["rule"]["instances"] == 4
