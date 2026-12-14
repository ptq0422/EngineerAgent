from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from cad_excel_revision import plan_excel_revision
from cad_plan_revision import plan_hole_revision
from cad_revision_checks import prepare_revision_check, compare_revision, verify_revision
from engineering_tasks import digest
from test_cad_excel_revision import fixture, attachment


class RevisionChecks(IsolatedAsyncioTestCase):
    def setUp(self):
        task = fixture()
        task["result"] = {"geometryHandles": [[k, f"{i:X}"] for i,k in enumerate(task["plan"]["callOutputs"])]}
        revised = plan_excel_revision(task, {}, attachment("next", G3=1.6))
        self.check = prepare_revision_check(task, revised)
        self.task = task

    def test_intent_and_locked_fields_independent_of_compiler(self):
        c = self.check
        old, new = c["before"], deepcopy(c["after"])
        result = compare_revision(c, old, new)
        self.assertEqual("passed", result["status"])
        self.assertEqual([6,8], result["changed"]["holes_1"]["radius"])
        self.assertEqual(6, len(result["measures"]))
        new["holes_1"]["radius"] = 9
        with self.assertRaisesRegex(ValueError, "目标"):
            compare_revision(c, old, new)
        new["holes_1"]["radius"] = 8
        new["holes_1"]["center"] = [31, 25]
        c["change"]["holes_1"].append("center")
        c["change"]["holes_1"].sort()
        with self.assertRaisesRegex(ValueError, "未授权"):
            compare_revision(c, old, new)

    def test_missing_and_unexpected_changes(self):
        c = self.check
        old, new = deepcopy(c["before"]), deepcopy(c["after"])
        old.pop("holes_1")
        self.assertEqual("partial", compare_revision(c, old, new)["status"])
        new["holes_2"]["radius"] = old["holes_2"]["radius"]
        with self.assertRaisesRegex(ValueError, "修改范围"):
            compare_revision(c, old, new)
        new.pop("holes_1")
        with self.assertRaisesRegex(ValueError, "缺少"):
            compare_revision(c, old, new)

    def test_linked_move_excludes_sheet_translation(self):
        plan = plan_hole_revision(self.task, {}, [], "section", [0, 5], None, {})
        c = prepare_revision_check(self.task, plan)
        result = compare_revision(c, c["before"], c["after"])
        self.assertEqual([[0,5]]*3, [m["actual"] for m in result["measures"]])

    async def test_reopen_saved_files_and_reject_wrong_geometry_or_source(self):
        c = self.check
        with TemporaryDirectory() as folder:
            path = Path(folder)/"base.dwg"
            path.write_bytes(b"fixture")
            base = {"archive":str(path), "sha256":digest(path)}
            mapping = {k:f"F{i:X}" for i,k in enumerate(c["after"])}
            saved = {mapping[k]:deepcopy(value) for k,value in c["after"].items()}
            prior = {c["handles"][k]:v for k,v in c["before"].items()}
            with patch("cad_revision_checks.read_saved_geometry", AsyncMock(return_value=prior)):
                saved[mapping["holes_1"]]["radius"] += 1e-9
                result = await verify_revision(c, base, mapping, saved)
                self.assertEqual("passed", result["status"])
                saved[mapping["holes_1"]]["radius"] += 1
                with self.assertRaisesRegex(ValueError, "holes_1"):
                    await verify_revision(c, base, mapping, saved)
                path.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "已改变"):
                    await verify_revision(c, base, mapping, saved)
