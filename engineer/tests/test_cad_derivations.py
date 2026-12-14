import math
from unittest import TestCase

from cad_derivations import derive
from cad_geometry_checks import compiled_geometry
from cad_relations import evaluate_relation, relation_outputs
from cad_request_contract import attach_contract, capture_request
from cad_request_dimensions import bind_dimensions


def sample(text="", stations=(0, 20, 50, 100), axis="x", scale=1, pairs=("da", "ba", "bc", "dc")):
    points = {k: [v * scale, 0] if axis == "x" else [0, v * scale] for k, v in zip("abcd", stations)}
    calls = [("draw_circle", {"center": p, "radius": 2}) for p in points.values()]
    outputs = list(points)
    rules = []
    for a, b in pairs:
        calls.append(
            (
                "dimension_create",
                {
                    "kind": "rotated",
                    "points": [points[a], points[b]],
                    "rotation": 0 if axis == "x" else math.pi / 2,
                    "measurement_scale": 1 / scale,
                },
            )
        )
        outputs.append(a + b)
        rules.append(
            {
                "kind": "linear_dimension_relation",
                "target": a + b,
                "view": "v",
                "severity": "error",
                "expected": {
                    "axis": axis,
                    "anchors": [a + ":center", b + ":center"],
                    "view_scale": scale,
                    "unit": "mm",
                },
            }
        )
    facts = compiled_geometry(calls, outputs)
    requirements = list(derive(rules, facts, dict.fromkeys(outputs, "v")))
    plan = {
        "planV2": {"unit": "mm"},
        "requirements": requirements,
        "calls": calls,
        "callOutputs": outputs,
    }
    attach_contract(plan, capture_request([text]))
    return plan, facts, rules


class ChainTests(TestCase):
    def test_internal_motion_despite_consistent_dimensions(self):
        plan, facts, _ = sample(axis="y", scale=0.25)
        (chain,) = plan["requirements"]
        self.assertEqual(set(facts), set(relation_outputs(chain)))
        self.assertEqual((True, "20 + 30 + 50 = 100 mm"), evaluate_relation(chain, facts))
        _, changed, rules = sample(stations=(0, 25, 50, 100), axis="y", scale=0.25)
        self.assertTrue(all(evaluate_relation(r, changed)[0] for r in rules))
        self.assertFalse(evaluate_relation(chain, changed)[0])
        facts["bc"]["text_override"] = "30"
        self.assertFalse(evaluate_relation(chain, facts)[0])
        del facts["a"]
        self.assertFalse(evaluate_relation(chain, facts)[0])

    def test_no_guessing(self):
        self.assertFalse(sample(pairs=("da", "ab", "cd"))[0]["requirements"])
        plan, _, _ = sample("X方向分段依次为20、30毫米", pairs=("da", "ab", "bc", "cd", "ac"))
        self.assertEqual(["sum:ac"], [r["id"] for r in plan["requirements"]])
        self.assertFalse(bind_dimensions(plan))
        _, facts, rules = sample()
        owners = dict.fromkeys(facts, "v")
        facts["other"] = facts["b"]
        owners["other"] = "v"
        rules[2]["expected"]["anchors"][0] = "other:center"
        self.assertFalse(list(derive(rules, facts, owners)))
        rules[2]["expected"]["anchors"][0] = "b:center"
        rules[2]["view"] = "different"
        self.assertFalse(list(derive(rules, facts, owners)))

    def test_unannotated_centers(self):
        plan, facts, _ = sample(stations=(0, 15, 30, 45), pairs=("cb",), scale=2)
        (row,) = plan["requirements"]
        self.assertTrue(evaluate_relation(row, facts)[0])
        for point in [[90, 1], [91, 0]]:
            facts["d"]["center"] = point
            self.assertFalse(evaluate_relation(row, facts)[0])

    def test_ordered_and_equal_request(self):
        plan, facts, _ = sample("X方向分段宽度依次为2、3、5厘米")
        (rule,) = bind_dimensions(plan)
        self.assertTrue(evaluate_relation(rule, facts)[0])
        for text in ["X方向分段宽度依次为3、2、5厘米", "沿X轴分为三等份"]:
            with self.assertRaisesRegex(ValueError, "原始需求"):
                bind_dimensions(sample(text)[0])
        plan, facts, _ = sample("沿Y轴分成3个等跨", (0, 10, 20, 30), "y")
        (rule,) = bind_dimensions(plan)
        self.assertTrue(evaluate_relation(rule, facts)[0])
        plan["requirements"].append(plan["requirements"][0])
        self.assertFalse(bind_dimensions(plan))

    def test_unsupported_scope(self):
        for text in [
            "如果有空间，X方向分为三等份",
            "Y方向分为三等份",
            "X方向分段依次为2、3、5",
            "X方向分为三等份并加支架",
        ]:
            self.assertFalse(bind_dimensions(sample(text)[0]))
