import unittest

from solidworks_mcp.adapters.body_rules import BodyState, combine_ok, listing


def body(name, volume):
    return BodyState(name, volume, (0, 0, 0), (1, 1, 1))


class BodyRulesTests(unittest.TestCase):
    def test_upper_shell_small_flare_with_unrelated_body(self):
        shell = body("组合4", 25299.645)
        cutter = body("放样9", 142.791)
        untouched = body("other", 12000.0)
        before = [shell, cutter, untouched]
        for result, expected in [(25286.9, True), (25299.645, False), (25299.6449, False),
                                 (25300.0, False), (0.0, False)]:
            with self.subTest(result=result):
                reason, ok = combine_ok("subtract", shell.name, [cutter.name], before,
                                        [body("组合5", result), untouched])
                self.assertEqual(ok, expected, reason)

    def test_volume_ranking_survives_reopen_without_changing_native_order(self):
        bodies = [body("放样7", 2090.467), body("镜向4", 54838.213), body("组合1", 95709.596)]
        for order in (bodies, [bodies[1], bodies[2], bodies[0]]):
            report = listing(order)
            self.assertEqual(report["body_names_by_volume"], ["组合1", "镜向4", "放样7"])
            self.assertEqual([item["name"] for item in report["bodies"]], [item.name for item in order])
