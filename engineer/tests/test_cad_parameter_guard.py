from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from agent_backend import DrawingPlanRevision
from cad_parameter_guard import check_shared_snapshot, guard_handle_edits
from cad_plan_revision import plan_hole_revision, plan_version_revision
from test_cad_complex_plate import prepare


def bound_plate(path="features.holes.geometry.diameter", value=12):
    plan = prepare([])
    plan["drawingParameters"] = [{
        "id": "source_1", "label": "资料尺寸", "status": "resolved",
        "evidence": [{"path": "fixture.xlsx", "location": "参数", "cell": "G3"}],
        "bindings": [{"path": path, "value": value, "unit": "mm"}],
    }]
    plan["geometry"]["parameter_bindings"] = {path: "source_1"}
    return plan


def revise(plan, **changes):
    request = DrawingPlanRevision(output_title="板件更新", summary="局部修订", **changes)
    return plan_version_revision({"plan": plan}, {}, request)


class ParameterRevisionTests(TestCase):
    def test_group_diameter_is_checked_on_every_member_after_two_revisions(self):
        plan = bound_plate()
        snapshot = deepcopy(plan)
        first = plan_hole_revision({"plan": plan}, {}, [], "section", [0, 10], None, {})
        second = plan_hole_revision({"plan": first}, {}, [], "section", [0, -5], None, {})
        self.assertEqual(plan, snapshot)
        self.assertEqual(6, len(second["parameterTargets"]["features.holes.geometry.diameter"]))
        self.assertEqual(plan["drawingParameters"], second["drawingParameters"])
        self.assertEqual(30, second["holeChanges"]["sections"][0]["after"])
        with self.assertRaisesRegex(ValueError, "G3.*holes_6.*12 mm.*16 mm"):
            revise(second, geometry_updates={"holes_6": {"radius": 8}})
        with self.assertRaisesRegex(ValueError, "G3.*12 mm.*16 mm"):
            plan_hole_revision({"plan": second}, {}, [], "section", [0, 0], 16, {})

    def test_grid_row_binding_does_not_freeze_other_rows(self):
        path = "features.holes.geometry.grid.y.1"
        plan = bound_plate(path, 115)
        changed = plan_hole_revision({"plan": plan}, {}, [], "section", [0, 5], None, {})
        self.assertEqual(["holes_4", "holes_5", "holes_6"], changed["parameterTargets"][path])
        with self.assertRaisesRegex(ValueError, "G3.*115 mm"):
            plan_hole_revision({"plan": changed}, {}, ["holes_4", "holes_5", "holes_6"], None, [0, -2], None, {})

    def test_member_position_and_recomputed_pitch_are_protected(self):
        for path, value in (("features.holes.geometry.centers.0.1", 25), ("hole_patterns.grid.pitch_y", 90)):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "G3"):
                plan_hole_revision({"plan": bound_plate(path, value)}, {}, [], "section", [0, 5], None, {})

    def test_vertices_cannot_change_bound_width_while_metadata_stays_unchanged(self):
        plan = bound_plate("features.plate.geometry.width", 240)
        with self.assertRaisesRegex(ValueError, "G3.*250"):
            revise(plan, geometry_updates={"plate": {"points": [[0, 0], [250, 0], [250, 140], [0, 140]]}})
        self.assertTrue(revise(plan, parameter_updates={"edge": {"thickness": 14}})["parameterTargets"])

    def test_unresolved_path_fails_closed_and_reports_its_source(self):
        plan = bound_plate("features.absent.geometry.width", 240)
        with self.assertRaisesRegex(ValueError, "fixture.xlsx.*G3.*absent"):
            plan_hole_revision({"plan": plan}, {}, [], "section", [0, 5], None, {})

    def test_bound_plan_rejects_raw_edits_to_registered_geometry(self):
        task = {"plan": bound_plate(), "result": {"geometryHandles": [["holes_1", "FA"]]}}
        with self.assertRaisesRegex(ValueError, "关联修订"):
            guard_handle_edits(task, [SimpleNamespace(operation="radius", handle="FA")])
        guard_handle_edits(task, [SimpleNamespace(operation="radius", handle="FC")])
        guard_handle_edits(task, [SimpleNamespace(operation="color_index", handle="FA")])

    def test_only_bound_shared_parameters_must_match_the_base_snapshot(self):
        plan = prepare([])
        plan["geometry"]["parameter_bindings"] = {"features.holes.geometry.diameter": "安装径"}
        row = {"name": "安装径", "value": "12", "unit": "mm"}
        task = {"plan": plan, "parameters": [row]}
        check_shared_snapshot(task, {"rows": [row, {"name": "备注"}]})
        with self.assertRaisesRegex(ValueError, "共享参数 安装径"):
            check_shared_snapshot(task, {"rows": [{**row, "value": "16"}]})
