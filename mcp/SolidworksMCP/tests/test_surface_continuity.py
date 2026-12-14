import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from solidworks_mcp.adapters.solidworks import surfaces
from solidworks_mcp.adapters.solidworks.surfaces import SolidWorksSurfacesMixin, seam_errors
from solidworks_mcp.adapters.topology_rules import SurfaceSample


class SurfaceContinuityTests(unittest.TestCase):
    def test_null_netblend_return_requires_a_new_verified_sheet(self):
        adapter = SolidWorksSurfacesMixin()
        adapter.swApp = SimpleNamespace(CommandInProgress=False)
        adapter._attempt = lambda fn, default: fn()
        adapter._get_attr_or_call = lambda obj, name: getattr(obj, name)()
        model = MagicMock()
        model.SelectionManager.GetSelectedObjectCount2.return_value = 2
        model.FeatureManager.InsertNetBlend2.return_value = None
        model.FeatureByName.side_effect = lambda name: SimpleNamespace(
            Name=name, GetTypeName2=lambda: "NetBlend" if name == "sheet" else "ProfileFeature",
            GetErrorCode2=lambda warning: 0,
        )
        curves = [{"sketch": name, "point_mm": [x, 0, 0]} for x, name in enumerate(("A", "B"))]
        with (patch.object(surfaces, "EntityRefs"), patch.object(surfaces, "_byref_bool"),
              patch.object(surfaces, "_null_callout"), patch.object(surfaces.sw, "flagged", lambda obj, _: obj)):
            adapter._surface_body_names = MagicMock(side_effect=[[], ["sheet"], ["sheet"], ["sheet"], ["sheet"]])
            result = adapter._boundary_surface(model, curves, [])
            self.assertEqual(["sheet"], result["created_bodies"])
            model.FeatureManager.InsertNetBlend2.assert_called_once()
            with self.assertRaisesRegex(RuntimeError, "Could not verify"):
                adapter._boundary_surface(model, curves, [])
            self.assertFalse(adapter.swApp.CommandInProgress)

    def test_principal_direction_order_and_face_orientation_do_not_change_result(self):
        origin = (0, 0, 0)
        x, y = (1, 0, 0), (0, 1, 0)
        first = SurfaceSample(origin, (0, 0, 1), (x, y), (0.01, 0.02))
        second = SurfaceSample(origin, (0, 0, -1), (y, x), (-0.02, -0.01))
        self.assertEqual((0.0, 0.0, 0.0), seam_errors(first, second))
        changed = SurfaceSample(origin, (0, 0, 1), (x, y), (0.01, 0.05))
        self.assertAlmostEqual(0.03, seam_errors(first, changed)[2])
