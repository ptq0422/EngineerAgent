from copy import deepcopy
from unittest import TestCase

from cad_request_contract import attach_contract, capture_request
from cad_request_evidence import assess_request, link_delivery_records


def sample():
    ids = ["a" * 24, "b" * 24]
    plan = dict(componentResources=[dict(component_id=cid, name="开关", block_name="SW", sha256="digest")
                                    for cid in ids],
                calls=[("component_insert", dict(component_id=cid)) for cid in ids],
                callOutputs=["left", "right"])
    refs = [f"组件「开关」 ID {cid}" for cid in ids]
    attach_contract(plan, capture_request(["\n".join([*refs, "使用上述组件完成装配，先给我任务单。"])]))
    result = dict(verified=True, manualConfirmation="2026-12-18T01:02:03+00:00",
                  geometryHandles=[["left", "AB"], ["right", "AC"]],
                  requirements=[dict(kind="component_placement", id="component:" + k, passed=True, actual="SW")
                                for k in plan["callOutputs"]])
    return plan, result


class DeliveryEvidenceTests(TestCase):
    def test_same_name_separate_ids_and_immutable_archive(self):
        plan, result = sample()
        old = assess_request(plan)
        frozen = deepcopy(old)
        linked = link_delivery_records(plan, result, old)
        self.assertEqual(old, frozen)
        self.assertEqual(linked, assess_request(plan, result))
        self.assertEqual(linked, link_delivery_records(plan, result, linked))
        self.assertEqual(linked["counts"], {"已核实": 3, "部分关联": 1})
        left, right, assembly, confirmation = linked["rows"]
        self.assertEqual(left["rules"], ["component:left"])
        self.assertEqual(right["rules"], ["component:right"])
        self.assertEqual(assembly["rules"], left["rules"] + right["rules"])
        self.assertIn(result["manualConfirmation"], confirmation["records"][0])

    def test_ambiguous_or_incomplete_readback(self):
        for change in (
            lambda p, r: r["geometryHandles"].pop(),
            lambda p, r: r["geometryHandles"][1].__setitem__(1, "AB"),
            lambda p, r: r["requirements"].append(r["requirements"][1]),
            lambda p, r: r["requirements"][1].update(actual="OTHER"),
            lambda p, r: p["calls"][1][1].update(component_id="c" * 24),
            lambda p, r: p["componentResources"][1].update(name="不同组件"),
            lambda p, r: p["componentResources"].pop(),
            lambda p, r: r.update(verified=False),
        ):
            plan, result = sample()
            change(plan, result)
            _, right, assembly, _ = assess_request(plan, result)["rows"]
            self.assertEqual(right["status"], "无独立证据")
            self.assertEqual(assembly["status"], "无独立证据")

    def test_failed_placement_and_absent_confirmation(self):
        plan, result = sample()
        result["requirements"][0]["passed"] = False
        del result["manualConfirmation"]
        rows = assess_request(plan, result)["rows"]
        self.assertEqual([r["status"] for r in rows], ["冲突", "已核实", "无独立证据", "无独立证据"])

    def test_no_inheritance_conditions_or_extra_promises(self):
        plan, result = sample()
        plan["requestContract"]["requests"].append(capture_request([
            "若需要修改，先给我任务单。先出任务单并发送给客户。使用上述组件。"]))
        self.assertEqual(assess_request(plan, result)["counts"], {"无独立证据": 8})

    def test_workbook_identity_and_conflicting_readback(self):
        plan = dict(attachmentDigests=[dict(path="p", sha256="v1")],
                    parameterTables={"p": dict(sha256="v1", numbers={"表": {"C5": 8}})},
                    planV2=dict(unit="mm", features=[dict(id="bore", kind="circle")]),
                    drawingParameters=[dict(status="resolved", evidence=[dict(method="excel_cell", path="p",
                        sha256="v1", qualifier="exact", location="表", cell="C5", value=8)],
                        bindings=[dict(path="features.bore.geometry.diameter", unit="mm", value=8)])])
        attach_contract(plan, capture_request(["请按附件绘制零件图"]))
        result = dict(verified=True, geometryHandles=[["bore", "15"]], drawingReadback=dict(diameters=dict(bore=8)))
        row = assess_request(plan, result)["rows"][0]
        self.assertEqual(row["status"], "部分关联")
        self.assertIn("表!C5", row["records"][0])
        result["drawingReadback"]["diameters"]["bore"] = 9
        self.assertEqual(assess_request(plan, result)["counts"], {"冲突": 1})
        plan["attachmentDigests"][0]["sha256"] = "v2"
        self.assertEqual(assess_request(plan, result)["counts"], {"无独立证据": 1})
