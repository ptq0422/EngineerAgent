"""组件库离线校验器测试，不需要 AutoCAD。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autocad_mcp.component_validation import validate_library  # noqa: E402
from autocad_mcp.components import _component_id, _destination_block_name  # noqa: E402


ROOT = Path(__file__).resolve().parents[1] / "components"


def main():
    identity = "管件/Pipe Fittings.dwg"
    component_id = _component_id(identity, "压力计")
    first_name = _destination_block_name(component_id)
    second_id = _component_id("液压气动/Hydraulic - Pneumatic.dwg", "压力计")
    second_name = _destination_block_name(second_id)
    assert component_id == _component_id(identity, "压力计")
    assert first_name != second_name
    assert first_name.startswith("ACM_")
    assert len(first_name) <= 32

    for metadata_path in ROOT.rglob("*.components.json"):
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        if "压力计" in data:
            relative = metadata_path.with_suffix("").with_suffix(".dwg").relative_to(ROOT).as_posix()
            assert _destination_block_name(_component_id(relative, "压力计"))

    report = validate_library(ROOT)
    assert report["valid"], report["errors"]
    assert report["dwg_count"] == 15, report
    assert report["sidecar_count"] == 15, report
    assert report["component_count"] == 304, report
    assert not any(issue["code"] == "orphan_sidecar" for issue in report["warnings"]), report
    assert any(issue["code"] == "duplicate_block_name" for issue in report["warnings"]), report
    assert any(issue["code"] == "missing_field" and "JSON 中声明的单位" in issue["message"]
               for issue in report["warnings"]), report

    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "broken.dwg").write_bytes(b"placeholder")
        (root / "broken.components.json").write_text(
            json.dumps({"BLOCK": {"ports": {"outlet": ["bad"]}}}, ensure_ascii=False),
            encoding="utf-8",
        )
        invalid = validate_library(root)
        assert not invalid["valid"], invalid
        assert any(issue["code"] == "port_point" for issue in invalid["errors"]), invalid

    print("组件库校验测试通过：项目库统计、缺失字段警告、重复块名和非法坐标。")


if __name__ == "__main__":
    main()
