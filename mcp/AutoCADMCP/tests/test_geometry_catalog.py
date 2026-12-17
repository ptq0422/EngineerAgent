"""Entity catalog property extraction tests without a running AutoCAD session."""
from array import array
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autocad_mcp import geometry  # noqa: E402
from autocad_mcp.geometry import _inspect_info, _typed_entity  # noqa: E402
from autocad_mcp.server import layer_apply_drawing_linetype  # noqa: E402


class ModelSpace:
    ObjectID = 10


class Document:
    ModelSpace = ModelSpace()


class Entity:
    Handle = "7F"
    Layer = "0"
    OwnerID = 10

    def __init__(self, object_name, **properties):
        self.ObjectName = object_name
        for name, value in properties.items():
            setattr(self, name, value)

    def GetBoundingBox(self):
        return (40.0, 20.0, 0.0), (60.0, 40.0, 0.0)


class EntityCatalogTests(unittest.TestCase):
    def test_linear_slide_can_restore_actual_text_position_without_touching_witnesses(self):
        entity = Mock(Normal=(0, 0, 1), TextPosition=(10, 6, 0))
        with patch.object(geometry, "_doc"), patch.object(geometry, "_editable_entity", return_value=entity), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property", side_effect=setattr) as setter:
            move = geometry.linear_dimension_slide.__wrapped__
            undo = move("A3", [3, 0], "sample.dwg")
            self.assertEqual(tuple(entity.TextPosition), (13, 6, 0))
            move("A3", undo["reverse"], "sample.dwg")
            self.assertEqual(tuple(entity.TextPosition), (10, 6, 0))
            self.assertTrue(all(call.args[1] == "TextPosition" for call in setter.call_args_list))

    def test_wrapped_text_uses_native_mtext_with_explicit_paragraphs(self):
        entity = Mock(Handle="E4", ObjectName="AcDbMText", Layer="0")
        doc = Mock()
        doc.ModelSpace.AddMText.return_value = entity
        with patch.object(geometry, "_doc", return_value=doc), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property") as set_property:
            result = geometry.text_create.__wrapped__("first\nsecond", [10, 12], 5, width=80)
        self.assertEqual("E4", result["handle"])
        doc.ModelSpace.AddMText.assert_called_once_with((10, 12), 80, "first\\Psecond")
        set_property.assert_any_call(entity, "AttachmentPoint", 1)
        set_property.assert_any_call(entity, "Height", 5)

    def test_template_dimension_disables_inherited_tolerances_on_new_entity_only(self):
        doc = Mock()
        entity = doc.ModelSpace.AddDimRotated.return_value
        entity.Handle, entity.ToleranceDisplay = "D2", 1
        with patch.object(geometry, "_doc", return_value=doc), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property", side_effect=setattr):
            geometry.dimension_create.__wrapped__("rotated", [[0, 0], [16, 0], [8, 20]],
                                                  nominal_only=True, annotation_scale=1.2)
        self.assertEqual(0, entity.ToleranceDisplay)
        self.assertEqual(1.2, entity.ScaleFactor)
        self.assertEqual(2.5, entity.TextHeight)

    def test_diametric_dimension_sets_text_position_without_replacing_measurement(self):
        entity = Mock(Handle="D4", ObjectName="AcDbDiametricDimension", Layer="0")
        doc = Mock()
        doc.ModelSpace.AddDimDiametric.return_value = entity
        with patch.object(geometry, "_doc", return_value=doc), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property") as set_property:
            result = geometry.dimension_create.__wrapped__("diametric", [[10, 0], [28, 0]], text_position=[42, 16])
        self.assertEqual("D4", result["handle"])
        doc.ModelSpace.AddDimDiametric.assert_called_once_with((10, 0), (28, 0), 0)
        set_property.assert_called_once_with(entity, "TextPosition", (42, 16))
        entity.Update.assert_called_once()

    def test_projected_diameter_uses_prefix_and_native_measurement(self):
        doc = Mock()
        entity = doc.ModelSpace.AddDimRotated.return_value
        entity.Handle = "D2"
        with patch.object(geometry, "_doc", return_value=doc), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property") as setter:
            geometry.dimension_create.__wrapped__("rotated", [[0, 0], [16, 0], [8, 20]], diameter_prefix=True)
            setter.assert_called_once_with(entity, "TextPrefix", "%%c")
            with self.assertRaises(geometry.CadError):
                geometry.dimension_create.__wrapped__("radial", [[0, 0], [8, 0]], diameter_prefix=True)

    def test_outside_diameters_reuse_center_without_text_override(self):
        doc = Mock()
        entity = doc.ModelSpace.AddDimDiametric.return_value
        entity.Handle = "C1"
        with patch.object(geometry, "_doc", return_value=doc), \
             patch.object(geometry.cad, "point", side_effect=tuple), \
             patch.object(geometry.cad, "set_property") as setter:
            for mode, center in [("outside", 0), ("outside_shared_center", 2)]:
                setter.reset_mock()
                geometry.dimension_create.__wrapped__("diametric", [[10, 0], [-10, 0]], diameter_layout=mode)
                setter.assert_any_call(entity, "ForceLineInside", False)
                setter.assert_any_call(entity, "CenterType", center)
                self.assertEqual(setter.call_count, 2)
            with self.assertRaises(geometry.CadError):
                geometry.dimension_create.__wrapped__("radial", [[0, 0], [10, 0]], diameter_layout="outside")

    def test_polyline_stores_bulges_and_removes_a_partial_entity_on_failure(self):
        entity = Mock(Handle="A1", ObjectName="AcDbPolyline", Layer="0")
        doc = Mock()
        doc.ModelSpace.AddLightWeightPolyline.return_value = entity
        vertices = [[0, 0], [20, 0], [20, 20], [0, 20]]
        with patch.object(geometry, "_doc", return_value=doc), patch.object(geometry.cad, "set_property") as set_property:
            result = geometry.draw_polyline.__wrapped__(vertices, closed=True, bulges=[0, 0.5, 0, -0.5])
            self.assertEqual("A1", result["handle"])
            set_property.assert_called_once_with(entity, "Closed", True)
            self.assertEqual([((1, 0.5), {}), ((3, -0.5), {})], entity.SetBulge.call_args_list)

            entity.SetBulge.side_effect = RuntimeError("failed")
            with self.assertRaisesRegex(RuntimeError, "failed"):
                geometry.draw_polyline.__wrapped__(vertices, closed=True, bulges=[0, 0.5, 0, 0])
            entity.Delete.assert_called_once_with()

    def test_loads_and_assigns_the_center_pattern(self):
        layer = object()
        linetypes = Mock()
        collection = Mock()
        collection.Item.return_value = layer
        doc = Mock(Linetypes=linetypes, Layers=collection)
        doc.GetVariable.return_value = 2
        loaded_patterns = []
        linetypes.__iter__ = Mock(return_value=iter([]))
        linetypes.Load.side_effect = lambda name, path: loaded_patterns.append((name, Path(path).read_text(encoding="ascii")))
        with patch.object(geometry.cad, "ready_document", return_value=(None, doc)), \
                patch.object(geometry.cad, "set_property") as set_property:
            result = layer_apply_drawing_linetype.__wrapped__("CENTER", "CENTER", "stage")
        self.assertEqual([("EA_CENTER", "*EA_CENTER,CENTER line\nA,3,-0.75,1,-0.75\n")], loaded_patterns)
        set_property.assert_called_once_with(layer, "Linetype", "EA_CENTER")
        self.assertEqual({"linetype": "EA_CENTER", "pattern": [3, -0.75, 1, -0.75], "global_scale": 2}, result)

    def test_block_reference_requests_its_specific_com_interface(self):
        entity = Entity("AcDbBlockReference")
        calls = []

        class OleObject:
            def QueryInterface(self, interface):
                calls.append(interface)
                return "typed-interface"

        entity._oleobj_ = OleObject()
        class Module:
            IAcadBlockReference = lambda _, value: ("typed-block", value)

        with patch.object(geometry.cad.pywintypes, "IID", return_value="block-reference-iid"), \
                patch.object(geometry.gencache, "GetModuleForCLSID", return_value=Module()):
            self.assertEqual(("typed-block", "typed-interface"), _typed_entity(entity))
        self.assertEqual(["block-reference-iid"], calls)

    def test_circle_center_and_radius_are_normalized_and_present(self):
        entity = Entity("AcDbCircle", Center=array("d", [5, 6, 0]), Radius=2.5)
        result = _inspect_info(Document(), entity, {"阀门": 1})
        self.assertEqual([5, 6, 0], result["center"])
        self.assertEqual(2.5, result["radius"])
        self.assertEqual([], result["missing_fields"])

    def test_xy_circle_uses_exact_bounds_when_com_properties_are_unavailable(self):
        result = _inspect_info(Document(), Entity("AcDbCircle"))
        self.assertEqual([50.0, 30.0, 0.0], result["center"])
        self.assertEqual(10.0, result["radius"])
        self.assertEqual([], result["missing_fields"])

    def test_polyline_reports_unreadable_coordinates_and_length(self):
        result = _inspect_info(Document(), Entity("AcDbPolyline"))
        self.assertEqual(["coordinates", "length"], result["missing_fields"])
        self.assertEqual(["coordinates", "length"], result["unavailable_fields"])

    def test_block_reference_includes_transform_and_attribute_values(self):
        class Attribute:
            Handle = "80"
            TagString = "型号"
            TextString = "A-10"
            InsertionPoint = array("d", [1, 2, 0])

        entity = Entity("AcDbBlockReference", Name="阀门", InsertionPoint=array("d", [4, 5, 0]),
                        Rotation=0.5, XScaleFactor=1.0, YScaleFactor=2.0, ZScaleFactor=1.0,
                        HasAttributes=True)
        entity.GetAttributes = lambda: [Attribute()]
        result = _inspect_info(Document(), entity, {"阀门": 1})
        self.assertEqual("阀门", result["block_name"])
        self.assertEqual(0.5, result["rotation"])
        self.assertEqual([{"handle": "80", "tag": "型号", "text": "A-10", "insertion_point": [1, 2, 0]}],
                         result["block_attributes"])
        self.assertEqual([], result["missing_fields"])


if __name__ == "__main__":
    unittest.main()
