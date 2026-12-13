from copy import deepcopy
from unittest import TestCase

import cad_layout_concepts as concepts
from cad_plan import normalize_plan
from cad_request_contract import capture_request
from cad_relations import evaluate_relation

REQUEST = "画一个130平的常见住宅房屋，自行设计。先提供概念分区图。"


def layouts():
    def candidate(name, zones):
        return dict(name=name,width=13000,height=10000,zones=[
            dict(name=label,x=x*500,y=y*500,width=w*500,height=h*500)
            for label,x,y,w,h in zones])
    return [candidate("横向走廊", [
        ("主卧",0,12,10,8),("次卧",10,12,8,8),("书房",18,12,8,8),
        ("走廊",0,9,26,3),("客餐厅",0,0,13,9),("厨房",13,0,6,9),
        ("卫生间",19,0,4,9),("玄关",23,0,3,9)]),
        candidate("中央客餐厅", [
        ("主卧",0,11,9,9),("次卧",0,0,9,8),("走廊",0,8,9,3),
        ("客餐厅",9,5,10,15),("玄关",9,0,10,5),
        ("书房",19,12,7,8),("卫生间",19,7,7,5),("厨房",19,0,7,7)])]


class ConceptTests(TestCase):
    def compare(self, drafts):
        return concepts.compare(drafts,capture_request([REQUEST]))

    def test_overall_dimensions_stay_outside_and_crossings_are_detected(self):
        from cad_presentation import check_saved_annotations
        for draft in layouts():
            _, c = normalize_plan(None, concepts.drawing(concepts.Layout(**draft)),layout_annotations=True)
            calls = dict(zip(c["call_outputs"],c["calls"]))
            for i,axis in enumerate("xy"):
                level = calls["span"+axis][1]["points"][2][1-i]
                self.assertFalse(0 <= level <= draft["height" if i==0 else "width"])
        calls = [("draw_line",{}),("dimension_create",dict(annotation_scale=1))]
        inspected = dict(span=dict(measurement=13000,dimension_scale=1))
        saved = dict(edge=dict(start=[6500,0],end=[6500,4500]),span=dict(label_boxes=[[6100,620,6900,850]]))
        self.assertFalse(check_saved_annotations(calls,["edge","span"],inspected,saved)[0])
        saved["span"]["label_boxes"] = [[6100,-650,6900,-400]]
        self.assertTrue(check_saved_annotations(calls,["edge","span"],inspected,saved)[0])

    def test_valid_and_replay(self):
        drafts = layouts()
        report = self.compare(drafts)
        self.assertTrue(report["ready"])
        for row in report["candidates"]:
            self.assertEqual(130,sum(row["areas"].values()))
            layout,_ = concepts.select(report,dict(token=row["token"],reason="偏好较短分隔线"))
            normalize_plan(None,concepts.drawing(layout))
        with self.assertRaises(ValueError):
            concepts.select(report,dict(token="0"*16,reason="无效"))

    def test_overlap_gap_bounds_and_duplicates(self):
        for field, value in [("x",1),("width",4499),("x",12000)]:
            drafts = layouts()
            drafts[1]["zones"][0][field] = value
            self.assertFalse(self.compare(drafts)["ready"])
        a = layouts()[0]
        b = deepcopy(a)
        b["name"] = "改名"
        b["zones"].reverse()
        self.assertFalse(self.compare([a,b])["ready"])

    def test_area_scope_and_readback(self):
        for prompt in ["套内130平","100㎡或130㎡","约一百平","120 至 130平","至少130㎡"]:
            with self.assertRaises(ValueError):
                concepts.compare(layouts(),capture_request([prompt]))
        rule=dict(kind="outline_area_relation",target="e",expected=dict(area=130,scale=2))
        facts=dict(e=dict(closed=True,vertices=[[0,0],[26000,0],[26000,20000],[0,20000]]))
        self.assertTrue(evaluate_relation(rule,facts)[0])
        facts["e"]["vertices"][2][0] -= 1
        self.assertFalse(evaluate_relation(rule,facts)[0])
