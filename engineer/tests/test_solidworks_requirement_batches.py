import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from starlette.exceptions import HTTPException

from solidworks_measurement_engine import measured_acceptance
from solidworks_requirement_plan import (_ask_analysis, partition_requirements, plan_solidworks_requirements,
                                         supported_requirements)


def coordinate_reply(value):
    return json.dumps(dict(defaults=dict(target="YNut", source_id="s"), conditions=[], orders=[], parameters=[
        dict(parameter="孔轴位置", observation=dict(kind="geometry", subject="螺母", reading="取孔轴坐标"),
             coordinates=dict(X=dict(specification="＋２", quote="X=＋２"),
                              Z=dict(specification=value, quote="Z=-6.5 mm")))]))


@pytest.mark.parametrize("value", ["−6.5 mm", "-6.5 mm", "－６．５ mm", "− 6.5 mm", -6.5])
def test_numeric_variants_keep_the_source_and_do_not_retry(value):
    reply = json.loads(coordinate_reply(value))
    row = reply["parameters"][0]
    row.update(row.pop("observation"))
    row["coordinates"] = dict(X="＋２", X_quote="X=＋２", Z=value, Z_quote="Z=-6.5 mm")
    model = AsyncMock(return_value=json.dumps(reply))
    with patch("solidworks_requirement_plan.run_react", model):
        draft = asyncio.run(_ask_analysis({}, ""))
    model.assert_awaited_once()
    table = supported_requirements(draft, {"s": dict(label="表", text="X=＋２ Z=−6.5 mm")})
    x, z = table["parameters"]
    assert x["rule"]["value"] == 2
    assert z["quote"] == "Z=−6.5 mm" and z["rule"]["value"] == -6.5
    assert measured_acceptance(z, dict(actual=-6.5, unit="mm"))["passed"] is True
    assert measured_acceptance(z, dict(actual=6.5, unit="mm"))["passed"] is False


@pytest.mark.parametrize("value", ["−6..5", "±6", "6±?", None])
def test_invalid_component_is_located_in_progress_correction_and_error(value):
    model = AsyncMock(return_value=coordinate_reply(value))
    progress = {}
    with patch("solidworks_requirement_plan.run_react", model), pytest.raises(HTTPException) as error:
        asyncio.run(_ask_analysis({}, "", progress=progress))
    assert model.await_count == 4
    correction = json.loads(model.await_args.args[0])["correction"]["fields"][0]
    assert correction in progress["detail"] and correction in error.value.detail
    assert all(s in correction for s in ["YNut", "孔轴位置", "轴 Z", value or "缺失"])


def test_missing_source_uses_only_unique_verbatim_quotes():
    data = json.loads(coordinate_reply("-6.5 mm"))
    del data["defaults"]["source_id"]
    sources = {"u1": dict(label="请求", text="X=＋２"),
               "ref1": dict(label="表", text="X=＋２ Z=-6.5 mm")}
    model = AsyncMock(return_value=json.dumps(data))
    with patch("solidworks_requirement_plan.run_react", model):
        draft = asyncio.run(_ask_analysis({"sources": sources}, ""))
    model.assert_awaited_once()
    assert [r.source_id for r in draft.parameters] == ["ref1", "ref1"]
    schema = model.await_args.kwargs["output_schema"]
    assert "defaults" in schema["required"]
    assert "source_id" in schema["$defs"]["MeasurementDefaults"]["required"]


def test_ambiguous_sources_require_all_repairs_even_after_twelve_rows():
    row = dict(parameter="主体包络 X 尺寸", axis="X", specification="80", quote="D29=80",
               observation=dict(kind="geometry", subject="主体包络", reading="沿 X 测量"))
    rows = [dict(row, target=f"Part{i}") for i in range(29)]
    data = dict(defaults={}, parameters=rows, conditions=[], orders=[])
    sources = {key: dict(label=key, text="D29=80") for key in ("ref1", "ref2")}
    partial = dict(repairs=[dict(section="parameters", index=i, rows=[dict(r, source_id="ref1")])
                            for i, r in enumerate(rows[:12])])
    model = AsyncMock(side_effect=[json.dumps(data), *([json.dumps(partial)] * 3)])
    with patch("solidworks_requirement_plan.run_react", model), pytest.raises(HTTPException) as error:
        asyncio.run(_ask_analysis({"sources": sources}, ""))
    query = json.loads(model.await_args.args[0])
    assert len(query["items"]) == len(query["correction"]["fields"]) == 29
    assert "值「80」" in query["correction"]["fields"][-1]
    assert "不能遗漏" in error.value.detail
    variants = query["schema"]["$defs"]["CompactMeasurement"]["anyOf"]
    assert all("source_id" in variant["required"] for variant in variants)


def test_three_corrections_keep_merged_rows_and_retry_only_pending_errors():
    def row(name, value):
        return dict(parameter=name, specification=value, quote="D29=80", subject="主体",
                    kind="geometry", reading="测量跨度", quantity="length", target="Beam")

    def repairs(*pairs):
        return json.dumps({"repairs": [dict(section="parameters", index=i, rows=[r]) for i, r in pairs]})

    data = dict(defaults=dict(source_id="s"), conditions=[], orders=[],
                parameters=[row("长度", "81"), row("宽度", "82")])
    payload = dict(sources={"s": dict(label="表", text="D29=80")},
                   batch=dict(kind="parts", parts=["Beam", "Other"]))
    model = AsyncMock(side_effect=[json.dumps(data),
                                  repairs((0, row("长度", "80")), (1, row("宽度", "82"))),
                                  '{"repairs":[]}', repairs((1, row("宽度", "80")))])
    with patch("solidworks_requirement_plan.run_react", model):
        draft = asyncio.run(_ask_analysis(payload, ""))
    assert [r.specification for r in draft.parameters] == ["80", "80"]
    assert draft.parameters[0].observation.subject == "主体"
    assert [[x["index"] for x in json.loads(c.args[0])["items"]] for c in model.await_args_list[1:]] == [[0, 1], [1], [1]]
    schema = model.await_args_list[0].kwargs["output_schema"]
    for variant in schema["$defs"]["CompactMeasurement"]["anyOf"]:
        assert "observation" not in variant["properties"]
        assert {"target", "subject", "reading", "kind"} <= set(variant["required"])


def test_batch_resume_and_assembly_ids(tmp_path):
    names = [f"Part{i}" for i in range(32)]
    calls = []
    active = peak = 0

    async def model(query, prompt, **options):
        nonlocal active, peak
        data = json.loads(query)
        if "batch" not in data:
            return json.dumps(dict(parts=names, assemblies=["Fixture"], conditions=[
                dict(parameter="长度单位", specification="mm", original="长度单位 mm 10")]))
        batch = data["batch"]
        key = batch["kind"], batch["parts"][0]
        calls.append(key)
        if key == ("parts", "Part4") and calls.count(key) == 1:
            raise HTTPException(503, "interrupted")
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(.002 if key[1] == "Part0" else 0)
        active -= 1
        kind = batch["kind"]
        if kind == "origins":
            assert "不需要运动分析" in prompt and "仅取静态安装初态" in prompt
            assert "不得因缺少运动参数而追问或写入 issues" in prompt
        rows = []
        for name in batch["parts"] if kind != "assembly" else ["Fixture"]:
            frame, label, spec = {"parts": ("part", "长度", "10"), "origins": ("assembly", "原点", "X=10，Z=10"),
                                  "assembly": ("assembly", "装配高度", "10")}[kind]
            assert ("quantity" in data["schema"]["$defs"]["Group"]["properties"]) == (kind == "origins")
            rows.append(dict(target=name, frame=frame, source_ids=["ref1"],
                             **({"quantity": 2} if kind == "origins" else {}),
                             items=[dict(parameter=label, specification=spec)]))
        return json.dumps(dict(groups=rows, conditions=[], issues=[]))

    async def analyze(workflow):
        return await plan_solidworks_requirements(
            "按资料建模", ["按资料建模"], references=[("表", "长度单位 mm 10")],
            search_standards=AsyncMock(return_value={"hits": []}), workflow=workflow,
            checkpoint_dir=tmp_path / workflow)

    with patch("solidworks_requirement_plan.run_react", model):
        with pytest.raises(HTTPException):
            asyncio.run(analyze("assembly"))
        static, motion = partition_requirements(asyncio.run(analyze("assembly")))
        import solidworks_parallel as parallel
        manifest = parallel.checklist_manifest(static, assemble=True)
        assert manifest["assembly"]["filename"] == "Fixture.sldasm"
        assert [part["quantity"] for part in manifest["parts"]] == [2] * len(names)
        assert peak == 3
        assert len([k for k in calls if k[0] == "parts"]) == 9
        rows = static["parameters"]
        assert [r["target"] for r in rows[:32]] == names
        assert [r["id"] for r in rows] == [f"P{i:03d}" for i in range(1, 66)]
        assert all(r["frame"] == "assembly" and r["specification"] == "X=10，Z=10" for r in rows[32:64])
        assert all("rule" not in r and "observation" not in r for r in rows)
        assert static["conditions"][0]["original"] == "长度单位 mm 10"
        assert not motion["parameters"] and rows[-1]["parameter"] == "装配高度"
        before = len(calls)
        upgraded = asyncio.run(analyze("parallel"))
        assert upgraded["dispatch"]["autoAssembly"]
        assert len(upgraded["parameters"]) == 65
        assert {k for k, _ in calls[before:]} == {"parts", "origins", "assembly"}


def test_conflicting_instance_counts_block_dispatch_without_extra_planning():
    import solidworks_parallel as parallel

    async def model(query, prompt, **options):
        data = json.loads(query)
        batch = data.get("batch")
        if not batch:
            return json.dumps(dict(parts=["A", "B"], assemblies=["Fixture"], conditions=[]))
        kind = batch["kind"]
        groups = []
        for part in batch["parts"]:
            for count in ([1, 2] if kind == "origins" and part == "A" else [1]):
                groups.append(dict(target=part, frame="part" if kind == "parts" else "assembly",
                                   source_ids=["ref1"], items=[dict(parameter="长度", specification="10 mm")],
                                   **({"quantity": count} if kind == "origins" else {})))
        return json.dumps(dict(groups=groups, conditions=[], issues=[]))

    with patch("solidworks_requirement_plan.run_react", model):
        table = asyncio.run(plan_solidworks_requirements(
            "按资料总装", ["按资料总装"], references=[("图纸.md", "A、B 10 mm")],
            search_standards=AsyncMock(return_value={"hits": []}), workflow="assembly"))
    with pytest.raises(HTTPException, match="A 的总装实例数量"):
        parallel.checklist_manifest(table, assemble=True)


@pytest.mark.parametrize("count", [10, 11])
def test_single_task_detects_large_document_without_repeating_part_analysis(count):
    names = [f"Piece{i}" for i in range(count)]
    calls = []

    async def model(query, prompt, **options):
        data = json.loads(query)
        batch = data.get("batch", {})
        kind = batch.get("kind", "single")
        calls.append(kind)
        if kind != "single":
            assert "当前工作流是总装建模" in prompt
        else:
            assert "单任务建模" in prompt
        groups = [dict(target=name, frame="part" if kind == "single" else "assembly",
                       source_ids=["ref1"], items=[dict(parameter="尺寸", specification="20 mm")],
                       **({"quantity": 1} if kind == "origins" else {}))
                  for name in batch.get("parts", names)]
        return json.dumps(dict(groups=groups, conditions=[], issues=[]))

    with patch("solidworks_requirement_plan.run_react", model):
        table = asyncio.run(plan_solidworks_requirements(
            "按附件单任务建模", ["按附件单任务建模"], references=[("清单.md", "、".join(names))],
            search_standards=AsyncMock(return_value={"hits": []}), workflow="part"))
    assert [r["target"] for r in table["parameters"] if r["frame"] == "part"] == names
    if count == 10:
        assert calls == ["single"] and "dispatch" not in table
    else:
        assert table["dispatch"]["autoAssembly"] and table["dispatch"]["parts"] == names
        assert calls.count("single") == 1 and "parts" not in calls and "assembly" in calls
