import unittest
from copy import deepcopy

from cad_plan import normalize_plan
from cad_relations import evaluate_relation, relation_outputs
from cad_geometry_checks import compiled_geometry


def sleeve():
    return dict(
        plan_version=2, unit="mm",
        views=[dict(id="face", kind="front", origin=[35, 25], scale=1.5),
               dict(id="sec", kind="section", origin=[120, 0], scale=2, parent_view="face",
                    section=dict(label="B", cutting_line=[[-6, 15], [75, 15]], viewing_direction="down"))],
        features=[dict(id="hole", kind="circle", view="face", geometry=dict(center=[20, 15], radius=8)),
                  dict(id="other", kind="circle", view="face", geometry=dict(center=[60, 15], radius=8)),
                  dict(id="left", kind="rectangle", view="sec", geometry=dict(origin=[0, 0], width=12, height=18)),
                  dict(id="right", kind="rectangle", view="sec", geometry=dict(origin=[28, 0], width=12, height=18))],
        annotations=[dict(id="bore", kind="anchored_dimension",
                          inputs=dict(view="sec", anchors=["left:vertex.1", "right:vertex.0"], diameter_source="hole"),
                          parameters=dict(axis="x", position="bottom"))])


class SectionDiameterTests(unittest.TestCase):
    def test_projection_recompiled_and_read_back(self):
        model, _ = normalize_plan(None, sleeve())
        _, compiled = normalize_plan(None, model.model_dump(mode="json"), layout_annotations=True)
        rule = next(r for r in compiled["requirements"] if r["id"] == "anchors:bore")
        self.assertEqual(set(relation_outputs(rule)), {"hole", "sec.cut_line", "left", "right", "bore"})
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        self.assertEqual(facts["bore"]["measurement"], 16)
        self.assertTrue(evaluate_relation(rule, facts)[0])
        for key, changes in [("hole", dict(radius=13)), ("hole", dict(center=[66, 47.5])),
                             ("sec.cut_line", dict(start=[55, 47.5])), ("sec.cut_line", dict(end=[110, 49])),
                             ("bore", dict(diameter_prefix=False)), ("bore", dict(text_override="16")),
                             ("bore", dict(measurement=32)), ("bore", dict(axis="y"))]:
            with self.subTest(key=key, changes=changes):
                altered = deepcopy(facts)
                altered[key].update(changes)
                self.assertFalse(evaluate_relation(rule, altered)[0])
        for missing in relation_outputs(rule):
            self.assertFalse(evaluate_relation(rule, {k: v for k, v in facts.items() if k != missing})[0])

    def test_equal_diameter_elsewhere_and_off_center_cut_fail_before_drawing(self):
        plan = sleeve()
        plan["annotations"][0]["inputs"]["diameter_source"] = "other"
        with self.assertRaisesRegex(ValueError, "投影"):
            normalize_plan(None, plan)
        plan = sleeve()
        plan["views"][1]["section"]["cutting_line"] = [[0, 16], [75, 16]]
        with self.assertRaisesRegex(ValueError, "圆心"):
            normalize_plan(None, plan)

    def test_vertical_reversed_cut_and_ordinary_length(self):
        plan = sleeve()
        plan["views"][1]["section"].update(cutting_line=[[20, 29], [20, 0]], viewing_direction="right")
        plan["features"][2]["geometry"].update(height=7)
        plan["features"][3]["geometry"].update(origin=[0, 23])
        op = plan["annotations"][0]
        op["inputs"]["anchors"] = ["right:vertex.0", "left:vertex.3"]
        op["parameters"].update(axis="y", position="right")
        _, compiled = normalize_plan(None, plan)
        self.assertTrue(compiled["calls"][-1][1]["diameter_prefix"])
        del op["inputs"]["diameter_source"]
        _, ordinary = normalize_plan(None, plan)
        self.assertNotIn("diameter_prefix", ordinary["calls"][-1][1])
