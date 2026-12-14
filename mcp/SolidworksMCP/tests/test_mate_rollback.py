import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io


class MateRollbackTests(unittest.TestCase):
    def test_deletes_only_the_single_new_mate(self):
        old, failed = Mock(), Mock()
        failed.Select2.return_value = True
        model = SimpleNamespace(ClearSelection2=Mock(), Extension=SimpleNamespace(DeleteSelection2=Mock(return_value=True)))
        before = {"Coincident1": old}

        with (patch.object(io, "_as_com", return_value=failed),
              patch.object(io, "selection_count", return_value=1),
              patch.object(io, "_assembly_mate_features", return_value=before)):
            self.assertTrue(io._remove_rejected_mate(object(), model, before, {**before, "Distance1": failed}))

        old.Select2.assert_not_called()
        failed.Select2.assert_called_once_with(False, 0)
        model.Extension.DeleteSelection2.assert_called_once_with(0)
        self.assertEqual(2, model.ClearSelection2.call_count)

    def test_leaves_tree_untouched_when_change_cannot_be_isolated(self):
        model = SimpleNamespace(ClearSelection2=Mock(), Extension=SimpleNamespace(DeleteSelection2=Mock()))
        before = {"Coincident1": object()}
        self.assertFalse(io._remove_rejected_mate(object(), model, before, {"Distance1": object()}))
        self.assertFalse(io._remove_rejected_mate(object(), model, before, {**before, "Distance1": object(), "Angle1": object()}))
        model.Extension.DeleteSelection2.assert_not_called()
