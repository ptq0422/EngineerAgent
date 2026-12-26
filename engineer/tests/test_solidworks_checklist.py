import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from starlette.exceptions import HTTPException

import solidworks_checklist as checklist
from solidworks_requirement_plan import (
    measurement_table,
    partition_requirements,
    plan_solidworks_requirements,
    refresh_static_rules,
    split_constraints,
)
from solidworks_requirement_acceptance import accept_required_parameters


def group(source="ref1"):
    return dict(
        target="Bed",
        frame="part",
        source_ids=[source],
        items=[dict(parameter="安装孔", specification="4 个 Ø12 贯通孔，四角分布", original="底板四角有4个直径12的贯通孔")],
    )


def test_design_prompt_and_schema_do_not_load_inspection_instructions():
    async def model(query, prompt, **kwargs):
        data = json.loads(query)
        assert "底板" in data["sources"]["ref1"]["text"]
        assert set(kwargs["output_schema"]["$defs"]["Item"]["properties"]) == {"parameter", "specification", "original"}
        assert all(k not in prompt for k in ("observation", "measurement_type", "quote", "calculations"))
        return json.dumps(dict(groups=[group()], issues=["孔距待确认"], conditions=[]))

    with patch("solidworks_requirement_plan.run_react", model):
        table = asyncio.run(
            plan_solidworks_requirements(
                "根据说明建模",
                ["根据说明建模"],
                references=[("底板.md", "底板四角有4个直径12的贯通孔")],
                search_standards=AsyncMock(return_value={"hits": []}),
                workflow="part",
            )
        )
    current, motion = partition_requirements(split_constraints(table))
    refresh_static_rules({"modelRequirements": current})
    assert not motion["parameters"]
    assert current["issues"] == ["孔距待确认"]
    (row,) = measurement_table(current)["parameters"]
    assert row["specification"] == "4 个 Ø12 贯通孔，四角分布"
    assert row["original"] == "底板四角有4个直径12的贯通孔"
    assert "rule" not in row and "quote" not in row and "底板.md" in row["source"]


def test_invalid_sources_and_omitted_parts_cannot_be_cached(tmp_path):
    for bad in (group("ref2"), group()):
        run = AsyncMock(return_value=json.dumps(dict(groups=[bad], conditions=[], issues=[])))
        with pytest.raises(HTTPException):
            asyncio.run(
                checklist.ask(
                    {"sources": {"ref1": {}}, "batch": {"kind": "parts", "parts": ["Bed", "B"]}},
                    checklist.PROMPT,
                    run,
                    checkpoint=tmp_path / "parts.json",
                )
            )
        assert not list(tmp_path.iterdir())


def inspect(tmp_path, model, *, changed=False):
    path = tmp_path / "Bed.SLDPRT"
    path.write_bytes(b"original")
    evidence = tmp_path / "ledger.json"
    parameters = [
        {
            "id": "P001",
            "parameter": "长度",
            "specification": "20 mm",
            "target": "Bed",
            "frame": "part",
            "checklist": True,
        }
    ]

    async def measure(requests, *args, **kwargs):
        (req,) = requests
        raw = {"model_path": str(path), "identity": {"model_info": {"configuration": "default"}}}
        if ("rays", None) in req["extra_queries"]:
            assert req["extra_queries"]["rays", None][0] == "list_ray_hits_batch"
            return [{**raw, "rays": [{"node": "ray-1", "status": "success", "hits": []}]}]
        assert req["isolated"] and {"mass", "geometry", "dimensions", "material", "features"} <= set(
            req["sections"]
        )
        assert req["extra_queries"]["topology", None][1]["input_data"] == {
            "bodies": True,
            "faces": {"limit": 2000},
            "edges": {"limit": 2000},
        }
        if changed:
            path.write_bytes(b"revised")
        return [{**raw, "geometry": {"bounding_box_mm": {"size": [20, 10, 5]}}}]

    with (
        patch("solidworks_requirement_acceptance.inspect_saved_models", measure),
        patch("solidworks_checklist_review.run_react", model),
    ):
        report = asyncio.run(
            accept_required_parameters(
                parameters, [path], None, None, inventory_folder=tmp_path, evidence_path=evidence
            )
        )
    return report[0], json.loads(evidence.read_text(encoding="utf8"))


def answer(*ids):
    return json.dumps({"decisions": [dict(requirement="P001", status="passed", readings=ids, reason="长度符合")]})


def test_review_gets_readonly_tools_and_can_request_measurement(tmp_path):
    async def model(query, prompt, *tools, **kwargs):
        assert "calculations" not in prompt
        assert json.loads(query)["inventory"][0]["readings"][0]["actual"] == 20
        actions = {t.name: t for t in tools}
        assert set(actions) == {"read_measurements", "measure_saved_model"}
        probe = actions["measure_saved_model"]
        assert "error" in await probe.func(model="2", requirements=["P001"])
        page = await probe.invoke(
            dict(model="1", requirements=["P001"], rays=[{"origin": [0, 0, 0], "direction": [0, 0, 1]}])
        )
        assert page["readings"][0]["role"] == "ray_hits"
        return answer("1.1", page["readings"][0]["id"])

    report, ledger = inspect(tmp_path, model)
    assert report["passed"] and len(report["evidence"]) == 2
    assert ledger["batches"] == 1 and ledger["models"]["1"]["raw"]["geometry"]
    assert ledger["models"]["1"]["readings"][-1]["role"] == "ray_hits"


@pytest.mark.parametrize("ids,changed", [([], False), (["1.99"], False), (["1.1"], True)])
def test_no_acceptance_without_real_current_measurements(tmp_path, ids, changed):
    row, _ = inspect(tmp_path, AsyncMock(return_value=answer(*ids)), changed=changed)
    assert row["status"] == "missing" and row["passed"] is None
    if changed:
        assert row["reasonCode"] == "version"


def test_direct_scalar_conflict_is_not_passed(tmp_path):
    row, _ = inspect(tmp_path, AsyncMock(return_value=answer("1.2")))
    assert row["status"] == "missing" and row["reasonCode"] == "conflict"


def test_assembly_and_part_scope_paging_and_truncation(tmp_path):
    part, assembly = tmp_path / "Bed.SLDPRT", tmp_path / "Fixture.SLDASM"
    for file in (part, assembly):
        file.write_bytes(b"saved")
    rows = [
        dict(id="P001", target="Bed", frame="part", parameter="侧面", specification="平面", checklist=True),
        dict(
            id="P002", target="Fixture", frame="assembly", parameter="实例", specification="Bed-1", checklist=True
        ),
    ]

    async def measure(requests, *args, **kwargs):
        _, asm = requests
        assert {"mass", "interference"} <= set(asm["sections"])
        assert {("assembly", None), ("mates", None)} <= set(asm["extra_queries"])
        assert asm["reference"]["dependencies"][0]["path"] == str(part)
        return [
            {
                "model_path": str(part),
                "topology": {
                    "faces": {
                        "truncated": True,
                        "faces": [{"id": "F1", "type": "plane", "normal": [1, 0, 0], "point_mm": [20, 0, 0]}],
                    }
                },
            },
            {"model_path": str(assembly), "assembly": {"instances": [{"name": "Bed-1"}]}},
        ]

    async def model(query, prompt, *tools, **kwargs):
        context = json.loads(query)
        key = context["requirements"][0]["id"]
        if key == "P001":
            assert set(context["models"]) == {"1"}
            data = await tools[0].invoke({"model": "1", "role": "face", "offset": 0})
            assert data["readings"][0]["actual"]["id"] == "F1"
            return answer(data["readings"][0]["id"])
        assert context["inventory"][0]["model"] == "2"
        return answer("2.1").replace("P001", "P002")

    with (
        patch("solidworks_requirement_acceptance.inspect_saved_models", measure),
        patch("solidworks_checklist_review.run_react", model),
    ):
        part_result, assembly_result = asyncio.run(
            accept_required_parameters(rows, [part, assembly], None, None, inventory_folder=tmp_path)
        )
    assert part_result["reasonCode"] == "incomplete" and part_result["passed"] is None
    assert assembly_result["passed"] and assembly_result["actual"] == {"name": "Bed-1"}


def test_global_context_does_not_take_ids_or_hide_local_coordinates():
    items = [
        ("图号及名称", "XS-842 双工位导向座"),
        ("特征范围", "只包含本表规定的特征，不添加倒角"),
        ("坐标", "左下角为原点，X 向右，Y 向上，底面 Z 为零"),
        ("外形尺寸", "长 X=264 mm，宽 Y=144 mm，板厚=24 mm"),
        ("坐标", "左孔中心 X=73 mm，Y=70 mm"),
    ]
    data = [dict(parameter=p, specification=s) for p, s in items]
    draft = checklist.Checklist(groups=[{**group(), "items": data}], conditions=[data[1]], issues=[])
    table = checklist.table(draft, {"ref1": {"label": "XS-842.xlsx"}})
    assert table["conditions"] == data[1:3]
    assert [(r["id"], r["parameter"]) for r in table["parameters"]] == [("P001", "外形尺寸"), ("P002", "坐标")]


def test_empty_decisions_retried_once(tmp_path):
    model = AsyncMock(side_effect=['{"decisions":[]}', answer("1.1")])
    row, ledger = inspect(tmp_path, model)
    assert row["passed"] and model.await_count == 2
    assert ledger["diagnosis"][-1]["retry"]
    assert "correction" in json.loads(model.await_args.args[0])


def test_persistent_omission_is_not_a_measurement_error(tmp_path):
    model = AsyncMock(return_value='{"decisions":[]}')
    row, _ = inspect(tmp_path, model)
    assert row["reasonCode"] == "decision_coverage" and row["passed"] is None
    assert model.await_count == 2
