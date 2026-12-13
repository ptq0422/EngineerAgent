from copy import deepcopy
from dataclasses import asdict
import unittest

from cad_coverage import drawing_criteria, check_drawing_coverage, coverage_errors
from cad_geometry_checks import compiled_geometry
from cad_plan import CadPlanV2, normalize_plan
from cad_plan_revision import plan_hole_revision
from cad_relations import evaluate_relation, relation_outputs
from cad_request_trace import attach_trace
from cad_source_checks import compile_source_rules


REQUEST = "绘制定位板和四倍孔详图，剖视穿过下排孔。\n验收要求：正视图 6 个圆孔；A-A 剖视图 4 个 ANSI31 填充。"


def plate():
    return {
        "unit": "mm", "presentation": {"title": "定位板 · 安装孔与剖视", "drawing_number": "G-01"},
        "views": [{"id": "front", "kind": "front", "name": "正视图"},
                  {"id": "top", "kind": "top", "name": "俯视图", "parent_view": "front"},
                  {"id": "section", "kind": "section", "parent_view": "front",
                   "section": {"label": "A-A", "cutting_line": [[0, 25], [240, 25]], "viewing_direction": "up"}},
                  {"id": "zoom", "kind": "detail", "parent_view": "front", "scale": 4}],
        "features": [
            {"id": "plate", "kind": "rectangle", "view": "front",
             "geometry": {"origin": [0, 0], "width": 240, "height": 140}},
            {"id": "holes", "kind": "hole_pattern", "view": "front",
             "geometry": {"diameter": 12, "grid": {"x": [30, 120, 210], "y": [25, 115]}}},
            {"id": "bore", "kind": "circle", "view": "zoom",
             "geometry": {"center": [0, 0], "radius_from": "holes_1"}}],
        "operations": [
            {"id": "edge", "kind": "plate_edge_view", "inputs": {"view": "top", "outline": "plate",
             "feature_refs": ["holes"]}, "parameters": {"thickness": 12}},
            {"id": "cut", "kind": "plate_section_view", "inputs": {"view": "section", "source": "edge"}}],
        "annotations": [
            {"id": "axes", "kind": "centerline", "inputs": {"feature_refs": ["holes"]}},
            {"id": "detail_axes", "kind": "centerline", "inputs": {"feature_refs": ["bore"]}},
            {"id": "detail_label", "kind": "view_label", "inputs": {"view": "zoom"},
             "parameters": {"content": "左下孔详图 4:1", "height": 3.5, "insertion_point": [0, -12]}},
            *({"id": key, "kind": "hole_diameter_dimension", "inputs": {"feature_refs": [ref]}}
              for key, ref in (("d1", "holes_1"), ("d2", "holes_6"), ("detail_dim", "bore"))),
            *({"id": key, "kind": "anchored_dimension", "inputs": {"anchors": [a, b]},
               "parameters": {"axis": axis}} for key, a, b, axis in (
                ("width", "plate:vertex.0", "plate:vertex.1", "x"),
                ("height", "plate:vertex.0", "plate:vertex.3", "y"),
                ("pitch", "holes_1:center", "holes_2:center", "x"),
                ("gap", "holes_1:center", "holes_4:center", "y"),
                ("offset_x", "plate:vertex.0", "holes_1:center", "x"),
                ("offset_y", "plate:vertex.0", "holes_1:center", "y")))],
        "hole_patterns": [{"id": "grid", "outline": "plate", "holes": ["holes"], "count": 6,
                           "pitch_x": 90, "pitch_y": 90}]}


def source(value=90):
    return {"kind": "linear_dimension_relation", "target": "pitch", "view": "front",
            "source": "CAD 验收!H2 · 横向孔距", "expected": {"axis": "x", "value": value, "unit": "mm",
            "anchors": ["holes_1:center", "holes_2:center"]}}


def prepare(rules):
    plan, compiled = normalize_plan(None, plate(), layout_annotations=True)
    criteria = drawing_criteria(REQUEST)
    coverage, checks = check_drawing_coverage(criteria, plan, compiled)
    if errors := coverage_errors(coverage):
        raise ValueError(errors)
    payload = {"planV2": plan.model_dump(mode="json"), "geometry": {}, "coverage": coverage,
               "drawingCriteria": [asdict(c) for c in criteria], "calls": compiled["calls"],
               "callOutputs": compiled["call_outputs"], "callViews": compiled["call_views"],
               "requirements": [*compiled["requirements"], *checks, *compile_source_rules(rules, plan, compiled)],
               "runtimeOperations": compiled["runtime_operations"], "outputTitle": "定位板"}
    attach_trace(payload, REQUEST)
    return payload


class ComplexPlateTests(unittest.TestCase):
    def test_two_revisions_preserve_design_source_and_section_checks(self):
        payload = prepare([source()])
        for dy, diameter, station in [(10, 16, 35), (-5, 14, 30)]:
            original = deepcopy(payload)
            revised = plan_hole_revision({"plan": payload}, {}, [], "section", [0, dy], diameter, {})
            self.assertEqual(original, payload)
            payload = revised
            geometry = deepcopy(compiled_geometry(payload["calls"], payload["callOutputs"]))
            self.assertEqual(diameter, geometry["detail_dim"]["measurement"])
            self.assertEqual(diameter * 2, geometry["bore"]["radius"])
            self.assertEqual(station, geometry["section.cut_line"]["start"][1])
            self.assertEqual(90, geometry["pitch"]["measurement"])
            self.assertAlmostEqual(115 - station, geometry["gap"]["measurement"])
            self.assertEqual(12, sum(k.startswith("edge.hidden_") for k in geometry))
            self.assertEqual(4, len(payload["runtimeOperations"]))
            checks = {r["id"]: r for r in payload["requirements"]}
            self.assertEqual(1, sum(r["id"].startswith("source_acceptance:") for r in payload["requirements"]))
            self.assertEqual(2, sum(r["kind"] == "request_coverage" for r in payload["requirements"]))
            self.assertEqual(["holes_1", "bore"], relation_outputs(checks["detail:bore"]))
            for key in ("detail:bore", "section_mark:section", "section_profile:cut", "source_acceptance:1"):
                self.assertTrue(evaluate_relation(checks[key], geometry)[0])
            geometry["bore"]["radius"] += 1
            geometry["section.cut_line"]["end"][1] += 5
            del geometry[relation_outputs(checks["section_profile:cut"])[0]]
            for key in ("detail:bore", "section_mark:section", "section_profile:cut"):
                self.assertFalse(evaluate_relation(checks[key], geometry)[0])
            stored = CadPlanV2.model_validate(payload["planV2"])
            self.assertNotIn("radius", next(f for f in stored.features if f.id == "bore").geometry)
            _, replay = normalize_plan(None, stored, layout_annotations=True)
            self.assertEqual(replay["calls"], payload["calls"])

    def test_conflicting_source_is_rejected_before_drawing_or_revision(self):
        with self.assertRaisesRegex(ValueError, "CAD 验收!H2"):
            prepare([source(92)])
        fixed = source()
        fixed["target"] = "gap"
        fixed["expected"].update(axis="y", anchors=["holes_1:center", "holes_4:center"])
        original = prepare([fixed])
        with self.assertRaisesRegex(ValueError, "CAD 验收!H2"):
            plan_hole_revision({"plan": original}, {}, [], "section", [0, 10], 16, {})
        self.assertTrue(plan_hole_revision({"plan": original}, {}, [], "section", [0, 0], 16, {}))

    def test_invalid_radius_links_are_not_silently_replaced(self):
        for patch in ({"radius_from": "plate"}, {"radius_from": "bore"}, {"radius": 7}, {"radius_from": "unknown"}):
            draft = plate()
            draft["features"][-1]["geometry"].update(patch)
            with self.assertRaisesRegex(ValueError, "radius_from"):
                normalize_plan(None, draft)

    def test_saved_hatch_pattern_comes_from_file_even_if_catalog_omits_or_misreports_it(self):
        from cad_coverage import verify_saved_coverage
        proof = {"output": "fill", "type": "Hatch", "pattern": "ANSI31", "layer": "SECTION"}
        expected = {"groups": [[proof]], "count": 1, "minimum": False}
        rows = {"AB": {"type": "AcDbHatch", "layer": "SECTION"}}
        handles = {"fill": "AB"}
        self.assertEqual((True, 1), verify_saved_coverage(expected, rows, handles, {"AB": {"pattern": "ANSI31"}}))
        rows["AB"]["pattern_name"] = "ANSI31"
        for saved in ({}, {"AB": {"pattern": "SOLID"}}):
            self.assertEqual((False, 0), verify_saved_coverage(expected, rows, handles, saved))

    def test_automatic_leaders_clear_cut_and_vertical_dimensions_clear_holes(self):
        payload = prepare([])
        calls = dict(zip(payload["callOutputs"], payload["calls"]))
        a, b = calls["d1"][1]["points"]
        self.assertGreater(a[1], 25)
        self.assertLess(b[1], 25)
        for key in ("gap", "offset_y"):
            self.assertLess(calls[key][1]["points"][2][0], 0)
        draft = plate()
        draft["presentation"]["layout"] = "manual"
        _, manual = normalize_plan(None, draft, layout_annotations=True)
        self.assertEqual([[24, 25], [36, 25]], dict(zip(manual["call_outputs"], manual["calls"]))["d1"][1]["points"])
