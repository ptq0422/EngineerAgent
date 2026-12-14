from copy import deepcopy
from unittest import TestCase

from cad_geometry_checks import compiled_geometry
from cad_plate_concepts import compare, select
from cad_plan import normalize_plan
from cad_request_contract import attach_contract, capture_request
from cad_request_dimensions import bind_dimensions
from cad_request_evidence import assess_request
from cad_request_trace import attach_trace
from cad_relations import evaluate_relation, relation_outputs
from test_cad_plate_concepts import proposals


def sample(message):
    report = compare(*proposals())
    draft, _ = select(report, dict(token=report["candidates"][0]["token"], reason="单窗"))
    plan, compiled = normalize_plan(None, draft, layout_annotations=True)
    payload = dict(planV2=plan.model_dump(), calls=compiled["calls"], callOutputs=compiled["call_outputs"],
                   viewFrames=compiled["view_frames"], requirements=[])
    attach_contract(payload, capture_request([message]))
    return payload


class DimensionEvidenceTests(TestCase):
    def test_independent_facts(self):
        message = "安装板，宽320、高180、厚12，单位毫米。"
        plan = sample(message)
        rule, = bind_dimensions(plan)
        self.assertEqual(["plate", "edge.outline"], relation_outputs(rule))
        plan["requirements"].append(rule)
        attach_trace(plan, message)
        self.assertEqual(1, assess_request(plan)["counts"]["待实测"])
        result = dict(verified=True, requirements=[])
        self.assertEqual(1, assess_request(plan,result)["counts"]["缺实测证据"])
        facts = compiled_geometry(plan["calls"],plan["callOutputs"])
        ok, text = evaluate_relation(rule, facts)
        self.assertTrue(ok,text)
        result["requirements"].append(dict(id=rule["id"],kind=rule["kind"],passed=ok,actual=text))
        self.assertIn("厚要求 12",assess_request(plan,result)["rows"][1]["readings"][0])
        for pt in facts["edge.outline"]["vertices"]:
            if pt[1] > plan["viewFrames"]["top"]["origin"][1]:
                pt[1] += 2
        self.assertFalse(evaluate_relation(rule,facts)[0])
        result["requirements"][0]["passed"] = False
        self.assertEqual(1, assess_request(plan,result)["counts"]["冲突"])
        del facts["plate"]
        self.assertFalse(evaluate_relation(rule,facts)[0])

    def test_units_and_ambiguity(self):
        self.assertEqual(3,len(bind_dimensions(sample("板厚1.2cm，板宽0.32m，板高180毫米"))))
        with self.assertRaisesRegex(ValueError,"编译图形不一致"):
            bind_dimensions(sample("板高320mm"))
        for text in ["板高180mm或倒角", "不要板宽320mm", "板宽320mm，板宽320mm",
                     "板宽320", "板宽320，单位毫米，单位厘米", "板宽至少320mm", "板宽320㎡", "窗口，宽320mm", "另画垫片，厚12mm"]:
            self.assertEqual([],bind_dimensions(sample(text)),text)
        plan = sample("板宽320mm")
        plan["revisionBase"] = {"id":"old"}
        self.assertEqual([],bind_dimensions(plan))

    def test_partial_keeps_residual_and_failures(self):
        for message in ["板高180mm且倒角", "倒角并且板高180mm", "板高180mm、倒角、板厚12mm"]:
            plan = sample(message)
            rules = bind_dimensions(plan)
            self.assertTrue(rules)
            self.assertEqual(len(rules),len({r["id"] for r in rules}))
            plan["requirements"].extend(rules)
            attach_trace(plan,message)
            row = assess_request(plan)["rows"][0]
            self.assertIn("倒角", row["uncovered"])
            self.assertIn("倒角",str(plan["requestTrace"]["review"]))
            self.assertIn("待实测",[p["status"] for p in row["parts"]])
            result = dict(verified=True, requirements=[])
            self.assertIn("缺实测证据",[p["status"] for p in assess_request(plan,result)["rows"][0]["parts"]])
            for rule in rules:
                result["requirements"].append(dict(id=rule["id"],kind=rule["kind"],passed=True,actual="实测"))
            row = assess_request(plan,result)["rows"][0]
            self.assertEqual(row["status"],"部分关联")
            for p in row["parts"]:
                self.assertEqual(p["text"], message[p["offset"]:p["offset"]+len(p["text"])])
                self.assertEqual(p["status"], "已核实" if p["rules"] else "无独立证据")
            result["requirements"][0]["passed"] = False
            self.assertEqual(assess_request(plan,result)["rows"][0]["status"],"冲突")

    def test_embedded_sizes_require_context(self):
        message = "绘制一块32×18×1.2厘米的转接板"
        plan = sample(message)
        rule, = bind_dimensions(plan)
        self.assertEqual([320,180,12],[item["target"] for item in rule["expected"]["items"]])
        plan["requirements"].append(rule)
        attach_trace(plan,message)
        self.assertEqual("部分关联",assess_request(plan)["rows"][0]["status"])
        rule["expected"]["offset"] += 1
        self.assertEqual("无独立证据",assess_request(plan)["rows"][0]["status"])
        for text in ["画一块320×180×12的板","画一个320×180×12毫米的箱体",
                     "板高180mm且板高181mm","若需要则倒角并板高180mm","不要倒角且板高180mm",
                     "板宽320mm±2mm", "板宽320mm或板高180mm"]:
            self.assertFalse(bind_dimensions(sample(text)), text)

    def test_combined_dimensions_need_all_checks(self):
        message = "板高180mm并且板宽320mm"
        plan = sample(message)
        rules = bind_dimensions(plan)
        self.assertEqual(2,len(rules))
        plan["requirements"].extend(rules)
        attach_trace(plan,message)
        result = dict(verified=True,requirements=[dict(kind=r["kind"],id=r["id"],passed=True) for r in rules])
        self.assertEqual("已核实",assess_request(plan,result)["rows"][0]["status"])
        result["requirements"].pop()
        self.assertEqual("缺实测证据",assess_request(plan,result)["rows"][0]["status"])

    def test_site_extent_requires_both_axes(self):
        import cad_equipment_concepts as equipment
        from test_cad_equipment_concepts import proposals as site_proposals
        report = equipment.compare(*site_proposals())
        draft, choice = equipment.select(report, dict(token=report["candidates"][0]["token"],reason="检修"))
        plan,c = normalize_plan(None,draft)
        access = equipment.access_rule(choice,draft,c["view_frames"]["site"])
        payload = dict(planV2=plan.model_dump(),calls=c["calls"],callOutputs=c["call_outputs"],
                       requirements=[access],viewFrames=c["view_frames"])
        message = "设计一个东西长14米、南北宽10米的矩形厂房"
        attach_contract(payload,capture_request([message]))
        rule, = bind_dimensions(payload)
        facts = compiled_geometry(c["calls"],c["call_outputs"])
        self.assertTrue(evaluate_relation(rule,facts)[0])
        facts["boundary"]["vertices"][2][1] += 500
        self.assertFalse(evaluate_relation(rule,facts)[0])

    def test_all_openings_and_view_scale(self):
        from test_cad_refinement import settings, layouts, REQUEST
        import cad_layout_concepts as concepts
        import cad_layout_refinement as refinement
        contract = capture_request([REQUEST])
        report = concepts.compare(layouts(),contract,settings())
        layout,selection = concepts.select(report,dict(token=report["recommended"],reason="测试"))
        plan,c = normalize_plan(None,refinement.drawing(layout,selection),layout_annotations=True)
        access = refinement.rule(selection,c["view_frames"]["layout"])
        payload = dict(planV2=plan.model_dump(),calls=c["calls"],callOutputs=c["call_outputs"],
                       requirements=[access],viewFrames=c["view_frames"])
        attach_contract(payload,capture_request(["外轮廓面积130平方米，墙厚16cm，门宽850mm，窗宽1.5米"]))
        rules = bind_dimensions(payload)
        self.assertEqual(4,len(rules))
        facts = compiled_geometry(payload["calls"],payload["callOutputs"])
        for rule in rules:
            self.assertTrue(evaluate_relation(rule,facts)[0])
            altered = deepcopy(rule)
            altered["expected"]["items"][0]["scale"] *= 2
            self.assertFalse(evaluate_relation(altered,facts)[0])
        door = rules[2]
        self.assertEqual(16,len(relation_outputs(door)))
        key = relation_outputs(door)[-1]
        facts[key]["end"][0] += 100
        self.assertFalse(evaluate_relation(door,facts)[0])
