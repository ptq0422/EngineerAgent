from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cad_plan import normalize_plan
from cad_plan_revision import plan_hole_revision
from engineering_tasks import digest


class LinkedHoleRevisionTests(unittest.TestCase):
    def test_moving_a_section_row_updates_the_cut_holes_projection_pitch_and_fill_checks(self):
        draft = {
            "views": [
                {"id": "face", "kind": "front"},
                {"id": "edge", "kind": "top", "parent_view": "face"},
                {"id": "cut", "kind": "section", "parent_view": "face",
                 "section": {"label": "B-B", "cutting_line": [[0, 15], [120, 15]], "viewing_direction": "up"}},
            ],
            "features": [
                {"id": "panel", "kind": "rectangle", "view": "face",
                 "geometry": {"origin": [0, 0], "width": 120, "height": 80}},
                *({"id": f"hole{n}", "kind": "hole", "view": "face",
                   "geometry": {"center": center, "radius": 4}, "properties": {"pattern": "holes"}}
                  for n, center in enumerate([[30, 15], [90, 15], [30, 65], [90, 65]])),
                {"id": "holes", "kind": "feature_group", "view": "face", "geometry": {}},
            ],
            "operations": [
                {"id": "profile", "kind": "plate_edge_view", "inputs": {
                    "view": "edge", "outline": "panel", "feature_refs": ["holes"]}, "parameters": {"thickness": 8}},
                {"id": "section", "kind": "plate_section_view", "inputs": {"view": "cut", "source": "profile"}},
                {"id": "pitch", "kind": "anchored_dimension", "inputs": {
                    "anchors": ["hole0:center", "hole2:center"]}, "parameters": {"axis": "y"}},
            ],
            "hole_patterns": [{"id": "mounting", "outline": "panel", "holes": ["holes"], "count": 4, "pitch_y": 50}],
        }
        plan, result = normalize_plan(None, draft, layout_annotations=True)
        task = {"plan": {"planV2": plan.model_dump(mode="json"), "geometry": {},
                         "requirements": result["requirements"], "outputTitle": "安装板"}}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "source.dwg"
            path.write_bytes(b"original drawing")
            base = {"archive": str(path), "sha256": digest(path)}
            revised = plan_hole_revision(task, base, [], "cut", [0, 5], 10, {})
            self.assertEqual(b"original drawing", path.read_bytes())
            with self.assertRaisesRegex(ValueError, "未选择"):
                plan_hole_revision(task, base, ["hole0"], None, [0, 5], 10, {})
        revised_plan = revised["planV2"]
        circles = [feature["geometry"] for feature in revised_plan["features"] if feature["kind"] == "hole"]
        self.assertEqual([([30, 20], 5), ([90, 20], 5), ([30, 65], 4), ([90, 65], 4)],
                         [(circle["center"], circle["radius"]) for circle in circles])
        self.assertEqual([[0, 20], [120, 20]], revised_plan["views"][2]["section"]["cutting_line"])
        self.assertEqual(45, revised_plan["hole_patterns"][0]["pitch_y"])
        checks = {rule["id"]: rule for rule in revised["requirements"]}
        self.assertEqual(3, len(checks["section:hatches"]["expected"]["hatches"]))
        audited = {item["id"] for item in checks["revised:linked_views"]["expected"]["entities"]}
        self.assertIn("cut.cut_line", audited)
        self.assertEqual(8, sum(key.startswith("profile.hidden_") for key in audited))
        self.assertTrue(any(rule["kind"] == "diameter_relation" for rule in revised["requirements"]))
