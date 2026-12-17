import math
import unittest
from unittest.mock import AsyncMock, patch

from cad_create_workflow import repair_created_captions, repair_created_dimensions
from cad_dimension_layout import caption_shifts, choose_positions, conflicts
from cad_plan import normalize_plan
from cad_presentation import _arrange_dimensions, _sheet_notes, check_saved_annotations


class SavedDimensionRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_caption_moves_below_fixed_text_and_obstacle(self):
        inspected = {"caption": {"bounds": [[10, 0], [20, 2]]},
                     "note": {"bounds": [[0, 1], [12, 4]]},
                     "line": {"bounds": [[11, -2], [21, -1]]}}
        tool = AsyncMock(return_value={"bounds": [[10, -4.7], [20, -2.7]]})
        await repair_created_captions(None, tool, "draft", inspected, {"caption"})
        self.assertEqual(["entity_transform", "drawing_save", "entity_inspect"],
                         [call.args[1] for call in tool.await_args_list])
        self.assertEqual([0, -4.7], tool.await_args_list[0].kwargs["second"])
        self.assertFalse(caption_shifts(inspected, {"caption"}))

    async def test_caption_rollback_if_inspection_loses_bounds(self):
        caption = {"bounds": [[10, 0], [20, 2]]}
        inspected = {"caption": caption, "note": {"bounds": [[0, 1], [12, 4]]}}
        tool = AsyncMock(side_effect=[{}, {}, {}, {}, {}, caption])
        await repair_created_captions(None, tool, "draft", inspected, {"caption"})
        self.assertEqual(caption, inspected["caption"])
        moves = [call.kwargs["second"][1] for call in tool.await_args_list if call.args[1] == "entity_transform"]
        self.assertEqual([-1.7, 1.7], moves)
        inspected["note"]["bounds"][0][1] = -100
        self.assertFalse(caption_shifts(inspected, {"caption"}))

    def diameters(self):
        return {key: {"axis": "diametric", "plane_z": 0, "measurement": 2 * r,
                      "witnesses": [[-r, 0], [r, 0]], "label_boxes": [[-r-16, 1, -r-6, 5]],
                      "annotation_lines": [[[-r-16, 0], [r, 0]]]}
                for key, r in (("A", 10), ("B", 12))}

    async def test_diameter_repair_moves_only_text_and_preserves_manual_neighbors(self):
        from agent_workflows import cad_value_matches
        original = self.diameters()
        improved = {**original, "A": {**original["A"], "measurement": 20.0000000000001,
                                     "label_boxes": [[18, 1, 28, 5]]}}
        tool = AsyncMock()
        with patch("cad_create_workflow.read_saved_geometry", side_effect=[original, improved]):
            repaired = await repair_created_dimensions(
                None, tool, "draft", None, {"A", "B"}, {}, {"A"}, cad_value_matches)
        self.assertEqual({"A"}, repaired)
        self.assertEqual(["diameter_set_text_position", "drawing_save"], [c.args[1] for c in tool.await_args_list])
        self.assertEqual({"drawing": "draft", "handle": "A", "position": [23, 0]}, tool.await_args_list[0].kwargs)

    async def test_diameter_repair_reverts_on_new_collision_or_changed_endpoints(self):
        original = self.diameters()
        for delta in ({"witnesses": [[0, -10], [0, 10]]}, {"label_boxes": [[28, 1, 38, 5]]}):
            changed = {**original, "A": {**original["A"], "label_boxes": [[18, 1, 28, 5]], **delta}}
            tool = AsyncMock()
            with patch("cad_create_workflow.read_saved_geometry", side_effect=[original, changed, original]):
                repaired = await repair_created_dimensions(
                    None, tool, "draft", None, {"A", "B"}, {"note": [[31, 2, 40, 5]]}, {"A"},
                    lambda actual, expected: actual == expected)
            self.assertFalse(repaired)
            self.assertEqual([-21, 0], tool.await_args_list[2].kwargs["position"])

    def test_dimension_only_layout_protects_explicit_text_and_manual_sheet(self):
        plan = {"views": [{"id": "detail", "kind": "detail"}],
                "features": [{"id": f"hole{n}", "kind": "circle", "view": "detail",
                              "geometry": {"radius": n, "center": [0, 0]}} for n in (19, 20, 21)],
                "annotations": [{"id": f"d{n}", "kind": "hole_diameter_dimension",
                                 "inputs": {"feature_refs": [f"hole{n}"]},
                                 "parameters": {"text_position": [50, 8]} if n == 21 else {}}
                                for n in (19, 20, 21)]}
        _, compiled = normalize_plan(None, plan, layout_annotations=True)
        layout, = [r["expected"] for r in compiled["requirements"] if r["id"] == "__auto_layout"]
        self.assertEqual(["d19", "d20"], layout["auto_diameters"])
        self.assertEqual([50, 8], compiled["calls"][-1][1]["text_position"])
        plan["presentation"] = {"layout": "manual"}
        _, manual = normalize_plan(None, plan, layout_annotations=True)
        self.assertFalse(any(r["id"] == "__auto_layout" for r in manual["requirements"]))
        self.assertTrue(all("annotation_scale" not in args for _, args in manual["calls"]))

    async def test_rolls_back_an_autocad_placement_if_the_measurement_changes(self):
        original = {"A": {"witnesses": [[0, 0], [100, 0]], "measurement": 100,
                          "dimension_point": [100, 10], "label_boxes": [[45, 11, 55, 15]]}}
        changed = {"A": {**original["A"], "dimension_point": [100, 24], "measurement": 99}}
        tool = AsyncMock()
        with patch("cad_create_workflow.read_saved_geometry", side_effect=[original, changed, original]), patch(
            "cad_create_workflow.choose_positions", return_value={"A": [100, 24]}
        ):
            repaired = await repair_created_dimensions(
                None, tool, "draft", None, {"A"}, {}, {"A"}, lambda actual, expected: actual == expected,
            )
        self.assertEqual(set(), repaired)
        updates = [call.kwargs for call in tool.await_args_list if call.args[1] == "dimension_set_witnesses"]
        self.assertEqual([[100, 24], [100, 10]], [update["dimension_point"] for update in updates])
        self.assertTrue(all(update["first"] == [0, 0] and update["second"] == [100, 0] for update in updates))


class DrawingPresentationTests(unittest.TestCase):
    def test_radius_leader_reserves_space_beyond_rim_without_moving_pinned_text(self):
        calls = [("dimension_create", {"kind": "radial", "points": [[50, 30], [50, 40]],
                                        "leader_length": 4}),
                 ("dimension_create", {"kind": "radial", "points": [[10, 10], [13, 14]],
                                        "text_position": [19, 22]})]
        footprints = {}
        _arrange_dimensions(calls, range(2), (0, 0, 60, 40), 2, 4, move=True, footprints=footprints)
        self.assertGreater(footprints[0][1], 44)
        self.assertEqual(50, calls[0][1]["text_position"][0])
        self.assertEqual([19, 22], calls[1][1]["text_position"])

    def test_unannotated_views_use_frame_coordinates_and_preserve_local_spacing(self):
        draft = {"views": [{"id": "a", "kind": "front"}, {"id": "b", "kind": "top"}],
                 "features": [{"id": name, "kind": "circle", "view": view,
                               "geometry": {"center": [10, 10], "radius": 5}}
                              for name, view in (("outer", "a"), ("end", "b"))]}
        _, result = normalize_plan(None, draft, sheet_area=[100, 200, 400, 360],
                                   template_profile={}, layout_annotations=True)
        for _, args in result["calls"]:
            self.assertEqual(250, args["center"][0])
            self.assertGreater(args["center"][1], 205)

    def test_single_view_auto_origin_respects_shifted_frame(self):
        draft = {"views": [{"id": "main", "kind": "front"}],
                 "features": [{"id": "rim", "kind": "circle", "view": "main",
                               "geometry": {"center": [15, 25], "radius": 12}}]}
        area = [100, 200, 400, 360]
        _, result = normalize_plan(None, draft, sheet_area=area, template_profile={"model_area": area},
                                   layout_annotations=True)
        self.assertEqual([250, 280], result["calls"][0][1]["center"])
        with self.assertRaisesRegex(ValueError, "超出模板|空间不足"):
            normalize_plan(None, draft, sheet_area=[0, 0, 20, 20], template_profile={}, layout_annotations=True)

    def test_sheet_notes_use_free_space_below_a_secondary_view(self):
        content = "装配前按图纸核对孔径与中心距，清理锐边。"
        calls = [("text_create", {"content": content}) for _ in range(12)]
        main = (0, 0, 390, 240)
        detail = (450, 130, 650, 160)
        _sheet_notes(calls, list(range(len(calls))), (0, 0, 650, 240), [main, detail],
                     title_top=258, gap=9, size=4, sheet_area=None)
        positions = [args["insertion_point"] for _, args in calls]
        self.assertTrue(all(390 < x < 650 and y < 130 for x, y in positions))
        self.assertGreater(positions[0][1], positions[-1][1])
        self.assertEqual([content] * len(calls), [args["content"] for _, args in calls])

    def test_saved_dimension_can_move_to_the_other_side_of_its_witnesses(self):
        edited = {"axis": "x", "plane_z": 0, "dimension_point": [1000, 450], "measurement": 1000,
                  "witnesses": [[0, 100], [1000, 100]], "label_boxes": [[470, 455, 530, 475]],
                  "annotation_lines": [[[0, 100], [0, 450]], [[1000, 100], [1000, 450]]]}
        other = {"label_boxes": [[490, 455, 560, 475]], "annotation_lines": []}
        dimensions = {"A": edited, "B": other}
        labels = {"C": [[980, 250, 1050, 300]]}
        self.assertEqual(len(conflicts(dimensions, labels, {"A"})), 2)
        moved = choose_positions(dimensions, labels, {"A"})
        self.assertEqual(set(moved), {"A"})
        self.assertLess(moved["A"][1], 100)
        self.assertEqual(edited["witnesses"], [[0, 100], [1000, 100]])

    def test_repaired_dimension_line_avoids_going_through_a_hole(self):
        dim = {"axis": "y", "plane_z": 0, "dimension_point": [-5, 100],
               "witnesses": [[30, 25], [30, 100]], "label_boxes": [[-8, 59, -6, 66]]}
        labels = {"title": [[-9, 58, -5, 68]]}
        holes = [{"center": [30, 25], "radius": 8}]
        point = choose_positions({"gap": dim}, labels, {"gap"}, holes)["gap"]
        self.assertGreater(abs(point[0] - 30), 8)

    def test_short_dimension_text_gets_a_separate_lane_and_avoids_room_label(self):
        def dimension(start, end, y, level):
            return ("dimension_create", {"kind": "rotated", "rotation": 0,
                                         "points": [[start, y], [end, y], [end, level]]})

        calls = [dimension(0, 120, 0, -200), dimension(360, 1260, 0, -200),
                 dimension(3400, 4300, 2400, 6600), ("text_create", {
                     "content": "室内标注", "insertion_point": [3320, 4750], "height": 220,
                 })]
        _arrange_dimensions(calls, range(len(calls)), (0, 0, 7600, 6200), 144, 432, move=True)
        self.assertNotEqual(calls[0][1]["points"][2][1], calls[1][1]["points"][2][1])
        self.assertLess(calls[2][1]["points"][2][1], 4750)
        self.assertEqual(calls[2][1]["points"][:2], [[3400, 2400], [4300, 2400]])

    def test_readback_reports_actual_dimension_text_and_extension_collisions(self):
        calls = [("dimension_create", {"annotation_scale": 3})] * 2 + [("text_create", {"layer": "ROOM_LABEL"})]
        ids = ["short", "long", "room"]
        inspected = {"short": {"measurement": 120, "dimension_scale": 3}, "long": {"measurement": 900, "dimension_scale": 3},
                     "room": {"bounds": [[4, 2], [10, 5]]}}
        graphics = {"short": {"label_boxes": [[3, 10, 6, 12]], "annotation_lines": [[[5, 1], [5, 9]]]},
                    "long": {"label_boxes": [[5, 10, 10, 12]], "annotation_lines": []}}
        self.assertEqual(check_saved_annotations(calls, ids, inspected, graphics), (False, [
            "short 与 long 的文字重叠", "short 的标注线穿过 room 的文字",
        ]))

    def setUp(self):
        self.plan = {
            "features": [
                {"id": "body", "kind": "polyline", "geometry": {
                    "points": [[200, 300], [4100, 300], [4100, 1100], [200, 1100]], "closed": True,
                }},
                {"id": "wheel", "kind": "circle", "geometry": {"center": [1050, 500], "radius": 350}},
            ],
            "operations": [
                {"id": "width", "kind": "dimension", "parameters": {
                    "kind": "aligned", "points": [[200, 200], [4100, 200], [2150, 200]],
                }},
                {"id": "caption", "kind": "view_label", "parameters": {
                    "content": "侧视图", "insertion_point": [200, 1250], "height": 70,
                }},
                {"id": "notes", "kind": "technical_note", "parameters": {
                    "content": "外观示意", "insertion_point": [200, 50], "height": 60,
                }},
            ],
        }

    def test_layout_centres_label_and_moves_dimension_without_changing_measurement(self):
        _, result = normalize_plan(None, self.plan, layout_annotations=True)
        calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
        self.assertEqual([[200, 200], [4100, 200]], calls["width"]["points"][:2])
        self.assertLess(calls["width"]["points"][2][1], 150)
        self.assertGreater(calls["width"]["annotation_scale"], 1)
        self.assertEqual("center", calls["caption"]["alignment"])
        self.assertEqual(2150, calls["caption"]["insertion_point"][0])
        self.assertLess(calls["notes"]["insertion_point"][1], calls["caption"]["insertion_point"][1])
        self.assertEqual("annotation_check", result["requirements"][-1]["kind"])

    def test_rejects_inconsistent_envelope_and_visible_edges_crossing_wheel(self):
        self.plan["presentation"] = {"nominal_envelope": {"width": 4200}}
        with self.assertRaisesRegex(ValueError, "实际为 3900"):
            normalize_plan(None, self.plan)
        self.plan["presentation"]["nominal_envelope"]["width"] = 3900
        self.plan["features"][0]["properties"] = {"role": "visible_boundary"}
        self.plan["features"][1]["properties"] = {"role": "clearance_circle"}
        with self.assertRaisesRegex(ValueError, "body 穿入圆 wheel"):
            normalize_plan(None, self.plan)

    def test_closed_profile_can_compute_inward_relief_and_view_envelope(self):
        from cad_geometry_checks import arc_candidates

        body, wheel = self.plan["features"]
        body["geometry"]["points"].append(body["geometry"]["points"][0])
        body["geometry"]["bulges"] = [0, 0, 0, 0, 0]
        body["geometry"]["circular_reliefs"] = [{"segment": 0, "circle": "wheel", "clearance": 50}]
        body["properties"] = {"role": "visible_boundary"}
        wheel["properties"] = {"role": "clearance_circle"}
        for item in self.plan["features"]:
            item["view"] = "profile"
        for item in self.plan["operations"]:
            item["inputs"] = {"view": "profile"}
        self.plan["views"] = [{"id": "profile", "kind": "front", "origin": [0, 0]},
                              {"id": "other", "kind": "rear", "origin": [5000, 0]}]
        self.plan["features"].append({"id": "edge", "view": "other", "kind": "line",
            "geometry": {"points": [[0, 0], [100, 0]]}})
        self.plan["presentation"] = {"nominal_envelope": {"view": "profile", "width": 3900}}
        _, result = normalize_plan(None, self.plan)
        _, profile = result["calls"][0]
        self.assertEqual(len(profile["vertices"]), len(profile["bulges"]))
        segment, = [i for i, value in enumerate(profile["bulges"]) if value]
        extrema = arc_candidates(profile["vertices"][segment], profile["vertices"][segment + 1],
                                 profile["bulges"][segment], (math.pi / 2,))
        self.assertAlmostEqual(900, extrema[0][1])
        self.plan["presentation"] = {"nominal_envelope": "auto"}
        self.assertTrue(normalize_plan(None, self.plan)[1]["calls"])

    def test_adjacent_projected_dimensions_share_a_lane(self):
        self.plan["operations"] = [
            {"id": key, "kind": "dimension", "parameters": {"kind": "rotated",
                "points": [[first, 300], [second, 300], [first, 0]], "rotation": 0}}
            for key, first, second in [("left", 200, 1050), ("middle", 1050, 3600), ("right", 3600, 4100),
                                       ("overall", 200, 4100)]
        ]
        self.plan["operations"].append({"id": "caption", "kind": "view_label", "parameters": {
            "content": "侧视图", "insertion_point": [200, 1250], "height": 70,
        }})
        _, result = normalize_plan(None, self.plan, layout_annotations=True)
        levels = {output: args["points"][2][1] for output, (name, args) in zip(result["call_outputs"], result["calls"])
                  if name == "dimension_create"}
        self.assertEqual(levels["left"], levels["middle"])
        self.assertEqual(levels["right"], levels["middle"])
        self.assertLess(levels["overall"], levels["left"])

    def test_anchored_dimension_accepts_an_explicit_side_without_changing_witnesses(self):
        self.plan["operations"][0] = {"id": "width", "kind": "anchored_dimension", "inputs": {
            "anchors": ["body:vertex.0", "body:vertex.1"]}, "parameters": {"position": "top"}}
        dimension = self.plan["operations"][0]
        for side, sign in (("top", 1), ("bottom", -1)):
            with self.subTest(side=side):
                dimension["parameters"]["position"] = side
                _, result = normalize_plan(None, self.plan, layout_annotations=True)
                calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
                first, second, placed = calls["width"]["points"]
                self.assertEqual([[200, 300], [4100, 300]], [first, second])
                self.assertGreater(sign * (placed[1] - (1100 if sign > 0 else 300)), 0)
        dimension["parameters"]["position"] = "left"
        with self.assertRaisesRegex(ValueError, "与测量方向 x 不匹配"):
            normalize_plan(None, self.plan)
        dimension["parameters"]["position"] = "auto"
        _, automatic = normalize_plan(None, self.plan)
        dimension["parameters"].pop("position")
        self.assertEqual(automatic, normalize_plan(None, self.plan)[1])

    def test_sheet_text_reserves_plain_geometry_annotations_before_positioning_titles(self):
        self.plan["views"] = [{"id": "front", "kind": "front", "origin": [0, 0]},
                              {"id": "top", "kind": "top", "origin": [0, 1800]}]
        for feature in self.plan["features"]:
            feature["view"] = "front"
        for operation in self.plan["operations"]:
            operation["inputs"] = {"view": "front"}
        self.plan["features"].append({"id": "edge", "kind": "line", "view": "top", "geometry": {
            "points": [[200, 100], [4100, 100]]}})
        self.plan["operations"].extend([
            {"id": "title", "kind": "title_block", "parameters": {
                "content": "总图标题", "insertion_point": [0, 0], "height": 60}},
            {"id": "local_note", "kind": "text", "inputs": {"view": "top"}, "parameters": {
                "content": "保留原位置", "insertion_point": [200, 230], "height": 70}},
        ])
        _, result = normalize_plan(None, self.plan, layout_annotations=True)
        calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
        self.assertEqual([200, 2030], calls["local_note"]["insertion_point"])
        title = calls["title"]
        self.assertGreater(title["insertion_point"][1] - 1.95 * title["height"], 2030 + 70)

    def test_view_origins_are_derived_from_geometry_and_projection_axes(self):
        draft = {
            "views": [{"id": "side", "kind": "orthographic", "direction": "right"},
                      {"id": "top", "kind": "orthographic", "direction": "top"},
                      {"id": "face", "kind": "front"}],
            "features": [{"id": "plate", "kind": "rectangle", "view": "face", "geometry": {
                "origin": [-40, -3], "width": 80, "height": 38}},
                {"id": "edge", "kind": "line", "view": "side", "geometry": {"points": [[-100, -3], [-80, 35]]}}],
            "operations": [{"id": "thin", "kind": "plate_edge_view", "inputs": {"view": "top", "outline": "plate"},
                            "parameters": {"thickness": 6}},
                {"id": "thickness", "kind": "anchored_dimension", "inputs": {
                    "anchors": ["thin.outline:vertex.1", "thin.outline:vertex.2"]}}],
        }
        for pinned in (None, [120, 180]):
            with self.subTest(pinned=pinned):
                draft["views"][1]["origin"] = pinned
                plan, compiled = normalize_plan(None, draft)
                view = {x.id: x for x in plan.views}
                self.assertEqual(view["face"].origin_point[0], view["top"].origin_point[0])
                self.assertEqual(view["face"].origin_point[1], view["side"].origin_point[1])
                self.assertEqual(view["top"].origin, pinned)
                if pinned:
                    self.assertEqual(view["top"].origin_point, pinned)
                self.assertIsNone(view["face"].model_dump()["origin"])
                from cad_presentation import geometry_bounds
                regions = {name: geometry_bounds(call for call, owner in zip(compiled["calls"], compiled["call_views"])
                                                 if owner == name) for name in view}
                self.assertLess(regions["face"][3], regions["top"][1])
                self.assertLess(regions["face"][2], regions["side"][0])
                from cad_relations import evaluate_relation
                from cad_geometry_checks import compiled_geometry
                rules = {item["id"]: item for item in compiled["requirements"]}
                self.assertEqual({"anchors:thickness", "projection:thin", "design:plate", "design:edge"}, set(rules))
                facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
                for rule in rules.values():
                    self.assertTrue(evaluate_relation(rule, facts)[0])
                facts["thin.outline"]["vertices"][0][0] += 1
                self.assertFalse(evaluate_relation(rules["projection:thin"], facts)[0])

    def test_automatic_projected_views_reserve_caption_and_dimension_space(self):
        raw = {
            "views": [{"id": "front", "kind": "front"}, {"id": "top", "kind": "top"}],
            "features": [{"id": "plate", "kind": "rectangle", "view": "front",
                          "geometry": {"origin": [0, 0], "width": 400, "height": 100}}],
            "operations": [
                {"id": "edge", "kind": "plate_edge_view", "inputs": {"view": "top", "outline": "plate"},
                 "parameters": {"thickness": 12}},
                {"id": "span", "kind": "anchored_dimension",
                 "inputs": {"anchors": ["plate:vertex.3", "plate:vertex.2"]},
                 "parameters": {"position": "top"}},
                {"id": "edge_label", "kind": "view_label", "inputs": {"view": "top"},
                 "parameters": {"content": "俯视图"}},
            ],
        }
        baseline, _ = normalize_plan(None, raw)
        arranged, result = normalize_plan(None, raw, layout_annotations=True)
        fixed, placed = ({view.id: view.origin_point for view in plan.views} for plan in (baseline, arranged))
        self.assertEqual(placed["front"][0], placed["top"][0])
        self.assertLess(placed["top"][1] - placed["front"][1], fixed["top"][1] - fixed["front"][1])
        values = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
        size = values["edge_label"]["height"]
        self.assertGreater(values["edge_label"]["insertion_point"][1] - size,
                           values["span"]["points"][2][1] + size)
        self.assertEqual(400, math.dist(*values["span"]["points"][:2]))

    def test_misplaced_view_label_point_retains_exact_coordinates(self):
        label = self.plan["operations"][1]
        point = label["parameters"].pop("insertion_point")
        label["inputs"] = {"insertion_point": point}
        _, result = normalize_plan(None, self.plan)
        calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
        self.assertEqual(point, calls["caption"]["insertion_point"])
        label["parameters"]["insertion_point"] = [1, 0]
        with self.assertRaisesRegex(ValueError, "插入点在 inputs 与 parameters 中不一致"):
            normalize_plan(None, self.plan)

    def test_separate_linear_dimension_position_normalizes_to_third_point(self):
        dimension = self.plan["operations"][0]["parameters"]
        position = dimension["points"].pop()
        dimension["position"] = position
        _, result = normalize_plan(None, self.plan)
        calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
        self.assertEqual([[200, 200], [4100, 200], position], calls["width"]["points"])
        dimension["points"].append([0, 0])
        with self.assertRaisesRegex(ValueError, "第三点与 position 不一致"):
            normalize_plan(None, self.plan)

    def test_linear_dimension_axis_preserves_points_and_projection(self):
        parameters = self.plan["operations"][0]["parameters"]
        parameters.pop("kind")
        parameters["points"] = [[200, 200], [4100, 300], [2150, 110]]
        for axis, rotation in (("x", 0), ("y", math.pi / 2)):
            with self.subTest(axis=axis):
                parameters["axis"] = axis
                _, result = normalize_plan(None, self.plan)
                calls = dict(zip(result["call_outputs"], (args for _, args in result["calls"])))
                self.assertEqual("rotated", calls["width"]["kind"])
                self.assertEqual(parameters["points"], calls["width"]["points"])
                self.assertEqual(rotation, calls["width"]["rotation"])
        parameters["rotation"] = 0
        with self.assertRaisesRegex(ValueError, "axis 与 rotation 不一致"):
            normalize_plan(None, self.plan)
