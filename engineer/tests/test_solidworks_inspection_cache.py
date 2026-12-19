from contextlib import asynccontextmanager
import asyncio

from engineering_tasks import digest
from solidworks_tools import inspect_saved_models, save_inventory


def test_saved_inspection_batches_reads_and_reuses_only_matching_versions(tmp_path):
    first, second = (tmp_path / name for name in ("front.sldprt", "back.sldprt"))
    for path in (first, second):
        path.write_bytes(path.name.encode())
    events = []
    active = None

    @asynccontextmanager
    async def service(_):
        events.append("connect")
        token = object()
        yield token
        events.append("disconnect")

    async def tool(_, name, **arguments):
        nonlocal active
        if name == "list_open_documents":
            return {"documents": [{"path": active, "is_active": True}] if active else []}
        if name == "open_model":
            assert arguments["input_data"]["read_only"]
            active = arguments["input_data"]["file_path"]
            events.append(("open", active))
            return {"model": {"path": active, "was_open": False}}
        if name == "close_model":
            events.append(("close", active))
            active = None
            return {"status": "success"}
        events.append((name, active))
        if name == "list_bodies":
            return {"bodies": [{"name": "Body"}]}
        if name == "list_features":
            return {"features": [{"name": "Extrusion"}]}
        if name == "list_model_dimensions":
            return {"dimensions": [{"feature": arguments["input_data"].get("feature_name", "Extrusion"), "value_mm": 12}]}
        if name == "verify_model":
            return {"measured": {"solid_body_count": 1}}
        raise AssertionError(name)

    def request(path, sections, features=()):
        return {"reference": {"path": str(path), "digest": digest(path)}, "sections": sections,
                "dimension_features": features, "persist": True}

    async def check():
        data = tmp_path / "inventory"
        original = request(first, ["bodies", "features", "geometry"])
        dimensions = request(second, ["dimensions"], ["Extrusion"])
        results = await inspect_saved_models([original, dimensions], service, tool, inventory_folder=data)
        assert events.count("connect") == events.count("disconnect") == 1
        assert events.count(("open", str(first))) == events.count(("open", str(second))) == 1
        assert results[0]["geometry"] == {"solid_body_count": 1}
        assert results[1]["dimensions"][0]["feature"] == "Extrusion"

        events.clear()
        assert await inspect_saved_models([original, dimensions], service, tool, inventory_folder=data) == results
        assert events == []

        results = await inspect_saved_models([request(first, ["features", "geometry", "dimensions"], ["Extrusion"])],
                                             service, tool, inventory_folder=data)
        assert results[0]["geometry"] == {"solid_body_count": 1}
        assert events == ["connect", ("open", str(first)), ("list_model_dimensions", str(first)),
                          ("close", str(first)), "disconnect"]

        events.clear()
        first.write_bytes(b"new version")
        assert "error" in (await inspect_saved_models([original], service, tool, inventory_folder=data))[0]
        assert events == []
        await inspect_saved_models([request(first, ["geometry"])], service, tool, inventory_folder=data)
        assert ("verify_model", str(first)) in events

        await inspect_saved_models([request(first, ["dimensions"])], service, tool, inventory_folder=data)
        events.clear()
        result = await inspect_saved_models([request(first, ["dimensions"], ["EXTRUSION"])],
                                           service, tool, inventory_folder=data)
        assert result[0]["dimensions"][0]["value_mm"] == 12
        assert events == []

        result = await inspect_saved_models([request(first, ["dimensions"], ["Sketch1", "Sketch2"])],
                                           service, tool, inventory_folder=data)
        assert result[0]["dimensions"] == []
        assert result[0]["dimension_features_without_values"] == ["Sketch1", "Sketch2"]
        assert "errors" not in result[0]
        assert events == []

    asyncio.run(check())


def test_uncached_dimension_owners_share_one_scan_and_filter_before_limiting(tmp_path):
    part = tmp_path / "part.sldprt"
    part.write_bytes(b"model")
    reference = {"path": str(part), "digest": digest(part)}
    request = {"reference": reference, "sections": ["dimensions"],
               "dimension_features": ["SketchFound", "SketchMissing"], "persist": True}
    rows = [{"feature": "Other", "value_mm": i} for i in range(100)]
    rows.append({"feature": "SketchFound", "value_mm": 12})
    # Older full scans may have stored only the displayed rows. They cannot establish absence.
    save_inventory(reference, tmp_path, ("dimensions", None), (rows[:100], len(rows)))
    active = None
    scans = []
    connections = []

    @asynccontextmanager
    async def service(_):
        connections.append("connect")
        yield object()

    async def tool(_, name, **arguments):
        nonlocal active
        if name == "list_open_documents":
            return {"documents": [{"path": active, "is_active": True}] if active else []}
        if name == "open_model":
            active = arguments["input_data"]["file_path"]
            return {"model": {"path": active, "was_open": False}}
        if name == "close_model":
            active = None
            return {"status": "success"}
        if name == "list_model_dimensions":
            scans.append(arguments["input_data"])
            if len(connections) == 1:
                return {"status": "error", "message": "SolidWorks 尺寸读取失败"}
            return {"dimensions": rows}
        raise AssertionError(name)

    async def check():
        failed, = await inspect_saved_models([request], service, tool, inventory_folder=tmp_path)
        assert failed["errors"] == [
            {"section": "dimensions", "feature": feature, "error": "SolidWorks 尺寸读取失败"}
            for feature in request["dimension_features"]
        ]
        assert "dimension_features_without_values" not in failed
        result, = await inspect_saved_models([request], service, tool, inventory_folder=tmp_path)
        assert scans == [{}, {}]
        assert result["dimensions"] == [rows[-1]]
        assert result["counts"] == {"dimensions": 1}
        assert result["dimension_features_without_values"] == ["SketchMissing"]
        unfiltered = {**request, "dimension_features": []}
        result, = await inspect_saved_models([unfiltered], service, tool, inventory_folder=tmp_path)
        assert len(result["dimensions"]) == 100
        assert result["counts"] == {"dimensions": 101}
        assert connections == ["connect", "connect"]

    asyncio.run(check())
