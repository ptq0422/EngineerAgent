import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cad_analysis import export_excel, find_report, load_report, save_report, source_history
from openpyxl import load_workbook
from starlette.exceptions import HTTPException


class CadAnalysisTests(unittest.TestCase):
    def sample_report(self):
        return {
            "source": "drawing-2",
            "sourceName": "修改后.dwg",
            "sourceDigest": "abc123",
            "createdAt": "2026-12-03T00:00:00+00:00",
            "unitCode": 4,
            "unit": "毫米",
            "activeLayer": "0",
            "layers": [{"name": "0", "color_index": 7, "visible": True, "locked": False, "frozen": False}],
            "entities": [{
                "handle": "A1", "type": "AcDbCircle", "layer": "0", "center": [10, 20, 0],
                "radius": 5, "bounds": [[5, 15, 0], [15, 25, 0]], "text": "=1+1",
            }],
            "entityCount": 1,
            "matchedCount": 1,
            "truncated": False,
            "sourceHistory": [{
                "id": "task-1", "createdAt": "2026-12-03T00:00:00+00:00", "status": "completed",
                "plan": {"source": "drawing-1", "sourceDigest": "old", "rows": [{
                    "handle": "A1", "operation": "radius", "before": {"radius": 4}, "after": {"radius": 5},
                    "original": {"layer": "0"},
                }]},
                "result": {"savedPath": "output.dwg"},
            }],
        }

    def test_excel_export_contains_provenance_entities_and_modifications(self):
        with tempfile.TemporaryDirectory() as folder:
            path = export_excel(self.sample_report(), Path(folder) / "report.xlsx")
            workbook = load_workbook(path, data_only=False)
            self.assertEqual(["图纸概览", "图层", "图元清单", "修改记录", "问题与未识别"], workbook.sheetnames)
            self.assertEqual("abc123", workbook["图纸概览"]["B4"].value)
            self.assertEqual(10, workbook["图元清单"]["J2"].value)
            self.assertEqual("=1+1", workbook["图元清单"]["O2"].value)
            self.assertEqual("s", workbook["图元清单"]["O2"].data_type)
            self.assertEqual("radius", workbook["修改记录"]["H2"].value)

    def test_report_is_scoped_to_owner_and_thread(self):
        with tempfile.TemporaryDirectory() as folder:
            summary = save_report(folder, "owner-a", "thread-a", self.sample_report())
            report = load_report(folder, "owner-a", "thread-a", summary["reportId"])
            self.assertEqual("abc123", report["sourceDigest"])
            with self.assertRaises(HTTPException):
                load_report(folder, "owner-b", "thread-a", summary["reportId"])
            with self.assertRaises(HTTPException):
                load_report(folder, "owner-a", "thread-b", summary["reportId"])

    def test_matching_source_and_options_reuse_existing_report(self):
        with tempfile.TemporaryDirectory() as folder:
            report = self.sample_report()
            report["analysisOptions"] = {"source": "drawing-2", "maxEntities": 5000,
                                          "layer": None, "objectType": None}
            saved = save_report(folder, "owner-a", "thread-a", report)
            cached = find_report(folder, "owner-a", "thread-a", "abc123", report["analysisOptions"])
            self.assertEqual(saved["reportId"], cached["reportId"])
            self.assertTrue(cached["reused"])
            self.assertIsNone(find_report(folder, "owner-a", "thread-a", "different", report["analysisOptions"]))
            self.assertIsNone(find_report(folder, "owner-b", "thread-a", "abc123", report["analysisOptions"]))

    def test_source_history_follows_result_ids_to_original(self):
        tasks = [
            {"id": "t1", "result": {"cadId": "drawing-1"}, "plan": {"source": None}},
            {"id": "t2", "result": {"cadId": "drawing-2"}, "plan": {"source": "drawing-1"}},
        ]
        self.assertEqual(["t1", "t2"], [task["id"] for task in source_history(tasks, "drawing-2")])

    def test_excel_reports_required_geometry_fields_that_are_missing(self):
        report = self.sample_report()
        report["entities"] = [{"handle": "7F", "type": "AcDbPolyline", "layer": "0",
                               "missing_fields": ["coordinates"]}]
        with tempfile.TemporaryDirectory() as folder:
            path = export_excel(report, Path(folder) / "report.xlsx")
            workbook = load_workbook(path, data_only=False)
            rows = list(workbook["问题与未识别"].values)
            self.assertTrue(any(row[0] == "实体字段缺失" and "coordinates" in str(row[1]) for row in rows[1:]))


if __name__ == "__main__":
    unittest.main()
