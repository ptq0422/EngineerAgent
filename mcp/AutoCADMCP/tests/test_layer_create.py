import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from autocad_mcp import activex as cad
from autocad_mcp.server import layer_create


class LayerCreateTests(unittest.TestCase):
    @patch.object(cad.pythoncom, "PumpWaitingMessages")
    @patch.object(cad.time, "sleep")
    def test_busy_property_write_does_not_recreate_layer(self, sleep, pump):
        layers = MagicMock()
        layer = layers.Add.return_value
        layer.Name = "outline"
        layer.TrueColor.ColorIndex = 3
        busy = cad.pywintypes.com_error(-2147418111, "rejected", None, None)
        with patch.object(cad, "ready_document", return_value=(None, SimpleNamespace(Layers=layers))), \
                patch.object(cad, "set_property", side_effect=[None, busy, None]) as write:
            result = layer_create.__wrapped__("outline", 3)
        self.assertEqual(result, {"name": "outline", "color_index": 3})
        layers.Add.assert_called_once_with("outline")
        layer.Delete.assert_not_called()
        self.assertEqual(write.call_count, 3)
        self.assertEqual(write.call_args_list[1], write.call_args_list[2])
        sleep.assert_called_once()
