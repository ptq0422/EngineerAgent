from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cad_geometry_checks import compiled_geometry
from cad_plan_audit import linked_checks
from cad_plan import CadPlanV2, normalize_plan
from cad_plan_revision import plan_hole_revision
from cad_relations import evaluate_relation, relation_outputs
from cad_source_checks import compile_source_rules
from engineering_tasks import digest


class PatternMemberTests(unittest.TestCase):
    def setUp(self):
        self.draft = {
            "views": [{"id": "face", "kind": "front", "scale": 2, "origin": [30, 60]}],
            "features": [{"id": "mount", "kind": "hole_pattern", "view": "face",
                          "geometry": {"diameter": 12, "grid": {"x": [20, 140], "y": [15, 85]}}}],
            "annotations": [{"id": "axes", "kind": "centerline", "inputs": {"feature_refs": ["mount"]}}],
            "requirements": [{"id": "size", "kind": "feature_diameter", "target": "mount",
                              "expected": {"value": 1.2, "unit": "cm", "tolerance": 0.01}}],
        }
        self.members = [f"mount_{i}" for i in range(1, 5)]

    def test_audit_uses_saved_results_not_recompiled_checks(self):
        _, plan = normalize_plan(None, self.draft)
        task = {"plan": plan}
        self.assertEqual(["size（4 个图元，未回读）", "pattern:mount（4 个图元，未回读）"], linked_checks(task))
        task["result"] = {"verified": True, "requirements": [
            {"id": "size", "kind": "feature_diameter", "passed": True},
            {"id": "pattern:mount", "kind": "generated_geometry", "passed": False}]}
        self.assertEqual(["size（4 个图元，通过）", "pattern:mount（4 个图元，未通过）"], linked_checks(task))

    def test_all_members_checked_after_serialization_and_readback(self):
        plan, compiled = normalize_plan(None, self.draft)
        _, restored = normalize_plan(None, CadPlanV2.model_validate_json(plan.model_dump_json()))
        self.assertEqual(compiled["calls"], restored["calls"])
        self.assertEqual(8, sum(name == "draw_line" for name, _ in restored["calls"]))
        rules = {row["id"]: row for row in json.loads(json.dumps(restored["requirements"]))}
        facts = compiled_geometry(restored["calls"], restored["call_outputs"])
        self.assertEqual(self.members, relation_outputs(rules["size"]))
        self.assertEqual(self.members, relation_outputs(rules["pattern:mount"]))
        self.assertTrue(evaluate_relation(rules["size"], facts)[0])
        facts["mount_4"]["radius"] = 12.05
        self.assertTrue(evaluate_relation(rules["size"], facts)[0])
        facts["mount_4"]["radius"] = 11
        del facts["mount_3"]
        for rule in (rules["size"], rules["pattern:mount"]):
            passed, detail = evaluate_relation(rule, facts)
            self.assertFalse(passed)
            self.assertIn("mount_3", detail)
            self.assertIn("mount_4", detail)
        self.assertIn("实测 11 mm", evaluate_relation(rules["size"], facts)[1])

    def test_group_cannot_be_narrowed_or_mixed_across_views(self):
        draft = deepcopy(self.draft)
        draft["requirements"][0]["expected"]["members"] = ["mount_1"]
        with self.assertRaisesRegex(ValueError, "members"):
            normalize_plan(None, draft)
        plan, _ = normalize_plan(None, self.draft)
        raw = plan.model_dump()
        raw["features"][-1]["geometry"]["radius"] = 5
        with self.assertRaisesRegex(ValueError, "mount_4.*实测 10"):
            normalize_plan(None, CadPlanV2.model_validate(raw))
        raw["views"].append({"id": "other", "kind": "rear"})
        raw["features"][-1]["view"] = "other"
        with self.assertRaisesRegex(ValueError, "mount_4.*同一视图"):
            CadPlanV2.model_validate(raw)

    def test_source_presence_requires_every_member(self):
        plan, compiled = normalize_plan(None, self.draft)
        source = {"target": "mount", "view": "face", "kind": "feature_presence_relation",
                  "source": "CAD 验收!A2", "expected": {"entity_type": "circle"}}
        rule, = compile_source_rules([source], plan, compiled)
        self.assertEqual(self.members, relation_outputs(rule))
        facts = compiled_geometry(compiled["calls"], compiled["call_outputs"])
        del facts["mount_2"]
        passed, detail = evaluate_relation(rule, facts)
        self.assertFalse(passed)
        self.assertIn("mount_2", detail)

    def test_whole_pattern_revision_preserves_units_and_rejects_partial_change(self):
        self.draft["views"] = [{"id": "face", "kind": "front"}, {"id": "top", "kind": "top"}]
        self.draft["features"].append({"id": "plate", "kind": "rectangle", "view": "face",
                                       "geometry": {"width": 160, "height": 100}})
        self.draft["operations"] = [{"id": "edge", "kind": "plate_edge_view",
                                     "inputs": {"view": "top", "outline": "plate", "feature_refs": ["mount"]},
                                     "parameters": {"thickness": 8}}]
        plan, compiled = normalize_plan(None, self.draft)
        task = {"plan": {"planV2": plan.model_dump(mode="json"), "geometry": {},
                         "requirements": compiled["requirements"]}}
        with TemporaryDirectory() as root:
            path = Path(root) / "base.dwg"
            path.write_bytes(b"fixture")
            base = {"archive": str(path), "sha256": digest(path)}
            with self.assertRaisesRegex(ValueError, "约束整组"):
                plan_hole_revision(task, base, ["mount_4"], None, [0, 0], 14, {})
            bound = deepcopy(task)
            bound["plan"]["geometry"]["parameter_bindings"] = {"requirements.size.expected.value": "孔径"}
            with self.assertRaisesRegex(ValueError, "共享参数"):
                plan_hole_revision(bound, base, ["mount"], None, [0, 0], 14, {})
            revised = plan_hole_revision(task, base, ["mount"], None, [0, 0], 14, {})
        self.assertEqual(1.2, task["plan"]["planV2"]["requirements"][0]["expected"]["value"])
        self.assertEqual(1.4, revised["planV2"]["requirements"][0]["expected"]["value"])
        size = next(rule for rule in revised["requirements"] if rule["id"] == "size")
        self.assertEqual(self.members, relation_outputs(size))
        self.assertEqual(14, size["expected"]["value"])
        projection = next(rule for rule in revised["requirements"] if rule["id"] == "projection:edge")
        facts = compiled_geometry(revised["calls"], revised["callOutputs"])
        self.assertTrue(evaluate_relation(projection, facts)[0])
        facts["edge.hidden_1"]["start"][0] += 1
        self.assertIn("edge.hidden_1", evaluate_relation(projection, facts)[1])
