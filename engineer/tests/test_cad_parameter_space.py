from types import SimpleNamespace
from unittest import TestCase

from cad_parameter_decisions import decide_bound_parameters
from cad_parameter_space import ranges
from cad_request_contract import capture_request


class SpaceTests(TestCase):
    def solve(self, text, specs, bound="xy", choices=None, plan=None, paths=None):
        facts, params = {}, []
        for key, spec in specs.items():
            unit, value, *limits = spec
            facts[key] = dict(id=key, label=key, unit=unit, value=value,
                              status="resolved" if value is not None else "pending",
                              origin="exact" if value is not None else "pending",
                              bounds=dict(zip(("minimum", "maximum"), limits)))
            choice = SimpleNamespace(value=choices[key], reason="平衡余量") if choices and key in choices else None
            params.append(SimpleNamespace(id=key, label=key, design_choice=choice))
        bindings = {f"features.{k}.geometry.width":k for k in bound}
        return facts, decide_bound_parameters(params, facts, paths or bindings, capture_request(text.split("|")), plan)

    specs = dict(x=("mm", None, 10, 40), y=("mm", None, 20, 30), t=("cm", 10))
    eq = "参数关系：t=2*x+3×y"

    def test_plate_open_bounds_and_design(self):
        from test_cad_axis_layout import grid
        draft = grid()
        draft["hole_patterns"][0]["pitch_x"] = 999  # Placeholder must not become a constraint.
        args = dict(plan=draft, paths={"hole_patterns.grid.pitch_x":"x"})
        specs = dict(x=("mm",None,10,120))
        facts, (q,) = self.solve("",specs,**args)
        self.assertEqual({"minimum":12,"maximum":114},facts["x"]["feasible"])
        self.assertEqual(["maximum","minimum"],facts["x"]["excluded"])
        for value in (12,114):
            with self.assertRaises(ValueError):
                self.solve("x由你决定",specs,choices={"x":value},**args)
        self.assertIn("不含",q["prompt"])
        facts, questions = self.solve("x由你决定",specs,choices={"x":90},**args)
        self.assertFalse(questions)
        self.assertEqual("design",facts["x"]["origin"])

    def test_wall_combines_explicit_source_equation_and_structure(self):
        from test_cad_axis_layout import wall
        paths={"features.win.geometry.width":"x"}
        specs=dict(x=("mm",None,1200,2000), y=("cm",None,50,120))
        facts, questions = self.solve("参数关系：x=2*y",specs,plan=wall(),paths=paths)
        self.assertFalse(questions)
        self.assertEqual([1800,90],[facts[k]["value"] for k in "xy"])
        with self.assertRaisesRegex(ValueError,"冲突"):
            self.solve("参数关系：x=2*y",dict(specs,y=("cm",80)),plan=wall(),paths=paths)

    def test_plate_width_and_pitch_share_one_decision(self):
        from test_cad_axis_layout import grid
        draft = grid()
        draft["features"][1]["geometry"]["axis_layout"].update(start_margin=30)
        args=dict(plan=draft,paths={"features.plate.geometry.width":"x","hole_patterns.grid.pitch_x":"y"})
        specs=dict(x=("cm",None,20,30),y=("mm",None,80,100))
        facts,(q,) = self.solve("",specs,**args)
        self.assertEqual({"minimum":22,"maximum":26},facts["x"]["feasible"])
        facts,questions = self.solve(f"工程确认单答复\nx（{q['prompt']}）：24 cm",specs,**args)
        self.assertFalse(questions)
        self.assertEqual(90,facts["y"]["value"])

    def test_conditional_range_and_answer(self):
        facts, (q,) = self.solve(self.eq, self.specs)
        self.assertEqual({"minimum":10, "maximum":20}, facts["x"]["feasible"])
        self.assertEqual({"minimum":20, "maximum":80/3}, facts["y"]["feasible"])
        answer = self.eq + "|工程确认单答复\nx（" + q["prompt"] + "）："
        self.assertTrue(self.solve(answer+"21mm", self.specs)[1])
        facts, questions = self.solve(answer+"1.4cm", self.specs)
        self.assertFalse(questions)
        self.assertEqual("confirmed", facts["x"]["origin"])
        self.assertEqual(("relation",24), (facts["y"]["origin"],facts["y"]["value"]))
        self.assertEqual(40, facts["x"]["bounds"]["maximum"])

    def test_authorized_choice_must_be_jointly_feasible(self):
        facts, questions = self.solve(self.eq+"。x由你决定", self.specs, choices={"x":17})
        self.assertFalse(questions)
        self.assertEqual(22, facts["y"]["value"])
        self.assertIn("平衡余量", facts["x"]["reason"])
        for text, choice in [(self.eq,17), (self.eq+"。x由你决定",21)]:
            with self.assertRaises(ValueError):
                self.solve(text, self.specs, choices={"x":choice})

    def test_simultaneous_equations_cycles_and_conflict(self):
        eq = self.eq+"。参数关系：y=x。参数关系：x=y"
        facts, questions = self.solve(eq, self.specs)
        self.assertFalse(questions)
        self.assertEqual([20,20], [facts[k]["value"] for k in "xy"])
        for extra in ["。参数关系：x=2*y", "。x取19mm"]:
            with self.assertRaisesRegex(ValueError, "冲突"):
                self.solve(eq+extra, self.specs)

    def test_active_bounds_force_unique_point_and_no_midpoint_guess(self):
        facts, questions = self.solve(self.eq, dict(self.specs,t=("cm",8)))
        self.assertFalse(questions)
        self.assertEqual([10,20], [facts[k]["value"] for k in "xy"])
        self.assertTrue(self.solve(self.eq, dict(self.specs,t=("cm",8.00000000001)))[1])
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.solve(self.eq, dict(self.specs,t=("cm",7)))

    def test_reference_only_freedom_does_not_block_drawing(self):
        facts, questions = self.solve(self.eq, dict(self.specs,x=("mm",14),t=("cm",None)), bound="x")
        self.assertFalse(questions)
        self.assertEqual("pending",facts["y"]["status"])

    def test_two_sequential_answers_keep_the_first_decision(self):
        eq = "参数关系：t=x+y+z"
        specs = dict(self.specs, z=("mm", None, 10, 80))
        for key, value in [("x",20), ("y",25)]:
            _, (q,) = self.solve(eq,specs,bound="xyz")
            self.assertEqual(key,q["label"])
            eq += f"|工程确认单答复\n{key}（{q['prompt']}）：{value} mm"
        facts, questions = self.solve(eq,specs,bound="xyz")
        self.assertFalse(questions)
        self.assertEqual(55,facts["z"]["value"])

    def test_preserve_raw_reading_across_nonterminating_unit_conversion(self):
        facts = {key:dict(unit=unit,origin="exact",bounds={},evidence=[
            dict(unit="mm",value=1,qualifier="exact")]) for key,unit in [("x","in"),("y","mm")]}
        limits = ranges(["x","y"],[dict(terms={"x":1,"y":-1})], facts, {"x":1/25.4,"y":1})
        self.assertEqual(1,limits["y"]["minimum"])

    def test_no_invented_equations_or_unit_mixing(self):
        for eq in ["x=y*z", "x=0*y", "x=abs(y)", "x=v", "x=y=t"]:
            with self.assertRaises(ValueError):
                self.solve("参数关系："+eq, self.specs)
        with self.assertRaises(ValueError):
            self.solve(self.eq, dict(self.specs,t=("count",10)))
        self.assertEqual(2,len(self.solve(self.eq+"|撤销"+self.eq, self.specs)[1]))
