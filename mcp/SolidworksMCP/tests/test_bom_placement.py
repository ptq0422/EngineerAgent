import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.adapters.solidworks import drawing_standard as standard


class Table:
    RowCount = ColumnCount = 1
    AnchorType = standard._SW_BOM_ANCHOR_TOP_RIGHT

    def __init__(self, x, y, width, height, movable):
        self.width, self.height = width, height
        self.position = (x + width, y + height, 0.0)
        self.movable = movable
        self.moves = 0

    def GetAnnotation(self):
        return self

    def GetPosition(self):
        return self.position

    def SetPosition(self, x, y, z):
        self.moves += 1
        if self.movable:
            self.position = (x, y, z)
        return self.movable

    def GetRowHeight(self, _):
        return self.height

    def GetColumnWidth(self, _):
        return self.width


class DrawingFixture(standard.SolidWorksDrawingStandardMixin):
    def __init__(self, dedicated_geometry, *, movable=True):
        self.currentModel = self
        self.Extension = self
        self.active = "Main"
        self.sheets = {"Main": (0.0, 0.0, .420, .297), "BOM": (0.0, 0.0, .420, .297)}
        self.original_bom = SimpleNamespace(Name="Existing BOM")
        self.features = [self.original_bom]
        self.created_sizes = []
        self.deleted_sheets = []
        self.inserted_tables = []
        self.dedicated_geometry = dedicated_geometry
        self.movable = movable
        self.view = SimpleNamespace(ReferencedConfiguration="Assembly", ReferencedDocument=None,
                                    GetReferencedModelName=lambda: "assembly.sldasm", InsertBomTable4=self.insert)

    def _attempt(self, operation, default=None):
        return operation()

    def _sheet_names(self, drawing):
        return list(self.sheets)

    def _active_sheet(self, drawing):
        return self.active

    def _sheet_bounds(self, drawing):
        return self.sheets[self.active]

    def _bom_obstacles(self, drawing, sheet):
        return [(sheet[2] - .090, sheet[3] - .095, sheet[2], sheet[3])]

    def _bom_features(self, model):
        return self.features

    def _delete_feature(self, model, feature):
        self.features.remove(feature)
        return True

    def ClearSelection2(self, _):
        pass

    def EditRebuild3(self):
        return True

    def SelectByID2(self, name, *_):
        self.selected_sheet = name
        return name in self.sheets

    def DeleteSelection2(self, _):
        if self.features != [self.original_bom]:
            raise AssertionError("Remove the trial BOM before deleting its sheet")
        del self.sheets[self.selected_sheet]
        self.deleted_sheets.append(self.selected_sheet)
        return True

    def ActivateSheet(self, name):
        self.active = name
        return name in self.sheets

    def NewSheet4(self, name, code, template, num, den, first, path, width, height, *_):
        if name in self.sheets:
            raise AssertionError("The previous size must be removed before creating a new sheet")
        self.created_sizes.append(code)
        self.sheets[name] = (0.0, 0.0, width, height)
        self.active = name
        return True

    def CreateDrawViewFromModelView3(self, *_):
        return SimpleNamespace(ReferencedConfiguration="Default", InsertBomTable4=self.insert)

    def insert(self, anchored, x, y, corner, bom_type, config, *_):
        if self.active == "Main":
            width, height, dx, dy = .170, .284, 0.0, 0.0
        else:
            width, height, dx, dy = self.dedicated_geometry(self.created_sizes[-1])
        table = Table(x + dx, y + dy, width, height, self.movable)
        self.inserted_tables.append(table)
        self.features.append(SimpleNamespace(Name="New BOM"))
        return table

    def place_bom(self):
        with patch.object(standard, "_resolve_drawing_view", return_value=self.view), patch.object(standard, "_null_callout", return_value=None):
            return self._insert_bom("Front", "bom.sldbomtbt", "top_level_only", 250, 225,
                                    preferred_area=(.250, .225, .400, .277))


class DedicatedBomPlacementTests(unittest.TestCase):
    def assert_verified(self, drawing, table, info):
        box = drawing._table_box(table)
        sheet = drawing.sheets[info["sheet_name"]]
        self.assertTrue(standard._layout.inside(box, standard._grow(sheet, -standard.BORDER_INSET)))
        self.assertFalse(any(standard._layout.box_overlap(box, obstacle) for obstacle in drawing._bom_obstacles(drawing, sheet)))
        self.assertEqual(info["table_box_mm"], [round(coordinate * 1000, 1) for coordinate in box])
        self.assertTrue(info["dedicated_sheet"])
        self.assertEqual(drawing.active, "Main")
        self.assertEqual([feature.Name for feature in drawing.features], ["Existing BOM", "New BOM"])
        self.assertEqual(list(drawing.sheets), ["Main", "BOM", "BOM-2"])

    def test_moves_using_actual_anchor_and_dedicated_size(self):
        drawing = DrawingFixture(lambda _: (.180, .310, .310, .180))
        table, info = drawing.place_bom()
        self.assertEqual(drawing.created_sizes, [9])  # A2
        self.assertEqual(table.moves, 1)
        self.assertEqual(len(drawing.inserted_tables), 2)
        self.assert_verified(drawing, table, info)

    def test_reinserts_with_measured_offset_when_move_is_ignored(self):
        drawing = DrawingFixture(lambda _: (.180, .310, .310, .180), movable=False)
        table, info = drawing.place_bom()
        self.assertEqual(drawing.created_sizes, [9])
        self.assertEqual(drawing.inserted_tables[1].moves, 1)
        self.assertEqual(len(drawing.inserted_tables), 3)
        self.assert_verified(drawing, table, info)

    def test_larger_paper_after_reading_an_oversize_bom(self):
        drawing = DrawingFixture(lambda _: (.180, .490, 0.0, 0.0))
        table, info = drawing.place_bom()
        self.assertEqual(drawing.created_sizes, [9, 10])  # A2, A1
        self.assertEqual(drawing.deleted_sheets, ["BOM-2"])
        self.assert_verified(drawing, table, info)

    def test_cleans_up_when_no_paper_size_can_fit(self):
        drawing = DrawingFixture(lambda _: (.180, .900, 0.0, 0.0))
        with self.assertRaisesRegex(RuntimeError, "dedicated ISO sheet up to A0"):
            drawing.place_bom()
        self.assertEqual(list(drawing.sheets), ["Main", "BOM"])
        self.assertEqual(drawing.features, [drawing.original_bom])
        self.assertEqual(drawing.active, "Main")
