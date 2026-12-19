"""Offline geometry and failure isolation checks for the DWG gallery."""

from math import pi
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from autocad_mcp.component_preview import add_previews, block_preview


def entity(kind, **fields):
    return SimpleNamespace(ObjectName="AcDb" + kind, Visible=True, **fields)


class ComponentPreviewTests(unittest.TestCase):
    def test_arc_and_reversed_bulge(self):
        result = block_preview([
            entity("Arc", Radius=2, StartAngle=0, EndAngle=1.5*pi, Normal=[0, 0, 1],
                   StartPoint=[2, 0], EndPoint=[0, -2]),
            entity("Polyline", Coordinates=[0, 0, 2, 0], Closed=True, GetBulge=lambda i: -1 if not i else 0),
        ], float("inf"))
        self.assertEqual(result["lines"], "M2 0A2 2 0 1 1 0 -2M0 0A1 1 0 0 0 2 0L0 0")
        self.assertFalse(result["partial"])

    def test_solid_order_and_text(self):
        result = block_preview([
            entity("Solid", Coordinates=[0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 1, 0]),
            entity("Text", Alignment=1, TextAlignmentPoint=(10, -12), Height=2, Rotation=pi/2, TextString="A"),
        ], float("inf"))
        self.assertEqual(result["fills"], "M0 0L1 0L1 1L0 1Z")
        self.assertEqual(result["labels"][0]["rotation"], "90")
        self.assertEqual(result["labels"][0]["anchor"], "middle")

    def test_bad_geometry_and_time_limit(self):
        valid = entity("Circle", Center=[10, -30], Radius=.01)
        result = block_preview([entity("Spline"), entity("Circle", Radius=float("nan")), valid], float("inf"))
        self.assertTrue(result["partial"])
        self.assertIn("M9.99 -30", result["lines"])
        self.assertIsNone(block_preview([valid], 0))

    def test_one_open_per_source_and_missing_blocks(self):
        rows = [dict(source="one.dwg", block_name=name) for name in ("a", "b")]
        db = Mock()
        db.Blocks.Item.side_effect = [ValueError(), [entity("Line", StartPoint=(1, 2), EndPoint=(3, 4))]]
        opener = Mock(return_value=db)
        add_previews(None, rows, opener)
        opener.assert_called_once_with(None, "one.dwg")
        self.assertNotIn("preview", rows[0])
        self.assertEqual(rows[1]["preview"]["lines"], "M1 2L3 4")
