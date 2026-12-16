from unittest import TestCase

from cad_draft import expand_feature_rows
from cad_plan_contract import CadPlanV2


class FeatureRowsTests(TestCase):
    def test_expanded_features_use_same_per_view_validation(self):
        rows = [[f"f{i}", "line", "a" if i < 150 else "b", {"points": [[0, i], [1, i]]}]
                for i in range(258)]
        rows[0].append({"name": "基准"})
        data = dict(views=[dict(id=k, kind="front") for k in "ab"], features=rows)
        model = CadPlanV2.model_validate(expand_feature_rows(data))
        self.assertEqual(model.features[-1].id, "f257")
        self.assertEqual(model.features[0].properties["name"], "基准")
        for row in rows:
            row[2] = "a"
        with self.assertRaisesRegex(ValueError, "超过 200"):
            CadPlanV2.model_validate(expand_feature_rows(data))
