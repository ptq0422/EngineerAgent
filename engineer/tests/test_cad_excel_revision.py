from copy import deepcopy
from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook

from cad_excel_revision import capture_parameter_tables, excel_revision_requested, plan_excel_revision, _project_holes
from cad_parameter_guard import check_parameter_revision
from cad_plan_revision import plan_hole_revision
from cad_source_checks import read_sheet_rules, source_rules
from cad_trace_report import task_section
from run_cad_joint_plan import workbook
from test_cad_complex_plate import prepare


def attachment(version, **values):
    sheet = load_workbook(BytesIO(workbook())).active
    for cell, value in values.items():
        sheet[cell] = value
    return {"上传/test.xlsx": {version: {"sha256": version, "drawing_acceptance": read_sheet_rules(sheet)}}}


def fixture():
    plan = prepare(source_rules(attachment("old"))[0])
    plan["drawingParameters"] = []
    geometry = plan["geometry"]
    geometry.update(parameter_bindings={}, source_parameters=[])
    for key, cell, value, unit, target, converted in [
        ("dia", "G3", 1.2, "cm", "features.holes.geometry.diameter", 12),
        ("width", "G4", 240, "mm", "features.plate.geometry.width", 240),
    ]:
        fact = dict(cell=cell, value=value, unit=unit, qualifier="exact")
        geometry["source_parameters"].append(dict(id=key, evidence=[dict(fact, source_id=1)]))
        geometry["parameter_bindings"][target] = key
        source = dict(fact, method="excel_cell", location="CAD 验收", path="上传/test.xlsx", sha256="old")
        plan["drawingParameters"].append(dict(id=key, label=key, evidence=[source], value=value, unit=unit,
            status="resolved", bindings=[dict(path=target, value=converted, unit="mm")]))
    return {"plan": plan}


class ExcelRevisionTests(TestCase):
    def test_literal_table_versions_and_unbound_changes(self):
        base = fixture()
        p = base["plan"]
        p["requirements"] = prepare([])["requirements"]
        for f in p["drawingParameters"]:
            f["evidence"][0]["location"] = "尺寸"

        def table(version, width, other=10, layout="fixed"):
            item = dict(sha256=version, numeric_cells={"尺寸": {"G3": 1.2, "G4": width, "G5": other}},
                        cell_units={"尺寸": {"G3": "cm", "G4": "mm", "G5": "mm"}}, parameter_layout=layout)
            return {"上传/test.xlsx": {version: item}}

        capture_parameter_tables(p, table("old", 240))
        with self.assertRaisesRegex(ValueError, "文字或单位"):
            plan_excel_revision(base, {}, table("bad", 250, layout="changed"))
        with self.assertRaisesRegex(ValueError, "G5"):
            plan_excel_revision(base, {}, table("extra", 250, 11))
        updated = plan_excel_revision(base, {}, table("next", 250))
        self.assertEqual(updated["excelRevision"]["changes"][0]["after"], 250)
        self.assertEqual(updated["drawingParameters"][0]["evidence"][0]["sha256"], "next")
        final = plan_excel_revision({"plan": updated}, {}, table("last", 260))
        self.assertEqual(final["excelRevision"]["changes"][0]["before"], 250)
        self.assertEqual(p["parameterTables"]["上传/test.xlsx"]["numbers"]["尺寸"]["G4"], 240)

    def test_only_complete_orthographic_bank(self):
        holes = [dict(view="a", geometry=dict(center=[0, y])) for y in (0, 15)]
        lines = [dict(start=[0, y], end=[10, y]) for y in (17, 2, 13, -2)]
        model = dict(views=[dict(id=k, direction=d, coordinate_space="view") for k, d in
                            [("a", "front"), ("b", "right")]], operations=[
            dict(id="edges", kind="hidden_lines", inputs=dict(view="b"), parameters=dict(lines=lines))])
        _project_holes(model, holes, 4, 6)
        self.assertEqual([line["end"][1] for line in lines], [18, 3, 12, -3])
        lines.pop()
        with self.assertRaisesRegex(ValueError, "无法唯一"):
            _project_holes(model, holes, 6, 8)

    def test_unbound_angle_loss(self):
        fact = dict(status="resolved", unit="deg", value=90, evidence=[
            dict(method="excel_cell", qualifier="exact", location="尺寸", cell="C4")])
        op = dict(kind="angular_dimension", parameters=dict(points=[[0, 0], [1, 0], [0, 1], [2, 2]]))
        model = dict(operations=[op])
        base = dict(planV2=model, drawingParameters=[fact])
        check_parameter_revision(base, model)
        changed = deepcopy(model)
        changed["operations"][0]["parameters"]["points"][2] = [1, 2]
        with self.assertRaisesRegex(ValueError, "C4"):
            check_parameter_revision(base, changed)

    def test_full_section_follows_plate_and_rejects_stale_material(self):
        from cad_revision_checks import prepare_revision_check, compare_revision
        from unittest.mock import patch
        base = dict(fixture(), result={})
        files = attachment("next", G4=260, G3=1.4)
        revised = plan_excel_revision(base, {}, files)
        check = prepare_revision_check(base, revised)
        actual = compare_revision(check, check["before"], check["after"])
        spans = [row["actual"] for row in actual["measures"] if row["kind"] == "section_span"]
        self.assertEqual(1, len(spans))
        self.assertAlmostEqual(260, spans[0])
        with patch("cad_excel_revision._resize_full_sections"):
            stale = plan_excel_revision(base, {}, files)
        with self.assertRaisesRegex(ValueError, "全剖视图材料跨度"):
            prepare_revision_check(base, stale)

    def test_section_overrun_and_short_cut(self):
        from cad_excel_revision import _resize_full_sections
        model = fixture()["plan"]["planV2"]
        section = next(view["section"] for view in model["views"] if view["kind"] == "section")
        changes = [dict(path="features.plate.geometry.width", members=["plate"], before=240, after=250)]
        for end, expected in [(245, 255), (220, 220)]:
            section["cutting_line"] = [[end, 25], [-5, 25]]
            _resize_full_sections(model, changes)
            self.assertEqual([[expected, 25], [-5, 25]], section["cutting_line"])

    def test_two_replacements_preserve_guard_and_original(self):
        base = fixture()
        frozen = deepcopy(base)
        plan = plan_excel_revision(base, {}, attachment("next", G3=1.6, G4=250))
        self.assertEqual(base, frozen)
        html = task_section({"plan": plan}, None)
        self.assertIn("12 → 16", html)
        self.assertIn("holes_6", html)
        self.assertEqual([16, 250], [row["after"] for row in plan["excelRevision"]["changes"]])
        self.assertEqual(6, len(plan["excelRevision"]["changes"][0]["members"]))
        self.assertEqual(1.6, plan["geometry"]["source_parameters"][0]["evidence"][0]["value"])
        final = plan_excel_revision({"plan": plan}, {}, attachment("last", G3=1.4, G4=250))
        self.assertEqual("next", final["excelRevision"]["previousSha256"])
        self.assertEqual(16, final["excelRevision"]["changes"][0]["before"])
        self.assertEqual(["last"] * 4, [r["source_sha256"] for r in final["requirements"] if r.get("source_sha256")])
        with self.assertRaisesRegex(ValueError, "G3.*14 mm"):
            plan_hole_revision({"plan": final}, {}, [], "section", [0, 0], 12, {})
        moved = plan_hole_revision({"plan": final}, {}, [], "section", [0, 5], None, {})
        self.assertNotIn("excelRevision", moved)

    def test_refuse_partial_and_ambiguous_replacement(self):
        base = fixture()
        frozen = deepcopy(base)
        for files, reason in [
            (attachment("next", G3=1.6, G2=92), "G2"),
            (attachment("next", G3=1.6, H3="mm"), "G3"),
            (attachment("next", G3=1.6, C3="bore"), "G3"),
            (attachment("next", G3=1.6, J4="其他"), "G4"),
            (attachment("next"), "没有可更新"),
            ({"上传/test.xlsx": {"a": {}, "b": {}}}, "一个版本"),
            ({"上传/other.xlsx": next(iter(attachment("next", G3=1.6).values()))}, "文件名"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                plan_excel_revision(base, {}, files)
            self.assertEqual(frozen, base)

    def test_pinned_and_shared_constraints(self):
        base = fixture()
        base["plan"]["geometry"]["parameter_bindings"]["features.holes_1.geometry.radius"] = "shared"
        with self.assertRaisesRegex(ValueError, "共享参数"):
            plan_excel_revision(base, {}, attachment("next", G3=1.6))
        base["plan"]["parameterTargets"] = {"features.holes.geometry.diameter": ["holes_1"]}
        with self.assertRaisesRegex(ValueError, "绑定对象"):
            plan_excel_revision(base, {}, attachment("next", G3=1.6))

    def test_selected_drawing_and_review_clauses(self):
        from cad_excel_revision import check_excel_target
        text = ("请用这份新版同名 Excel 修订刚才选中的底座。先列出变化单元格、受影响的全部孔和对应原生标注，"
                "核对其余几何保持不变。给我修订任务单，确认后另存新版，保留原图。")
        self.assertTrue(excel_revision_requested(text))
        check_excel_target(text, "双孔底座")
        with self.assertRaises(ValueError):
            check_excel_target(text, "传动轴")
        with self.assertRaises(ValueError):
            excel_revision_requested(text + "再增加一个孔。")

    def test_shared_cell_hole_callout(self):
        from cad_excel_revision import _update_diameter_notes
        note = dict(kind="technical_note", parameters=dict(content="三个安装孔均为 Ø14 通孔，板厚 14。"))
        model = dict(features=[dict(id=k, kind="hole", geometry=dict(radius=8)) for k in "abc"],
                     operations=[], annotations=[note])
        rows = [dict(path=f"features.{k}.geometry.diameter", members=[k], before=14, after=16,
                     cell="参数!B2") for k in "abc"]
        plan = dict(planV2=model, geometry={})
        _update_diameter_notes(plan, rows)
        self.assertEqual(note["parameters"]["content"], "三个安装孔均为 Ø16 通孔，板厚 14。")
        rows[-1]["cell"] = "参数!B3"
        with self.assertRaisesRegex(ValueError, "多个孔组"):
            _update_diameter_notes(plan, rows)

    def test_explicit_instruction_only(self):
        self.assertTrue(excel_revision_requested("按新版 Excel 更新当前图纸"))
        self.assertFalse(excel_revision_requested("根据验收表绘制新图"))
        self.assertFalse(excel_revision_requested("更新当前图纸，增加一条标注"))
        with self.assertRaises(ValueError):
            excel_revision_requested("按新版 Excel 更新当前图纸，再把孔径改成20")
