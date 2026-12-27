"""In-memory modeling session tests, without a running SolidWorks installation."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from solidworks_mcp.adapters.modeling_scope import modeling_batch, profile_before
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.body_rules import BodyState
from solidworks_mcp.tools.batches import Batch
from solidworks_mcp.tools.modeling import _profile_before, _profile_after


class Probe(PyWin32Adapter):
    def __init__(self):
        self._com_thread_id = None
        self.currentModel = None
        self.config = NS(Name="Default")
        self.swApp = NS(ActiveDoc=self.document(), CommandInProgress=False)
        self.reads = 0

    def document(self):
        return NS(GetType=1, GetUpdateStamp=1, GetTitle="Block",
                  ConfigurationManager=NS(ActiveConfiguration=self.config), _oleobj_=object())

    def _measure_bodies(self, **kwargs):
        self.reads += 1
        return [(BodyState("Base", 10, (0, 0, 0), (1, 2, 5)), object())]

    def update_metrics(self, *args):
        pass

    def refresh_point_marks(self):
        pass


class ModelingTests(IsolatedAsyncioTestCase):
    @patch("solidworks_mcp.adapters.pywin32_adapter.time.sleep")
    @patch("solidworks_mcp.adapters.solidworks.bodies._extreme_point_box", return_value={"size": [1, 2, 5]})
    async def test_snapshot_expiry_and_shared_geometry(self, box, sleep):
        adapter = Probe()
        first = (await adapter.list_bodies()).data
        token = first["snapshot_id"]
        self.assertEqual(adapter._active_body_token(adapter.swApp.ActiveDoc), token)
        first["bodies"].clear()
        self.assertEqual(len((await adapter.list_bodies()).data["bodies"]), 1)
        self.assertEqual(adapter.reads, 1)
        for event in ("modify", "configuration", "switch", "error", "unknown", "unknown"):
            if event == "modify":
                adapter.swApp.ActiveDoc.GetUpdateStamp += 1
            elif event == "configuration":
                adapter.config.Name = "Other"
            elif event == "switch":
                adapter.swApp.ActiveDoc = adapter.document()
            elif event == "error":
                adapter._handle_com_operation("get_model_info", lambda: 1 / 0)
            else:
                adapter.swApp.ActiveDoc.GetUpdateStamp = None
            self.assertIsNone(adapter._active_body_token(adapter.swApp.ActiveDoc))
            await adapter.list_bodies()
        self.assertEqual(adapter.reads, 7)
        self.assertEqual(box.call_count, 7)

    @patch("solidworks_mcp.adapters.pywin32_adapter.time.sleep")
    @patch("solidworks_mcp.adapters.solidworks.bodies._extreme_point_box", return_value={"size": [1, 2, 5]})
    async def test_two_profiles_one_new_read_each(self, box, sleep):
        adapter = Probe()
        await adapter.list_bodies()
        for i in (1, 2):
            with modeling_batch():
                report = (await adapter.list_bodies()).data
                token = profile_before.set(report["geometry_summary"])
                try:
                    self.assertEqual((await _profile_before(adapter)).data["volume_mm3"], 10)
                    adapter._handle_com_operation("create_cut_extrude", lambda: None)
                    summary, after = await _profile_after(adapter)
                    self.assertEqual(summary.data["volume_mm3"], after["total_volume_mm3"])
                    self.assertEqual(adapter.reads, i + 1)
                finally:
                    profile_before.reset(token)
            self.assertFalse(adapter.swApp.CommandInProgress)

    @patch("solidworks_mcp.adapters.pywin32_adapter.time.sleep")
    async def test_batch_command_restored_on_failure_and_no_entity_pauses(self, sleep):
        adapter = Probe()
        states = []

        async def draw(input_data):
            adapter._handle_com_operation("add_line", lambda: states.append(adapter.swApp.CommandInProgress))
            return {"status": "success"}

        with self.assertRaises(ValueError):
            with modeling_batch():
                await Batch({"add_line": draw}).draw([("add_line", {}, None)] * 4)
                self.assertTrue(adapter.swApp.CommandInProgress)
                raise ValueError("stop")
        self.assertEqual(states, [True] * 4)
        self.assertFalse(adapter.swApp.CommandInProgress)
        sleep.assert_not_called()
        with patch.dict("os.environ", {"SOLIDWORKS_MCP_COM_SETTLE_SECONDS": "0.05"}):
            adapter._handle_com_operation("create_extrusion", lambda: states.append(adapter.swApp.CommandInProgress))
        sleep.assert_called_once_with(.05)
        self.assertTrue(states[-1])
        self.assertFalse(adapter.swApp.CommandInProgress)
