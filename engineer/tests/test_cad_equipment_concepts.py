from copy import deepcopy
from unittest import TestCase
from cad_equipment_concepts import compare,select,access_rule
from cad_plan import normalize_plan
from cad_relations import evaluate_relation
from cad_geometry_checks import compiled_geometry


def proposals():
    names = ["清洗台","检测台","装配台","包装台"]
    site = dict(width=14000,height=10000,entry_x=7000,entry_width=2000,aisle=1200,
                devices=[dict(name=n,width=2400,depth=1800,service=1600) for n in names])
    def option(name,points):
        return dict(name=name,placements=[dict(name=n,x=x,y=y,face=f) for n,(x,y,f) in zip(names,points)])
    return site,[option("双列对向",[(1200,1500,"east"),(1200,6100,"east"),
                                   (11000,6100,"west"),(11000,1500,"west")]),
                 option("横向集中",[(1800,7400,"south"),(5800,7400,"south"),
                                   (9800,7400,"south"),(9000,800,"north")])]


class EquipmentTests(TestCase):
    def test_compare_and_measure(self):
        report=compare(*proposals())
        self.assertTrue(report["ready"],report)
        for row in report["candidates"]:
            plan,choice=select(report,dict(token=row["token"],reason="核对检修路线"))
            _,c=normalize_plan(None,plan,layout_annotations=True)
            rule=access_rule(choice,plan,c["view_frames"]["site"])
            facts=compiled_geometry(c["calls"],c["call_outputs"])
            self.assertTrue(evaluate_relation(rule,facts)[0],evaluate_relation(rule,facts))
            for key in ["path0","unit0","service0","boundary"]:
                altered=deepcopy(facts)
                del altered[key]
                self.assertFalse(evaluate_relation(rule,altered)[0])

    def test_reject_disconnected_and_obstructed_saved_paths(self):
        report = compare(*proposals())
        plan, choice = select(report,dict(token=report["candidates"][0]["token"],reason="检修"))
        _,compiled = normalize_plan(None,plan)
        rule = access_rule(choice,plan,compiled["view_frames"]["site"])
        facts = compiled_geometry(compiled["calls"],compiled["call_outputs"])
        for start,end,expected in [([4000,2700],[7000,2700],"路径断开"),
                                   ([3100,2700],[7000,2700],"净距不足")]:
            modified = deepcopy(facts)
            modified["path0"] = dict(start=start,end=end)
            passed,detail = evaluate_relation(rule,modified)
            self.assertFalse(passed)
            self.assertIn(expected,detail)

    def test_clearance_and_duplicates(self):
        site,options=proposals()
        for updates in [dict(x=0,face="west"),dict(x=1200,y=6100),dict(x=0,y=1500,face="north")]:
            trial=deepcopy(options)
            trial[0]["placements"][0].update(updates)
            if updates.get("face")=="north":
                trial[0]["placements"][1].update(y=4000)
            self.assertFalse(compare(site,trial)["ready"])
        options[0]["placements"]=list(reversed(options[1]["placements"]))
        self.assertFalse(compare(site,options)["ready"])

    def test_barrier_one_mm_too_narrow(self):
        site=dict(width=8000,height=8000,entry_x=4000,entry_width=1400,aisle=1200,
                  devices=[dict(name="A",width=6801,depth=1000,service=1500)])
        options=[dict(name=str(i),placements=[dict(name="A",x=0,y=3000+i,face="north")]) for i in (0,1)]
        self.assertIn("不可达",compare(site,options)["candidates"][0]["errors"][0])
        site["devices"][0]["width"]=6800
        self.assertTrue(compare(site,options)["ready"])
