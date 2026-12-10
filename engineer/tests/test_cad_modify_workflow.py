import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cad_modify_workflow import modify_cad_workflow
from agent_cad import DimensionWitnessesEdit, LineEndpointsEdit, PolylineVerticesEdit


class CadModifyWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def test_incomplete_geometry_or_misleading_override_requires_revision(self):
        dimension = {'type': 'AcDbRotatedDimension', 'witnesses': [[0, 0], [20, 0]], 'dimension_point': [20, 5],
                     'plane_z': 0, 'rotation_angle': 0, 'measurement': 20.0, 'text_override': '20'}
        edit = DimensionWitnessesEdit(handle='A', operation='dimension_witnesses', second=[30, 0])
        with self.assertRaisesRegex(HTTPException, '手填文字'):
            edit.tool_call(dimension)
        clear = edit.model_copy(update={'text_override': ''})
        self.assertEqual(30, clear.tool_call(dimension)[2]['measurement'])
        arc = {'type': 'AcDbPolyline', 'closed': False, 'vertices': [[0, 0], [20, 10]], 'bulges': [0.414]}
        polyline = PolylineVerticesEdit(handle='B', operation='polyline_vertices', changes=[{'index': 1, 'bulge': 0}])
        with self.assertRaisesRegex(HTTPException, '索引'):
            polyline.tool_call(arc)

    async def test_verified_copy_is_not_published_when_a_group_member_differs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.dwg'
            source.write_bytes(b'AC1032original')
            stage = root / 'transient'
            stage.mkdir()

            @asynccontextmanager
            async def copy(*_args):
                yield object(), {'path': str(stage / 'source-copy.dwg')}, stage, 'digest'

            async def execute(_name, data, *steps):
                for _, step in steps:
                    data = await step(data)
                return data

            async def tool(_client, name, /, **kwargs):
                if name == 'system_variable':
                    return {'value': 4}
                if name == 'entity_inspect':
                    return {'handle': 'A', 'type': 'AcDbLine', 'start': [0, 0, 0], 'end': [0, 30, 0]}
                if name == 'drawing_save':
                    Path(kwargs['new_path']).write_bytes(b'AC1032edited')
                    return {'path': kwargs['new_path']}
                return {}

            async def no_op(*_args):
                return []

            async def read(*_args):
                return {'A': {'start': [0, 0], 'end': [0, 30]}}

            edit = LineEndpointsEdit(handle='A', operation='line_endpoints', end=[0, 45])
            with patch('agent_workflows.cad_source_copy', copy), patch('agent_workflows.execute', execute), \
                    patch('agent_workflows.prepare_components', no_op), patch('agent_workflows.prepare_call_layers', no_op), \
                    patch('agent_workflows.prepare_text_style', no_op), patch('cad_modify_workflow.read_saved_geometry', read):
                with self.assertRaisesRegex(HTTPException, '未通过 DWG 几何回读'):
                    await modify_cad_workflow(None, tool, root, source, 'digest', [edit], [], {'mm': ('毫米', 4)}, artifact_id='result')
            self.assertFalse((root / 'cad' / 'result.dwg').exists())
            self.assertEqual(b'AC1032original', source.read_bytes())

    async def test_added_entity_reaches_validation_with_layer_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.dwg"
            source.write_bytes(b"AC1032source")
            staging = root / "staging"
            staging.mkdir()

            @asynccontextmanager
            async def source_copy(*args, **kwargs):
                yield object(), {"path": str(staging / "source-copy.dwg")}, staging, "digest"

            async def execute(_workflow_id, data, *steps):
                current = data
                for _, action in steps:
                    current = await action(current)
                return current

            async def tool(_client, operation, /, **kwargs):
                if operation == "system_variable":
                    return {"value": 4}
                if operation == "draw_line":
                    return {"handle": "L1"}
                if operation == "entity_inspect":
                    return {"handle": "L1"}
                if operation == "drawing_save":
                    Path(kwargs["new_path"]).write_bytes(b"AC1032saved")
                    return {"path": kwargs["new_path"]}
                return {}

            async def no_op(*args, **kwargs):
                return None

            async def no_layers(*args, **kwargs):
                return []

            additions = [("draw_line", {"start": [0, 0], "end": [0, 60]})]
            with patch("agent_workflows.execute", execute), \
                    patch("agent_workflows.cad_source_copy", source_copy), \
                    patch("agent_workflows.prepare_components", no_op), \
                    patch("agent_workflows.prepare_call_layers", no_layers), \
                    patch("agent_workflows.prepare_text_style", no_op):
                result = await modify_cad_workflow(
                    lambda name: None, tool, root, source, "digest", [], additions,
                    {"mm": ("毫米", 4)}, artifact_id="result",
                )

            self.assertEqual(1, result["added"])
            self.assertTrue((root / "cad" / "result.dwg").is_file())


if __name__ == "__main__":
    unittest.main()
