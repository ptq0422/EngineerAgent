"""组件元数据与锚点换算的离线测试（不需要 AutoCAD）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autocad_mcp.components import _placed_port, _ports, _sidecar, _unit_name  # noqa: E402

CASES = [
    ((0, 0, 0), 0, 1, [0, 0, 0]),
    ((10, 20, 0), 0, 1, [10, 20, 0]),
    ((0, 0, 0), 1.5707963267948966, 1, [0, 0, 0]),
    ((100, 0, 0), 1.5707963267948966, 1, [0, 100, 0]),
    ((100, 0, 0), 1.5707963267948966, 2, [0, 200, 0]),
    ((100, 0, 0), 3.141592653589793, 1, [-100, 0, 0]),
    ((60, 0, 0), 0, 1, [60, 0, 0]),
]


def main():
    for port, angle, scale, expected in CASES:
        got = _placed_port(port, (0.0, 0.0, 0.0), angle, scale)
        assert got == expected, (port, angle, scale, got, expected)
    multi = _ports({"inlet": [-60, 0], "outlet": [60, 0]}, (1000.0, 500.0, 0.0), 0, 1)
    assert multi == {"inlet": [940.0, 500.0, 0.0], "outlet": [1060.0, 500.0, 0.0]}, multi
    rotated = _ports({"outlet": [60, 0]}, (0.0, 0.0, 0.0), 1.5707963267948966, 1)
    assert rotated == {"outlet": [0.0, 60.0, 0.0]}, rotated
    assert _unit_name(4) == "mm" and _unit_name(1) == "inch"

    sample = Path(__file__).with_name("sample.components.json")
    sample.write_text(
        '{"GATE_VALVE_50": {"name": "闸阀", "spec": "DN50", "category": "管件",'
        ' "ports": {"inlet": [-60, 0], "outlet": [60, 0]}}}', encoding="utf-8")
    try:
        data = _sidecar(sample)
        assert data["GATE_VALVE_50"]["ports"]["inlet"] == [-60, 0]
        sample.write_text('{"X": {"ports": {"a": "bad"}}}', encoding="utf-8")
        try:
            _sidecar(sample)
        except ValueError as error:
            assert "ports" in str(error)
        else:
            raise AssertionError("非法 ports 未被拒绝")
    finally:
        sample.unlink(missing_ok=True)

    print("离线用例全部通过：坐标换算 7 项、多锚点 2 项、单位 2 项、元数据校验 2 项。")


if __name__ == "__main__":
    main()
