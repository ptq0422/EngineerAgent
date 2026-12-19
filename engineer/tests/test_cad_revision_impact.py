from copy import deepcopy
from unittest import TestCase

from cad_excel_revision import plan_excel_revision
from cad_plan import normalize_plan
from cad_revision_impact import PlanDependencies, revision_impact
from cad_trace_report import task_section
from test_cad_excel_revision import fixture, attachment
from test_cad_complex_plate import plate


class ImpactTests(TestCase):
    def test_projection_guards_cross_view_edit_and_link_moves_web_end(self):
        from cad_plan import CadPlanV2
        plan = dict(
            views=[dict(id="face", kind="front"), dict(id="edge", kind="top", parent_view="face")],
            features=[
                dict(id="step", kind="line", view="face", geometry=dict(points=[[0, 0], [20, 0]])),
                dict(id="datum", kind="line", view="edge", geometry=dict(points=[[0, 0], [0, 10]])),
                dict(id="side", kind="line", view="edge", geometry=dict(points=[[20, 0], [20, 10]])),
                dict(id="web", kind="line", view="edge", geometry=dict(points=[[20, 4], [40, 4]]))],
            point_links=[dict(id="joint", source="side", segment=0, target="web", vertex=0, axis="y")],
            requirements=[dict(id="offset", kind="projected_offset_relation", expected=dict(spans=[
                dict(anchors=["step:start", "step:end"], axis="x"),
                dict(anchors=["datum:start", "side:start"], axis="x")]))])
        saved = normalize_plan(None, plan)[0].model_dump(mode="json")
        edited = deepcopy(saved)
        shapes = {f["id"]: f["geometry"] for f in edited["features"]}
        shapes["step"]["points"][1][0] = 24
        with self.assertRaisesRegex(ValueError, "offset"):
            normalize_plan(None, CadPlanV2.model_validate(edited))
        shapes["side"]["points"] = [[24, 0], [24, 10]]
        model, _ = normalize_plan(None, CadPlanV2.model_validate(edited))
        web = next(f for f in model.features if f.id == "web")
        self.assertEqual([[24, 4], [40, 4]], web.geometry["points"])
        impact = revision_impact(dict(planV2=saved), edited, model, {})
        self.assertEqual("side", impact["parents"]["web"])

    def test_uses_original_excel_plan_and_follows_projection_and_detail(self):
        original = fixture()
        frozen = deepcopy(original)
        revised = plan_excel_revision(original, {}, attachment("next", G3=1.6))
        self.assertEqual(frozen, original)
        impact = revised["revisionImpact"]
        self.assertEqual([f"holes_{n}" for n in range(1, 7)], impact["objects"]["changed"])
        parents = impact["parents"]
        self.assertEqual("holes_1", parents["holes"])
        self.assertEqual("holes", parents["edge"])
        self.assertEqual("edge", parents["cut"])
        self.assertEqual("holes_1", parents["bore"])
        self.assertEqual("bore", parents["detail_dim"])
        self.assertNotIn("width", parents)
        self.assertEqual(["front", "section", "top", "zoom"], impact["views"])
        self.assertIn("detail_dim", impact["outputs"]["changed"])
        self.assertIn("edge → cut", task_section({"plan": revised}, None))
        updated = plan_excel_revision({"plan": revised}, {}, attachment("final", G3=1.6, G4=250))
        self.assertEqual(["plate", "section"], updated["revisionImpact"]["objects"]["changed"])
        self.assertIn("section.cut_line", updated["revisionImpact"]["outputs"]["changed"])
        self.assertNotIn("bore", updated["revisionImpact"]["parents"])

    def test_stable_output_ids_and_missing_history(self):
        model, _ = normalize_plan(None, plate())
        edited = model.model_dump(mode="json")
        old = dict(planV2=edited, callOutputs=["a", "gone", "b"], calls=[["draw", {}], ["old"], ["b"]])
        new = dict(callOutputs=["b", "a", "new"], calls=[("b",), ("draw", {}), ("added",)])
        impact = revision_impact(old, edited, model, new)
        self.assertEqual(dict(added=["new"], removed=["gone"], changed=[]), impact["outputs"])
        self.assertIsNone(revision_impact({}, edited, model, new))
        self.assertIsNone(revision_impact(dict(planV2=edited), edited, model, new)["outputs"])

    def test_explicit_dependencies_and_identifiers_with_dots(self):
        raw = plate()
        raw["annotations"][-1]["depends_on"] = ["edge.outline"]
        raw["annotations"][-2]["depends_on"] = ["offset_y"]
        model, _ = normalize_plan(None, raw)
        parents = PlanDependencies(model).trace({"edge"})
        self.assertEqual("edge", parents["offset_y"])
        self.assertEqual("offset_y", parents["offset_x"])
        self.assertNotIn("plate", parents)
