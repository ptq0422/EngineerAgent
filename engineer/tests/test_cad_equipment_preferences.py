from unittest import TestCase
from cad_equipment_concepts import compare, select, access_rule, verify
from cad_plan import normalize_plan
from cad_geometry_checks import compiled_geometry
from test_cad_equipment_concepts import proposals


class EquipmentPreferenceTests(TestCase):
    def test_tradeoff_without_preference(self):
        report = compare(*proposals())
        self.assertIsNone(report["recommended"])
        a,b = report["candidates"]
        self.assertEqual(["检测台"], b["shortestFor"])
        self.assertEqual(1600, b["total"] - a["total"])
        self.assertTrue(a["nonDominated"] and b["nonDominated"])

    def test_preferences_and_stale_tokens(self):
        site,options = proposals()
        neutral = compare(site,options)
        for goal,device,quote,index in [
                ("device","检测台","检测台优先",1),
                ("total",None,"总距离最短",0),
                ("longest",None,"最远路线最短",0)]:
            pref = dict(objective=goal,device=device,quote=quote)
            report = compare(site,options,pref,request_turns=[quote])
            self.assertEqual(report["candidates"][index]["token"], report["recommended"])
            reversed_report = compare(site,options[::-1],pref,request_turns=[quote])
            self.assertEqual(report["recommended"], reversed_report["recommended"])
            with self.assertRaises(ValueError):
                select(report,dict(token=neutral["candidates"][index]["token"], reason="旧选择"))
            with self.assertRaises(ValueError):
                compare(site,options,pref,request_turns=["自行设计"])

    def test_invalid_target_and_dominance(self):
        site,options = proposals()
        with self.assertRaises(ValueError):
            compare(site,options,dict(objective="device",device="缺项",quote="缺项优先"),
                    request_turns=["缺项优先"])
        site["devices"] = site["devices"][:1]
        for option in options:
            option["placements"] = option["placements"][:1]
        report = compare(site,options)
        self.assertEqual(report["recommended"],report["candidates"][0]["token"])
        options[1]["placements"][0].update(x=site["width"])
        self.assertIsNone(compare(site,options)["recommended"])

    def test_connected_detour_fails_new_distance_check(self):
        report = compare(*proposals())
        plan,choice = select(report,dict(token=report["candidates"][0]["token"],reason="检修"))
        _,c = normalize_plan(None,plan)
        expected = access_rule(choice,plan,c["view_frames"]["site"])["expected"]
        facts = compiled_geometry(c["calls"],c["call_outputs"])
        facts["path0"]["end"] = [3800,7300]
        passed,detail = verify(expected,facts)
        self.assertFalse(passed)
        self.assertIn("清洗台 路线与选案不符",detail)
        del expected["distances"]
        self.assertTrue(verify(expected,facts)[0])
