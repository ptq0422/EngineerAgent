"""组件元数据与锚点换算的离线测试（不需要 AutoCAD）。"""
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autocad_mcp.components import _placed_port, _ports, _sidecar, _unit_name  # noqa: E402
from autocad_mcp import components  # noqa: E402


class ComponentCatalogTests(unittest.TestCase):
    def test_pagination_counts_names_across_pages(self):
        rows = [{"component_id": str(index), "name": "接地" if index in (0, 26) else f"组件 {index}",
                 "source_ref": f"fixtures/{index}.dwg", "library": "components"} for index in range(304)]
        first = components._page(rows, [], 0, 25, preserve=True)
        second = components._page(rows, [], first["next_offset"], 25, preserve=True)
        last = components._page(rows, [], 300, 25, preserve=True)
        self.assertEqual((304, 25, 2), (first["total"], first["page_size"], first["components"][0]["same_name_count"]))
        self.assertEqual(25, second["offset"])
        self.assertEqual(2, second["components"][1]["same_name_count"])
        self.assertEqual("fixtures/26.dwg", second["components"][1]["source_ref"])
        self.assertEqual(4, len(last["components"]))
        self.assertIsNone(last["next_offset"])

    def test_filtered_and_combined_catalogs_keep_the_same_source_identity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            builtin, custom, project = [root / name for name in ("builtin", "user", "project")]
            for folder in (builtin, custom, project):
                folder.mkdir()
                (folder / "valve.dwg").touch()
            nested = project / "subfolder"
            nested.mkdir()
            (nested / "excluded.dwg").touch()
            with patch.dict(os.environ, {"AUTOCAD_MCP_COMPONENTS_DIR": str(builtin),
                    "AUTOCAD_MCP_BLOCK_DIRS": os.pathsep.join(map(str, (builtin, custom))),
                    "AUTOCAD_MCP_PROJECT_COMPONENT_DIR": str(project)}):
                sources, warnings = components._libraries()
                self.assertEqual([], warnings)
                self.assertEqual({"components", "custom", "project"}, {source.kind for source in sources})
                for source in sources:
                    self.assertEqual([source], components._libraries(source.kind)[0])
                    self.assertEqual("valve.dwg", source.relative_path)
                self.assertEqual(3, components.component_validate(catalog=True)["dwg_count"])
                self.assertEqual(1, components.component_validate(library="custom", catalog=True)["dwg_count"])
                ids = [components._component_id(source.identity, "VALVE") for source in sources]
                self.assertEqual(3, len(set(ids)))
                self.assertEqual(100, components._relevance({"component_id": ids[0]}, ids[0]))

    def test_component_inspection_requires_metadata_to_name_an_insertable_block(self):
        with TemporaryDirectory() as directory:
            file = Path(directory).resolve() / "valve.dwg"
            file.touch()
            metadata = file.with_suffix(".components.json")
            metadata.write_text('{"missing": {"name": "wrong"}}', encoding="utf-8")
            block = SimpleNamespace(Name="VALVE", IsLayout=False, IsXRef=False, Count=1,
                                    Comments="", Units=4, Origin=[0, 0, 0])
            with patch.object(components.cad, "application"), \
                 patch.object(components, "_db", return_value=SimpleNamespace(Blocks=[block])):
                invalid = components.component_inspect_source.__wrapped__(str(file))
                self.assertFalse(invalid["valid"])
                self.assertIn("missing", invalid["error"])
                metadata.write_text('{"valve": {"name": "registered valve"}}', encoding="utf-8")
                ready = components.component_inspect_source.__wrapped__(str(file))
                self.assertEqual([{"name": "registered valve", "block_name": "VALVE", "unit": "mm"}], ready["blocks"])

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
            assert "接口 a" in str(error)
        else:
            raise AssertionError("非法 ports 未被拒绝")
    finally:
        sample.unlink(missing_ok=True)

    print("离线用例全部通过：坐标换算 7 项、多锚点 2 项、单位 2 项、元数据校验 2 项。")


if __name__ == "__main__":
    main()
