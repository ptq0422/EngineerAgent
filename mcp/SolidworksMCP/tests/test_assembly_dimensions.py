import unittest

from solidworks_mcp.adapters.solidworks.assembly_dimensions import Pick, _candidates


class AssemblyDimensionTests(unittest.TestCase):
    def test_repeated_controls_and_zero_dimension_check(self):
        from solidworks_mcp.adapters.solidworks.assembly_dimensions import _controls
        from solidworks_mcp.adapters.solidworks.assembly_supplement import _measurements
        from solidworks_mcp.tools.drawing_check import views_dimensioned

        rims = [Pick((.03, .06), None, "摇杆-1", .018), Pick((.06, .04), None, "摇杆-2", .018)]
        self.assertEqual([r[0] for r in _controls(rims, (0, 0, .1, .1))],
                         ["control_x", "control_y", "control_diameter"])
        self.assertEqual(_measurements({"views": [{"measurements": [
            {"kind": "envelope_x", "components": []}]}]}), set())
        self.assertEqual(views_dimensioned({"views": [{"name": "front", "dimensions": 0}]})[0]["severity"], "error")

    def test_extension_uses_outer_coaxial_cover_and_rejects_ambiguity(self):
        from solidworks_mcp.adapters.solidworks.assembly_dimensions import _extensions

        t = (1,0,0, 0,1,0, 0,0,1, .1,.1,0,.25)
        rows = [("输出轴", 1, (0, .145, 0), None, .033),
                ("通盖", 1, (0, .118, 0), None, .106),
                ("通盖", 1, (0, .110, 0), None, .106)]
        box = (0, 0, .2, .2)
        result, = _extensions(rows, t, box, {})
        self.assertAlmostEqual((result[2].xy[1]-result[3].xy[1])/.25, .027)
        rows.append(("通盖-2", 1, (0, .117, 0), None, .106))
        self.assertEqual(list(_extensions(rows, t, box, {})), [])

    def test_fit_case_and_pending_status(self):
        from solidworks_mcp.adapters.solidworks.assembly_supplement import _spec_lines

        self.assertIn(("1. Ø20 H7/k6", False), _spec_lines({"source": "design", "fits": ["Ø20 H7/k6"]}))
        self.assertIn(("1. 未指定，待校核", False), _spec_lines({"source": "design"}))

    def test_four_rims_on_one_base_not_mixed_components(self):
        holes = [Pick((x, y), None, "base", .014)
                 for x in (.01, .19) for y in (.01, .09)]
        box = (0, 0, .2, .1)
        kinds = [row[0] for row in _candidates([], holes, box)]
        self.assertEqual(kinds, ["pattern_x", "pattern_y", "pattern_diameter"])
        holes[0].component = "bolt"
        self.assertEqual(list(_candidates([], holes, box)), [])

    def test_shaft_end_excludes_chamfer_and_recessed_shoulder(self):
        circles = [Pick((.05, .05), None, "输入轴-1", diameter, depth)
                   for diameter, depth in [(.018, .145), (.020, .144), (.036, .1)]]
        rows = list(_candidates([], circles, (0, 0, .1, .1)))
        self.assertEqual([(r[0], r[2].diameter) for r in rows], [("shaft_diameter", .020)])
