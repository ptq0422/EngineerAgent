import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from solidworks_mcp.adapters.solidworks import sketch


def segment(start, end, *, construction=False):
    return SimpleNamespace(
        ConstructionGeometry=construction,
        GetStartPoint2=lambda: SimpleNamespace(X=start[0], Y=start[1], Z=start[2], handle=object()),
        GetEndPoint2=lambda: SimpleNamespace(X=end[0], Y=end[1], Z=end[2], handle=object()),
        Select4=MagicMock(return_value=True),
    )


class RectangleRecoveryTests(unittest.TestCase):
    def test_rectangle_does_not_retry_after_native_rpc_failure(self):
        fault = RuntimeError("COM error in add_rectangle: (-2147023170, RPC failed)")
        manager = SimpleNamespace(CreateCornerRectangle=MagicMock(side_effect=fault),
                                  Create3PointCornerRectangle=MagicMock(), CreateLine=MagicMock())
        adapter = SimpleNamespace(currentSketchManager=manager,
                                  _register_sketch_entity=MagicMock(),
                                  _handle_com_operation=lambda _, operation: operation())
        with self.assertRaises(RuntimeError) as caught:
            sketch._add_rectangle_impl(adapter, -13, -13, 13, 13)
        self.assertIs(fault, caught.exception)
        manager.CreateCornerRectangle.assert_called_once_with(-.013, -.013, 0, .013, .013, 0)
        manager.Create3PointCornerRectangle.assert_not_called()
        manager.CreateLine.assert_not_called()
        adapter._register_sketch_entity.assert_not_called()

    def test_native_square_is_deleted_and_replaced_with_requested_rectangle(self):
        for from_center, native_retry in product((False, True), repeat=2):
            with self.subTest(from_center=from_center, native_retry=native_retry):
                square = [
                    segment((0, 0, 0), (0.04, 0, 0)),
                    segment((0.04, 0, 0), (0.04, 0.04, 0)),
                    segment((0.04, 0.04, 0), (0, 0.04, 0)),
                    segment((0, 0.04, 0), (0, 0, 0)),
                ]
                model = SimpleNamespace(
                    ClearSelection2=MagicMock(),
                    Extension=SimpleNamespace(DeleteSelection2=MagicMock(return_value=True)),
                )
                manager = SimpleNamespace(
                    AddToDB=False,
                    ActiveSketch=SimpleNamespace(RelationManager=SimpleNamespace(AddRelation=MagicMock(return_value=True))),
                    CreateCornerRectangle=MagicMock(return_value=square),
                    CreateCenterRectangle=MagicMock(return_value=square),
                    CreateLine=MagicMock(side_effect=lambda *coords: segment(coords[:3], coords[3:])),
                    CreateCenterLine=MagicMock(side_effect=lambda *coords: segment(coords[:3], coords[3:], construction=True)),
                )
                if native_retry:
                    corners = [(0, 0, 0), (0.05, 0, 0), (0.05, 0.04, 0), (0, 0.04, 0)]
                    rectangle = [segment(a, b) for a, b in zip(corners, corners[1:] + corners[:1])]
                    if from_center:
                        rectangle.extend(segment(corners[i], corners[i + 2], construction=True) for i in range(2))
                    native = MagicMock(return_value=rectangle)
                    name = "Create3PointCenterRectangle" if from_center else "Create3PointCornerRectangle"
                    setattr(manager, name, native)
                adapter = SimpleNamespace(
                    currentModel=model,
                    currentSketchManager=manager,
                    _register_sketch_entity=MagicMock(return_value="Rectangle_1"),
                    _sketch_entity_centers={},
                    _handle_com_operation=lambda _, operation: operation(),
                )
                x1, y1 = (25, 20) if from_center else (0, 0)
                with (patch.object(sketch, "_flag_members"),
                      patch.object(sketch, "_select_data", return_value=None),
                      patch.object(sketch, "dispatch_array", side_effect=tuple),
                      patch.object(sketch, "selection_count", return_value=4)):
                    self.assertEqual("Rectangle_1", sketch._add_rectangle_impl(adapter, x1, y1, 50, 40, from_center))

                model.Extension.DeleteSelection2.assert_called_once_with(0)
                for edge in square:
                    edge.Select4.assert_called_once_with(True, None)
                if native_retry:
                    native.assert_called_once()
                self.assertEqual(0 if native_retry else 4, manager.CreateLine.call_count)
                self.assertEqual(2 if from_center and not native_retry else 0, manager.CreateCenterLine.call_count)
                self.assertEqual(0 if native_retry else 8 + 4 * from_center,
                                 manager.ActiveSketch.RelationManager.AddRelation.call_count)
                self.assertEqual((25, 20), adapter._sketch_entity_centers["Rectangle_1"])
                self.assertFalse(manager.AddToDB)
                self.assertEqual(4 + 2 * from_center, len(adapter._register_sketch_entity.call_args.args[1]))
