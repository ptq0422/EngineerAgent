import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import features


class SketchRenameTests(unittest.TestCase):
    def test_renamed_sketch_keeps_centerline_id_for_revolve(self):
        feature = SimpleNamespace(Name="草图1")
        centerline = SimpleNamespace(GetName=lambda: "Line3")
        segments = {"Centerline_1": centerline}
        select = Mock(return_value=True)
        model = SimpleNamespace(
            FeatureByName=lambda name: feature if feature.Name == name else None,
            EditRebuild3=Mock(),
            Extension=SimpleNamespace(SelectByID2=select),
        )
        adapter = SimpleNamespace(
            currentModel=model,
            _last_sketch_name=feature.Name,
            _closed_sketch=(feature.Name, segments),
            _attempt=lambda callback, default=None: callback(),
            _attempt_with_error=lambda callback: (callback(), None),
            _get_attr_or_call=getattr,
            _handle_com_operation=lambda name, callback: SimpleNamespace(data=callback()),
        )

        result = features._rename_feature_impl(adapter, "草图1", "Thumbstick_Revolution_Profile")

        self.assertTrue(result.data["renamed"])
        self.assertEqual("Thumbstick_Revolution_Profile", adapter._last_sketch_name)
        self.assertIs(segments, adapter._closed_sketch[1])
        with patch.object(features.sw_type_info, "flagged", return_value=centerline), patch.object(features, "_null_callout"):
            self.assertTrue(features._select_sketch_axis(adapter, "Centerline_1", result.data["new_name"]))
        self.assertEqual(("Line3@Thumbstick_Revolution_Profile", "EXTSKETCHSEGMENT"), select.call_args.args[:2])
