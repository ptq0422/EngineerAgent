from unittest import TestCase

from cad_design_basis import design_basis
from cad_request_contract import capture_request, design_grant, planning_brief
from cad_plan import normalize_plan
from test_cad_axis_layout import grid, wall


class BasisTests(TestCase):
    def basis(self, draft, *turns):
        _, compiled = normalize_plan(None,draft)
        report = design_basis(draft, {}, {}, capture_request(turns), compiled["requirements"], ["方案自选"])
        return {row["label"]:row for row in report["inputs"]}

    def test_design_scope(self):
        contract = capture_request(["画一个130平的常见住宅房屋，自行设计"])
        self.assertEqual(contract["clauses"][1]["id"],planning_brief(contract)["整体设计授权条目"])
        for text in ["孔径自行设计","不要自行设计","可以自行设计吗？","自行设计，禁止自主设计"]:
            self.assertIsNone(design_grant(capture_request([text])))
        self.assertIsNone(design_grant(capture_request(["自行设计","撤销自行设计"])))

    def test_proposal_does_not_become_user_requirement(self):
        rows = self.basis(grid(),"画一块底板")
        self.assertEqual("方案条件，未独立核实",rows["定位"]["origin"])
        self.assertEqual("按本方案推导",rows["左孔心边距"]["origin"])
        rows = self.basis(grid(),"画一块底板，板宽24cm，3列，自行设计")
        self.assertEqual("用户指定",rows["板宽"]["origin"])
        self.assertEqual("用户指定",rows["孔列数"]["origin"])
        self.assertEqual("授权设计",rows["定位"]["origin"])
        self.assertEqual("按本方案推导",rows["右孔心边距"]["origin"])

    def test_scope_never_overrides_dimensions_or_bans(self):
        for text in ["板宽250mm","孔距8cm","4列","禁止居中","左孔心边距20毫米"]:
            with self.assertRaisesRegex(ValueError,"冲突"):
                self.basis(grid(),text+"，自行设计")
        rows = self.basis(grid(),"板宽250mm","撤销板宽250mm")
        self.assertFalse(rows["板宽"]["clauses"])
        rows = self.basis(wall(),"墙长4米，距墙起点900毫米，自行设计")
        self.assertEqual("用户指定",rows["距墙起点"]["origin"])
        self.assertEqual("按本方案推导",rows["洞宽"]["origin"])
