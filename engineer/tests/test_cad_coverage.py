from copy import deepcopy
from dataclasses import asdict
import unittest

from cad_coverage import check_drawing_coverage, drawing_criteria
from cad_geometry_checks import check_geometry, compiled_geometry
from cad_plan import normalize_plan


class DrawingCoverageTests(unittest.TestCase):
    def rings(self):
        return {"unit": "cm", "views": [{"id": "face", "kind": "front", "origin": [45, 80], "scale": 2}],
                "features": [{"id": key, "kind": "circle", "view": "face",
                              "geometry": {"center": [1, 3], "radius": r}}
                             for key, r in (("small", 1), ("big", 2))],
                "annotations": [{"id": key + "_dia", "kind": "hole_diameter_dimension",
                                 "inputs": {"feature_refs": [key]}} for key in ("small", "big")]}

    def test_circle_request_catches_missing_diameter_and_wrong_witnesses(self):
        request = "以 (1,3) 为共同圆心，画直径 40、20 mm 的两个同心圆。每个圆标一个原生直径尺寸。最大两两圆心距不超过 0.01 mm。"
        criteria = drawing_criteria(request)
        raw = self.rings()
        plan, compiled = normalize_plan(None, raw)
        rows, rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual(["planned"], [r["status"] for r in rows])
        spec = rules[0]["expected"]["geometry"]
        self.assertEqual(0.001, spec["tolerance"])
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertTrue(check_geometry(spec, facts)[0])
        for field, value in (("witnesses", [[0, 0], [4, 0]]), ("axis", "x"), ("measurement", 5)):
            bad = deepcopy(facts)
            bad["small_dia"][field] = value
            self.assertFalse(check_geometry(spec, bad)[0])
        raw["annotations"].pop()
        rows, rules = check_drawing_coverage(criteria, *normalize_plan(None, raw))
        self.assertIn("缺少匹配", rows[0]["planned"])
        self.assertFalse(rules)
        raw["features"].pop()
        rows, rules = check_drawing_coverage(criteria, *normalize_plan(None, raw))
        self.assertIn("缺少 Ø4 圆", rows[0]["planned"])
        self.assertFalse(rules)

    def test_request_groups_and_distance_survive_unrelated_text(self):
        request = ("新建图纸。左侧 (45,50) 画 Ø20 和 Ø40 两个同心圆，右侧 (135,50) 画 Ø24 和 Ø48 两个同心圆。"
                   "标注四个直径和两组中心距 90，原生尺寸。")
        left, right, span = drawing_criteria(request)
        self.assertTrue(left.dimensioned and right.dimensioned)
        self.assertEqual((45, 50, 135, 50, 90), span.values)
        self.assertEqual([], drawing_criteria("例如 (1,3) 画 Ø20 和 Ø40 两个同心圆。"))
        self.assertEqual("invalid_circle_set", drawing_criteria("(1,3) 画 Ø20 和 Ø40 三个同心圆。")[0].kind)

    def test_multiline_acceptance_preserves_explicit_unrecognized_clauses(self):
        criteria = drawing_criteria("验收要求：\n1. 正视图 2 个圆\n- 正视图 尺寸 [1,3] 至 [5,3] 40 mm\n（3）未知项")
        self.assertEqual(["circle", "dimension_span", "unrecognized"], [item.kind for item in criteria])
        raw = self.rings()
        raw["features"].append({"id": "other", "kind": "circle", "view": "face",
                                "geometry": {"center": [5, 3], "radius": 1}})
        raw["annotations"].append({"id": "pitch", "kind": "anchored_dimension",
                                    "inputs": {"anchors": ["other:center", "small:center"]}, "parameters": {"axis": "x"}})
        plan, compiled = normalize_plan(None, raw)
        rows, rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual(["count_mismatch", "planned", "unrecognized"], [r["status"] for r in rows])
        spec = rules[0]["expected"]["geometry"]
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        facts["pitch"]["witnesses"] = [[55, 90], [47, 90]]
        self.assertFalse(check_geometry(spec, facts)[0])

    def test_revision_rebinds_original_request_before_delivery(self):
        from cad_plan_revision import _recompile_revision
        plan, compiled = normalize_plan(None, self.rings())
        criteria = drawing_criteria("以 (1,3) 为圆心，画直径 2、4 的两个同心圆。")
        rows, _ = check_drawing_coverage(criteria, plan, compiled)
        original = {"geometry": {}, "drawingCriteria": [asdict(c) for c in criteria], "coverage": rows}
        draft = plan.model_dump(mode="json")
        draft["views"][0]["origin"] = [60, 10]
        revised = _recompile_revision(original, {}, draft, "新版")
        rule, = [r for r in revised["requirements"] if r["kind"] == "request_coverage"]
        self.assertEqual([60, 10], rule["expected"]["geometry"]["frame"]["origin"])
        draft["features"][0]["geometry"]["radius"] = 1.25
        with self.assertRaisesRegex(ValueError, "修订不符合原始验收要求"):
            _recompile_revision(original, {}, draft, "错误改径")


    def test_explicit_acceptance_takes_priority_over_drawing_text_and_examples(self):
        criteria = drawing_criteria('绘制 20 个圆孔。\n**验收要求：** A–A 剖视图至少 3 个 ANSI31 填充；俯视图。')
        self.assertEqual([('hatch', 'section', 'A-A', 'ANSI31', 3, True), ('view', 'top', None, None, 1, True)],
                         [(item.kind, item.view, item.section, item.pattern, item.count, item.minimum) for item in criteria])
        self.assertEqual([], drawing_criteria('例如绘制 5 个圆孔。\n绘制 3 个圆孔作为示例。'))
        self.assertEqual([], drawing_criteria('绘制 5 个圆孔。\n绘制 3 个圆孔。'))
        self.assertEqual([('hole', 5), ('centerline', 2)],
                         [(item.kind, item.count) for item in drawing_criteria('请绘制 5 个圆孔和 2 条中心线。')])

    def test_text_only_view_and_generic_circles_do_not_satisfy_geometry_requirements(self):
        plan, compiled = normalize_plan(None, {
            'views': [{'id': 'front', 'kind': 'front', 'origin': [0, 0]},
                      {'id': 'top', 'kind': 'top', 'origin': [0, 80]}],
            'features': [{'id': 'outer_circle', 'kind': 'circle', 'view': 'front',
                          'geometry': {'center': [0, 0], 'radius': 20}}],
            'annotations': [{'id': 'top_label', 'kind': 'view_label', 'inputs': {'view': 'top'},
                             'parameters': {'content': '俯视图', 'insertion_point': [0, 0], 'height': 4}}],
        })
        checklist, rules = check_drawing_coverage(
            drawing_criteria('验收：正视图 1 个圆孔；俯视图；2 个圆头长槽；符合既有习惯。'), plan, compiled,
        )
        self.assertEqual(['count_mismatch', 'count_mismatch', 'unsupported', 'unrecognized'],
                         [item['status'] for item in checklist])
        self.assertEqual([], rules)

    def test_geometry_checks_reject_a_displaced_hole_even_when_the_count_is_right(self):
        raw = {
            'views': [{'id': 'front', 'kind': 'front', 'origin': [3, 4]},
                      {'id': 'top', 'kind': 'top', 'origin': [3, 84], 'parent_view': 'front'}],
            'features': [
                {'id': 'plate', 'kind': 'rectangular_plate', 'view': 'front', 'geometry': {'width': 100, 'height': 60}},
                {'id': 'holes', 'kind': 'hole_pattern', 'view': 'front',
                 'geometry': {'diameter': 6, 'centers': [[10, 10], [30, 10], [52, 10]]}},
                {'id': 'slots', 'kind': 'slot_pattern', 'view': 'front',
                 'geometry': {'width': 10, 'height': 6, 'origins': [[15, 30]]}},
            ],
            'operations': [
                {'id': 'derive_top', 'kind': 'plate_edge_view',
                 'inputs': {'view': 'top', 'outline': 'plate', 'feature_refs': ['holes', 'slots']},
                 'parameters': {'thickness': 8}},
                {'id': 'hole_diameter', 'kind': 'hole_diameter_dimension',
                 'inputs': {'view': 'front', 'feature_refs': ['holes_3']}},
            ],
        }
        criteria = drawing_criteria('验收：正视图 3 个圆孔；正视图 圆孔 [50,10] Ø6 mm；'
                                    '正视图 矩形槽 [15,30] 10×6 mm；俯视图 板厚 8 mm；'
                                    '正视图 尺寸值 6 mm；俯视图 矩形槽 [15,30] 隐藏边对齐。')
        plan, compiled = normalize_plan(None, raw)
        checklist, _ = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual(['planned', 'geometry_mismatch', 'planned', 'planned', 'planned', 'planned'],
                         [item['status'] for item in checklist])
        self.assertEqual('圆心 [52, 10]，孔径 Ø6（mm）', checklist[1]['planned'])

        raw['features'][1]['geometry']['centers'][2][0] = 50
        plan, compiled = normalize_plan(None, raw)
        checklist, rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertTrue(all(item['status'] == 'planned' for item in checklist))
        self.assertEqual(6, len(rules))
        facts = compiled_geometry(compiled['calls'], compiled['call_outputs'])
        projection = rules[-1]['expected']['geometry']
        right_edge = projection['outputs']['right_edge']
        facts[right_edge] = {'start': [29, 84], 'end': [29, 92], 'layer': 'HIDDEN'}
        self.assertFalse(check_geometry(projection, facts)[0])

    def test_round_corner_rule_checks_native_quarter_arcs_and_rejects_a_square_fallback(self):
        raw = {
            'views': [{'id': 'front', 'kind': 'front', 'origin': [2, 3], 'scale': 2}],
            'features': [{'id': 'body', 'kind': 'rounded_rectangle', 'view': 'front',
                          'geometry': {'origin': [0, 0], 'width': 160, 'height': 90, 'radius': 10}}],
        }
        criteria = drawing_criteria('验收：正视图 圆角矩形 [0,0] 160×90 R10 mm。')
        plan, compiled = normalize_plan(None, raw)
        args = compiled['calls'][0][1]
        self.assertTrue(args['closed'])
        self.assertEqual(8, len(args['vertices']))
        self.assertEqual(4, sum(bool(value) for value in args['bulges']))
        _, saved_compiled = normalize_plan(None, plan.model_dump())
        self.assertEqual(compiled, saved_compiled)
        checklist, rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual('planned', checklist[0]['status'])
        check = rules[0]['expected']['geometry']

        vertices = args['vertices']
        bulges = args['bulges']
        reversed_record = {'vertices': vertices[:1] + vertices[:0:-1], 'bulges': [-value for value in reversed(bulges)]}
        self.assertTrue(check_geometry(check, {'body': reversed_record})[0])
        self.assertFalse(check_geometry(check, {'body': {'vertices': vertices, 'bulges': [0] * 8}})[0])

        raw['features'][0].update(kind='rectangular_plate', geometry={'width': 160, 'height': 90})
        plan, compiled = normalize_plan(None, raw)
        checklist, rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual('geometry_mismatch', checklist[0]['status'])
        self.assertIn('未检出四个等半径相切圆角', checklist[0]['planned'])
        self.assertEqual([], rules)
