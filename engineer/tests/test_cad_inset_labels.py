from unittest import IsolatedAsyncioTestCase, TestCase
from pathlib import Path
from starlette.exceptions import HTTPException

from cad_create_workflow import repair_inset_labels
from cad_dimension_layout import inset_label_shifts
from cad_presentation import check_saved_annotations
from workflow_intent import standalone_cad_creation


class DrawingIntentTests(TestCase):
    def test_classifier_independent(self):
        for text in ("使用AutoCAD绘制一座钟楼", "请用 AutoCAD 画一把折扇", "用AutoCAD设计一款耳机"):
            self.assertTrue(standalone_cad_creation(text,False),text)
        for text in ("用AutoCAD绘制原图上的缺失部分","用AutoCAD画图步骤是什么？",
                     "用AutoCAD设计规范怎么设置","用AutoCAD画一只猫的插画","在当前图纸上画一只表"):
            self.assertFalse(standalone_cad_creation(text,False),text)


class InsetTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.outputs = ["ring","tag","measure"]
        self.calls = [("draw_circle",{}),("text_create",{"content":"R"}),
                      ("dimension_create",{"annotation_scale":1})]
        self.graphics = {"tag":{"text":"R","text_origin":[-1,-1]},"ring":{"radius":5,"center":[0,0]},
                         "measure":{"label_boxes":[[12,0,14,2]], "annotation_lines":[[[-6,0],[6,0]]]}}
        self.inspected = {"tag":{"bounds":[[-1,-1],[1,1]],"text":"R"},
                          "measure":{"measurement":10,"dimension_scale":1}}
        self.args = (self.calls,self.outputs,self.inspected,self.graphics)

    def test_must_stay_inside_and_avoid_other_labels(self):
        self.assertIn("tag",inset_label_shifts(*self.args))
        self.graphics["ring"]["radius"] = 2
        self.assertEqual({},inset_label_shifts(*self.args))
        self.graphics["ring"]["radius"] = 5
        self.graphics["measure"]["label_boxes"] = [[-5,-5,5,5]]
        self.assertEqual({},inset_label_shifts(*self.args))
        self.graphics["measure"]["label_boxes"] = [[12,0,14,2]]
        self.calls[1][1]["layer"] = "TITLE_BLOCK"
        self.assertEqual({},inset_label_shifts(*self.args))

    async def repair(self, factor, drawing="draft.dwg", opened=True):
        staged = Path("draft.dwg").resolve()
        pos = [0,0]
        async def tool(client, operation_name, **kw):
            if operation_name=="drawing_list":
                return {"drawings":[{"path":str(staged) if opened else "other.dwg"}]}
            self.assertEqual(str(staged), kw["drawing"])
            if operation_name=="drawing_save":
                return {"path":str(staged)}
            if operation_name=="entity_transform":
                for i,v in enumerate(kw["second"]):
                    pos[i] += v*factor
            if operation_name=="entity_inspect":
                return dict(text="R",bounds=[[x+s for x in pos] for s in (-1,1)])
        _,previous = check_saved_annotations(*self.args)
        return await repair_inset_labels(None,tool,drawing,self.calls,self.outputs,
                                         {"tag":"T"},self.inspected,self.graphics,previous,staged=staged)

    async def test_no_fallback_to_active_document(self):
        for target, opened in ((None,True), ("other.dwg",True), ("draft.dwg",False)):
            with self.assertRaises(HTTPException):
                await self.repair(1,target,opened)

    async def test_accept_only_checked_shift(self):
        ok,_,moves = await self.repair(1)
        self.assertTrue(ok)
        self.assertIn("tag",moves)
        self.assertTrue(check_saved_annotations(*self.args)[0])

    async def test_unexpected_motion_is_rolled_back(self):
        ok,_,moves = await self.repair(.5)
        self.assertFalse(ok)
        self.assertFalse(moves)
        self.assertEqual([[-1,-1],[1,1]],self.inspected["tag"]["bounds"])
