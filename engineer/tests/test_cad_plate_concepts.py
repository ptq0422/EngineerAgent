from unittest import TestCase
from copy import deepcopy
from cad_plate_concepts import compare,select
from cad_plan import normalize_plan


def proposals():
    base = dict(width=320,height=180,thickness=12,inset_x=25,inset_y=25,diameter=14,min_gap=12,
                passages=[dict(x=x,y=60,width=70,height=60) for x in (50,200)])
    options = [dict(name="单窗走线安装板",windows=[dict(x=45,y=55,width=230,height=70)]),
               dict(name="双窗走线安装板",windows=[dict(x=x,y=55,width=80,height=70) for x in (45,195)])]
    return base,options


class PlateTests(TestCase):
    def test_different_sections_same_interface(self):
        report = compare(*proposals())
        self.assertTrue(report["ready"])
        for i,r in enumerate(report["candidates"]):
            plan,_ = select(report,dict(token=r["token"],reason="比较通道"))
            _,compiled = normalize_plan(None,plan,layout_annotations=True)
            self.assertEqual(2+i,sum(k.startswith("cut.material_") for k in compiled["call_outputs"]))

    def test_blocked_duplicate_and_gap(self):
        base,opts = proposals()
        for change in [dict(x=60),dict(x=10,width=110),dict(width=160)]:
            trial = deepcopy(opts)
            trial[1]["windows"][0].update(change)
            self.assertFalse(compare(base,trial)["ready"])
        opts[1]["windows"]=opts[0]["windows"]
        self.assertFalse(compare(base,opts)["ready"])
