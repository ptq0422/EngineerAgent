from copy import deepcopy
from unittest import TestCase

from cad_dimension_layout import note_shifts, linear_slides
from cad_excel_revision import _propagate_sizes, plan_excel_revision
from cad_plan import normalize_plan
from cad_request_evidence import _excel_proof, _saved_facts, _support_clause
from test_cad_excel_revision import attachment, fixture


class RevisionTests(TestCase):
    def test_group_and_outline_keep_original_units_and_independent_rules(self):
        task = fixture()
        model = task["plan"]["planV2"]
        model["requirements"].extend([
            dict(id="fit", kind="feature_diameter", view="front", target="holes",
                 expected=dict(value=1.2, unit="cm")),
            dict(id="span", kind="feature_dimension", view="front", target="plate",
                 expected=dict(value=240, axis="x", unit="mm"))])
        old = deepcopy(task)
        new = plan_excel_revision(task, {}, attachment("next", G3=1.6, G4=250))
        self.assertEqual(old, task)
        self.assertEqual({"span": 250, "fit": 1.6}, {u["id"]: u["after"] for u in new["excelRevision"]["ruleChanges"]})
        model["requirements"][-2]["request_quote"] = "安装孔必须保持原孔径"
        with self.assertRaisesRegex(ValueError, "独立约束"):
            plan_excel_revision(task, {}, attachment("next", G3=1.6))

    def test_unrelated_equal_measurement_and_partial_group(self):
        model = dict(unit="mm", features=[dict(id=k, properties=dict(pattern="port")) for k in ("a", "b")],
                     requirements=[dict(id=k, kind="feature_diameter", target=k, expected=dict(value=8))
                                   for k in ("port", "other")])
        change = dict(path="features.port.geometry.radius", before=4, after=6, members=["a"])
        with self.assertRaisesRegex(ValueError, "整组"):
            _propagate_sizes({}, model, [change])
        change["members"].append("b")
        with self.assertRaisesRegex(ValueError, "独立约束"):
            _propagate_sizes(dict(geometry=dict(parameter_bindings={"requirements.port.expected.value": "lock"})),
                             model, [change])
        _propagate_sizes({}, model, [change])
        self.assertEqual([12, 8], [r["expected"]["value"] for r in model["requirements"]])


class LayoutTests(TestCase):
    def test_circle_overhang_and_legacy_ratio(self):
        drawing = dict(features=[dict(id="cam", kind="circle", geometry=dict(center=[0, 0], radius=25))],
                       operations=[dict(id="axes", kind="centerline", inputs=dict(feature_refs=["cam"]))])
        def span(**params):
            drawing["operations"][0]["parameters"] = params
            _, compiled = normalize_plan(None, drawing)
            line = next(a for name, a in compiled["calls"] if name == "draw_line")
            return line["end"][0] - line["start"][0]
        self.assertEqual(span(overhang=2), 54)
        self.assertEqual(span(extension=1.4), 70)
        with self.assertRaisesRegex(ValueError, "overhang"):
            span(extension=2, overhang=3)

    def test_move_only_ordinary_horizontal_text(self):
        args = dict(content="接口朝向左侧")
        values = ([("draw_line", {}), ("text_create", args)], ["edge", "note"],
                  {"note": dict(bounds=[[0, 0], [8, 2]])},
                  {"edge": dict(start=[-2, 1], end=[10, 1]),
                   "note": dict(text=args["content"], text_origin=[0, 0])})
        self.assertIn("note", note_shifts(*values, {}))
        args["layer"] = "TITLE_BLOCK"
        self.assertFalse(note_shifts(*values, {}))
        args.update(layer="TEXT", rotation=90)
        self.assertFalse(note_shifts(*values, {}))

    def test_slide_stays_between_witnesses(self):
        line = dict(axis="x", plane_z=0, witnesses=[[0, 0], [60, 0]], label_boxes=[[27, 3, 33, 5]])
        data = {"dim": line, "axis": {"annotation_lines": [[[30, 0], [30, 8]]]}}
        dx, dy = linear_slides(data, {}, ["dim"], [])["dim"]
        self.assertEqual(dy, 0)
        self.assertGreaterEqual(abs(dx), 3)
        line["witnesses"] = [[26, 0], [34, 0]]
        self.assertFalse(linear_slides(data, {}, ["dim"], []))


class EvidenceTests(TestCase):
    def test_replacement_needs_full_versioned_measurements(self):
        plan = dict(excelRevision=dict(ordinary=True, path="table", previousSha256="a", sha256="b",
                    changes=[dict(path="features.ports.geometry.diameter", members=["left", "right"],
                                  cell="尺寸!F8", after=4, unit="mm")]),
                    parameterTables={"table": dict(sha256="b")})
        row = dict(text="按新版 Excel 更新当前图纸", status="无独立证据")
        measures = [dict(kind="diameter", id="left", actual=4)]
        result = dict(revisionComparison=dict(status="passed", measures=measures))
        _excel_proof(row, plan, result)
        self.assertEqual(row["status"], "无独立证据")
        measures.append(dict(kind="diameter", id="right", actual=4))
        _excel_proof(row, plan, result)
        self.assertEqual(row["status"], "已核实")

    def test_confirmation_is_not_inherited(self):
        row = dict(text="请先确认方案", status="无独立证据")
        _support_clause(row, ([], {}, {}), dict(manualConfirmation="today"), current=False)
        self.assertEqual(row["status"], "无独立证据")

    def test_scaled_group_needs_all_handles_and_exact_cell(self):
        plan = fixture()["plan"]
        plan["parameterTables"] = {"上传/test.xlsx": dict(sha256="old", numbers={"CAD 验收": {"G3": 1.2}})}
        members = [f["id"] for f in plan["planV2"]["features"] if f["properties"].get("pattern") == "holes"]
        self.assertEqual(len(members), 6)
        next(v for v in plan["planV2"]["views"] if v["id"] == "front")["scale"] = 2
        result = dict(geometryHandles=[[k, str(i)] for i, k in enumerate(members)],
                      drawingReadback=dict(diameters=dict.fromkeys(members, 24)))
        def status(address):
            row = dict(status="无独立证据", text=address)
            _support_clause(row, _saved_facts(plan, result), result)
            return row["status"]
        self.assertEqual(status("CAD 验收!G30"), "无独立证据")
        self.assertEqual(status("CAD 验收!G3"), "部分关联")
        result["drawingReadback"]["diameters"][members[0]] = 8
        self.assertEqual(status("CAD 验收!G3"), "冲突")
        result["geometryHandles"].pop()
        self.assertEqual(status("CAD 验收!G3"), "无独立证据")
