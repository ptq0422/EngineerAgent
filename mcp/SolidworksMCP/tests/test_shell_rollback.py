import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks.part_features import SolidWorksPartFeaturesMixin


def feature(name, kind, identifier):
    return SimpleNamespace(
        Name=name, GetTypeName2=lambda: kind, GetID=lambda: identifier, Select2=Mock(return_value=True)
    )


class ShellRollbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.loft = feature("放样1", "Blend", 7)
        self.existing_shell = feature("Shell1", "Shell", 8)
        self.new_shell = feature("Shell2", "Shell", 9)
        self.features = [self.loft, self.existing_shell]
        self.model = SimpleNamespace(
            FeatureManager=SimpleNamespace(GetFeatures=lambda _: tuple(self.features)),
            ClearSelection2=Mock(),
            InsertFeatureShell=Mock(),
            SelectionManager=SimpleNamespace(GetSelectedObjectCount2=lambda _: 1),
            Extension=SimpleNamespace(DeleteSelection2=Mock(side_effect=self.delete_selection)),
        )
        self.adapter = SolidWorksPartFeaturesMixin()
        self.adapter.currentModel = self.model
        self.adapter._volume = AsyncMock(return_value=19839.3)
        self.adapter._handle_com_operation = self.handle_com_operation
        self.adapter._attempt = lambda call, default=None: call()
        self.adapter._get_attr_or_call = getattr
        self.adapter._rebuild_issues = Mock(return_value=[])
        self.adapter.delete_feature = AsyncMock()

    def handle_com_operation(self, _, run):
        try:
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=run())
        except RuntimeError as exc:
            return AdapterResult(status=AdapterResultStatus.ERROR, error=str(exc))

    def delete_selection(self, _):
        self.features.remove(self.new_shell)
        return True

    async def test_native_no_op_preserves_upstream_features(self):
        self.features = [self.loft]
        result = await self.adapter.create_shell(2, [])

        self.assertIn("did not add a Shell feature", result.error)
        self.assertEqual([self.loft], self.features)
        self.model.Extension.DeleteSelection2.assert_not_called()
        self.adapter.delete_feature.assert_not_awaited()

    async def test_no_change_rolls_back_only_the_inserted_shell(self):
        self.model.InsertFeatureShell.side_effect = lambda *_: self.features.append(self.new_shell)
        result = await self.adapter.create_shell(2, [])

        self.assertIn("Rollback removed feature Shell2", result.error)
        self.assertEqual([self.loft, self.existing_shell], self.features)
        self.loft.Select2.assert_not_called()
        self.existing_shell.Select2.assert_not_called()
        self.new_shell.Select2.assert_called_once_with(False, 0)
        self.model.Extension.DeleteSelection2.assert_called_once_with(0)
        self.adapter.delete_feature.assert_not_awaited()

    async def test_reports_when_rollback_cannot_confirm_removal(self):
        self.model.InsertFeatureShell.side_effect = lambda *_: self.features.append(self.new_shell)
        self.model.Extension.DeleteSelection2.side_effect = lambda _: False
        result = await self.adapter.create_shell(2, [])

        self.assertIn("Rollback could not confirm removal of feature Shell2", result.error)
        self.assertEqual([self.loft, self.existing_shell, self.new_shell], self.features)

    async def test_success_reports_new_shell_and_preserves_it(self):
        self.model.InsertFeatureShell.side_effect = lambda *_: self.features.append(self.new_shell)
        self.adapter._volume.side_effect = [19839.3, 9482.0]
        result = await self.adapter.create_shell(2, [])

        self.assertTrue(result.is_success, result.error)
        self.assertEqual("Shell2", result.data["name"])
        self.assertEqual([self.loft, self.existing_shell, self.new_shell], self.features)
        self.model.Extension.DeleteSelection2.assert_not_called()

    async def test_missing_rib_preserves_the_original_sketch(self):
        sketch = feature("Sketch1", "ProfileFeature", 10)
        self.features.append(sketch)
        self.model.FeatureManager.InsertRib = Mock()
        with patch("solidworks_mcp.adapters.solidworks.part_features._select_named_feature", return_value=True):
            result = await self.adapter.create_rib("Sketch1", 2)

        self.assertIn("did not add a Rib feature", result.error)
        self.assertIn(sketch, self.features)
        self.model.Extension.DeleteSelection2.assert_not_called()
