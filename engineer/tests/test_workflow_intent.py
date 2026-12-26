import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workflow_intent import (action_hint, named_parts, requests_document,
                             workflow_intent, workflow_steps)


class ConversationRoutingTests(unittest.TestCase):
    def test_modeling_scope_and_threshold(self):
        from workflow_routing import WorkflowStep, validate_steps
        names = "Bed YBeam Column Arm ZBeam YRail YBlock Saddle XBlock XRail XBeam"
        for text, initial, expected in [
            ("单任务建模底座和立柱", "solidworks_parallel", "solidworks_part"),
            ("用 SolidWorks 单任务建模10个零件", "solidworks_part", "solidworks_part"),
            ("用 SolidWorks 建模11个零件", "solidworks_part", "solidworks_assembly"),
            ("用 SolidWorks 建模十一种零件", "solidworks_parallel", "solidworks_assembly"),
            ("用 SolidWorks 建模 " + names, "solidworks_parallel", "solidworks_assembly"),
            ("用 SolidWorks 建模11个零件，不要总装", "solidworks_parallel", "solidworks_parallel"),
            ("用 SolidWorks 建模一个零件，钻11个孔", "solidworks_part", "solidworks_part"),
        ]:
            with self.subTest(text=text):
                step, = validate_steps([WorkflowStep(action=initial, request=text)], text)
                self.assertEqual(expected, step.action)
                self.assertEqual(expected, action_hint(text))

    def test_reference_is_not_a_deliverable(self):
        for request in (
            "基于给出的参数文档帮我使用solidworks实现Bed YBeam Column Arm ZBeam YRail YBlock Saddle XBlock XRail 等的建模任务",
            "按我提供的 Word 参数文档用 Solid Works 建模底座和立柱",
            "用 SolidWorks 创建底座和立柱，参考要求.docx 和尺寸.xlsx",
            "用SolidWorks建立底座、滑块和支架，不要总装，不用生成Word文档",
        ):
            with self.subTest(request=request):
                self.assertFalse(requests_document(request))
                self.assertEqual("solidworks_parallel", action_hint(request))
                self.assertEqual(((), False), workflow_intent(request, False))
        self.assertEqual(["Bed", "Column"], named_parts("用 Solid Works 建模 Bed、Column"))
        self.assertEqual("solidworks_part", action_hint("根据给出的参数文档创建一个 SolidWorks 零件"))
        self.assertEqual("solidworks_part", action_hint("SolidWorks 创建 1个零件"))
        self.assertEqual("solidworks_part", action_hint("按给出的Word模板生成 SolidWorks 三维模型"))
        self.assertEqual("cad_create", action_hint("根据参数文档生成AutoCAD图纸"))
        self.assertEqual("wps_document", action_hint("根据参数文档编写一份 Word 说明书"))

    def test_existing_model_corrections_are_edits(self):
        for request in ("静态修复这个总装", "修复静态总装中的干涉问题", "修正已有零件的错误尺寸",
                        "修复这个已有的 SolidWorks 零件", "继续修复总装", "消除装配体干涉",
                        "根据模型校核结果纠正零件尺寸"):
            for project in (False, True):
                with self.subTest(request=request, project=project):
                    self.assertEqual("solidworks_edit", action_hint(request, project=project))
        self.assertEqual("solidworks_resume", action_hint("按原规格续建工程", project=True))
        self.assertEqual("solidworks_retest", action_hint("只复测静态总装", project=True))
        self.assertEqual("chat", action_hint("如何修复总装干涉？", project=True))

    def test_discussion_and_queries_are_read_only_even_with_active_files(self):
        for request in ("如何用 SolidWorks 建模并生成 Word 报告？", "介绍一下给总装添加运动的流程",
                        "给我看看 WPS 文档中提到的参数", "帮我查询一下SolidWorks建模需要什么尺寸",
                        "只在对话中解释如何修改当前 DWG", "给我说说 AutoCAD 和 SolidWorks 的区别",
                        "请帮我看看我刚刚创建的SolidWorks模型", "查询工作区里 SolidWorks 建模任务单的进度"):
            with self.subTest(request=request):
                steps = workflow_steps(request, assembly=True, project=True, active_dwg=True)
                self.assertEqual(["chat"], [s.action for s in steps])
                self.assertFalse(requests_document(request))
                self.assertEqual(((), False), workflow_intent(request, False))

    def test_execute_assembly_routes_to_static_assembly_planner(self):
        for request in ("执行总装", "请执行总装任务", "执行总装，因为零件已经创建好了"):
            with self.subTest(request=request):
                steps = workflow_steps(request)
                self.assertEqual(["solidworks_assembly"], [step.action for step in steps])
    def test_orders_and_native_outputs(self):
        for request, expected in (
            ("用SolidWorks创建总装并添加运动，然后生成工程图和BOM",
             [("solidworks_assembly", None), ("motion_selected", 0), ("solidworks_drawing", 1)]),
            ("根据参数文档用SolidWorks建模，再用AutoCAD绘制二维图纸，最后编写WPS报告",
             [("solidworks_part", None), ("cad_create", 0), ("wps_document", 1)]),
            ("用 SolidWorks 创建零件，再出工程图", [("solidworks_part", None)]),
            ("查找知识库的规范，然后用 SolidWorks 创建零件", [("solidworks_part", None)]),
            ("用SolidWorks创建零件，同时编写WPS说明书", [("solidworks_part", None), ("wps_document", None)]),
            ("用 SolidWorks 并行建模多个零件", [("solidworks_parallel", None)]),
        ):
            with self.subTest(request=request):
                steps = workflow_steps(request)
                self.assertEqual(expected, [(s.action, s.after) for s in steps])
                if len(expected) == 1:
                    self.assertEqual(request, steps[0].request)


class MotionRoutingTests(unittest.TestCase):
    def test_completed_assembly_file_selects_the_existing_assembly_route(self):
        request = "基于总装好的文件添加运动"

        self.assertEqual("motion_selected", action_hint(request, project=True))

    def test_existing_assembly_routes_cover_common_wording(self):
        for request in ("基于已经完成的总装文件添加运动", "在现有装配体上加运动", "给已保存的SLDASM添加运动"):
            with self.subTest(request=request):
                self.assertEqual("motion_selected", action_hint(request, project=True))

    def test_motion_uses_file_input_even_with_a_project(self):
        for project in (False, True):
            self.assertEqual("motion_selected", action_hint("生成运动任务单", project=project))
            self.assertEqual("motion_selected", action_hint("给总装添加运动", project=project))
            self.assertEqual("motion_retest", action_hint("复测运动", project=project))


if __name__ == "__main__":
    unittest.main()


