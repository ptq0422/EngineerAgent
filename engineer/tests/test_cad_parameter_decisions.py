from unittest import TestCase

from cad_parameter_decisions import decide_bound_parameters
from cad_request_contract import capture_request
from engineering_parameters import DrawingParameter, resolve_source_parameters, bind_plan_parameters


class DecisionTests(TestCase):
    def resolve(self, turns=(), choice=None, limits=(1.2, 20), bound=True, unit="mm"):
        evidence = [dict(source_id=1,cell=f"A{i+1}",qualifier=q,
                         unit="cm" if i==0 and unit=="mm" else unit)
                    for i,q in enumerate(("minimum","maximum")[:len(limits)])]
        parameter = DrawingParameter(id="d",label="孔径",unit=unit,evidence=evidence,
                                     design_choice=None if choice is None else dict(value=choice,reason="设计依据"))
        cells = {r["cell"]: n for r,n in zip(evidence,limits)}
        facts = resolve_source_parameters([parameter],[dict(id=1,path="p.xlsx",location="S")],
                    {"p.xlsx":{"one":dict(numeric_cells={"S":cells})}})
        bindings = {"features.a.geometry.diameter":"d"} if bound else {}
        questions = decide_bound_parameters([parameter],facts,bindings,capture_request(turns))
        return facts["d"],questions

    def test_unique_bounds_and_mixed_units(self):
        fact, questions = self.resolve(limits=(1.2,12))
        self.assertFalse(questions)
        self.assertEqual(("derived",12), (fact["origin"],fact["value"]))
        draft = dict(unit="cm",features=[dict(id="a",geometry={})])
        result = bind_plan_parameters(draft,{"features.a.geometry.diameter":"d"},{"d":fact},{"rows":[]})
        self.assertEqual(1.2,result["features"][0]["geometry"]["diameter"])
        self.assertEqual({},draft["features"][0]["geometry"])
        self.assertEqual("pending",self.resolve(limits=(1.2,12.00000001))[0]["status"])

    def test_general_authorization_and_explicit_exceptions(self):
        self.assertEqual("design",self.resolve(["画一个零件，自行设计"],16)[0]["origin"])
        for text in ["自行设计，保持孔径","自行设计，孔径待定","自行设计，孔径取14mm","自行设计，禁止改变孔径"]:
            with self.assertRaises(ValueError):
                self.resolve([text],16)

    def test_permissions_scoped_to_current_parameter(self):
        fact, questions = self.resolve(["孔径由你决定"],16)
        self.assertFalse(questions)
        self.assertEqual(("design",16), (fact["origin"],fact["value"]))
        for turns in [[],["长度由你决定"],["孔径不得由你决定"],["孔径由你决定","禁止自行决定孔径"],["孔径由你决定，孔径不超过14mm"]]:
            with self.assertRaises(ValueError):
                self.resolve(turns,16)
        with self.assertRaisesRegex(ValueError,"越界"):
            self.resolve(["孔径由你决定"],25)
        with self.assertRaises(ValueError):
            self.resolve(["孔径由你决定"],16,(1.2,))
        with self.assertRaisesRegex(ValueError,"冲突"):
            self.resolve(limits=(2.1,20))

    def test_confirmation_and_out_of_range_answers(self):
        fact, questions = self.resolve()
        self.assertEqual("pending",fact["status"])
        q, = questions
        answer = f"工程确认单答复\n孔径（{q['prompt']}）："
        for value in ("1.4", "21 mm", "14 个","0.3 cm"):
            self.assertTrue(self.resolve([answer+value])[1])
        fact, questions = self.resolve([answer+"1.4 cm"])
        self.assertEqual(("confirmed",14), (fact["origin"],fact["value"]))
        self.assertFalse(questions)
        self.assertFalse(self.resolve(bound=False)[1])
        self.assertEqual("pending", self.resolve(bound=False)[0]["status"])
        self.assertTrue(self.resolve(["孔径取2.5个"],limits=(1,3),unit="count")[1])
