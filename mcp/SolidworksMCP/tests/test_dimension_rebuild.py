import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.adapters.solidworks import io, rebuild_inspector


class DimensionRebuildTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_dimension_change_restores_previous_value_and_rebuilds(self):
        dimension = SimpleNamespace(SystemValue=0.05)
        model = SimpleNamespace(
            Parameter=Mock(return_value=dimension),
            EditRebuild3=Mock(side_effect=[False, True]),
            ForceRebuild3=Mock(return_value=False),
        )
        adapter = SimpleNamespace(
            currentModel=model,
            _adapter=lambda _: adapter,
            _attempt=lambda action, default=None: action(),
            _handle_com_operation=lambda _, action: action(),
        )
        with (patch.object(io, "configuration_scope", return_value=(io.THIS_CONFIGURATION, [], None)),
              patch.object(rebuild_inspector, "collect_rebuild_issues", return_value=[])):
            with self.assertRaisesRegex(RuntimeError, "previous dimension and model rebuild were restored"):
                await io.SolidWorksIOMixin.set_dimension(adapter, "D1@Sketch1", 20)

        self.assertEqual(0.05, dimension.SystemValue)
        self.assertEqual(2, model.EditRebuild3.call_count)
        model.ForceRebuild3.assert_called_once_with(False)

    async def test_successful_full_rebuild_keeps_requested_dimension(self):
        dimension = SimpleNamespace(SystemValue=0.05)
        model = SimpleNamespace(
            Parameter=Mock(return_value=dimension),
            EditRebuild3=Mock(return_value=False),
            ForceRebuild3=Mock(return_value=True),
        )
        adapter = SimpleNamespace(
            currentModel=model,
            _adapter=lambda _: adapter,
            _attempt=lambda action, default=None: action(),
            _handle_com_operation=lambda _, action: action(),
        )
        with patch.object(io, "configuration_scope", return_value=(io.THIS_CONFIGURATION, [], None)):
            result = await io.SolidWorksIOMixin.set_dimension(adapter, "D1@Sketch1", 54)

        self.assertEqual(54, result["new_value"])
        self.assertAlmostEqual(0.054, dimension.SystemValue)
        model.ForceRebuild3.assert_called_once_with(False)

    async def test_batch_checks_each_target_and_restores_distinct_values(self):
        for mode in ("success", "inactive_rebuild_failed", "partial_write"):
            with self.subTest(mode=mode):
                current = "Baseline"
                values = {"Baseline": 0.05, "WithHole": 0.06}
                rebuilt = []

                class Dimension:
                    @property
                    def SystemValue(self):
                        return values[current]

                    def SetSystemValue3(self, value, scope, names):
                        if scope == 2 and mode == "partial_write":
                            values["Baseline"] = value
                            return 1
                        for name in names:
                            values[name] = value
                        return 0

                def activate(name):
                    nonlocal current
                    current = name
                    return True

                def rebuild():
                    rebuilt.append((current, values[current]))
                    return mode != "inactive_rebuild_failed" or current != "WithHole" or values[current] != 0.02

                def attempt(action, default=None):
                    # The adapter probes both property and method forms of the active configuration.
                    try:
                        return action()
                    except AttributeError:
                        return default

                model = SimpleNamespace(
                    Parameter=lambda _: Dimension(),
                    GetActiveConfiguration=lambda: SimpleNamespace(Name=current),
                    GetConfigurationNames=lambda: tuple(values),
                    ShowConfiguration2=activate,
                    EditRebuild3=rebuild,
                    ForceRebuild3=lambda _: rebuild(),
                )
                adapter = SimpleNamespace(
                    currentModel=model,
                    _adapter=lambda _: adapter,
                    _attempt=attempt,
                    _handle_com_operation=lambda _, action: action(),
                )
                with (patch.object(io, "string_array", side_effect=tuple),
                      patch.object(io, "configuration_scope", return_value=(2, list(values), list(values))),
                      patch.object(rebuild_inspector, "collect_rebuild_issues", return_value=[])):
                    if mode == "success":
                        result = await io.SolidWorksIOMixin.set_dimension(adapter, "D1@Sketch1", 20, "all")
                        self.assertEqual({"Baseline": 50.0, "WithHole": 60.0}, result["old_values_by_configuration"])
                        self.assertEqual([("Baseline", 0.02), ("WithHole", 0.02)], rebuilt)
                    else:
                        message = "Configuration 'WithHole'" if mode == "inactive_rebuild_failed" else "SetSystemValue3 refused"
                        with self.assertRaisesRegex(RuntimeError, message + ".*restored in all"):
                            await io.SolidWorksIOMixin.set_dimension(adapter, "D1@Sketch1", 20, "all")
                        self.assertEqual({"Baseline": 0.05, "WithHole": 0.06}, values)
                        self.assertEqual([("Baseline", 0.05), ("WithHole", 0.06)], rebuilt[-2:])
                self.assertEqual("Baseline", current)
