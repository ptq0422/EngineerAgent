import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cad_modify_workflow import modify_cad_workflow


class CadModifyWorkflowTests(unittest.IsolatedAsyncioTestCase):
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
