"""Read-only AutoCAD drawing analysis workflow."""

from pathlib import Path

from starlette.exceptions import HTTPException


async def inspect_cad_workflow(
    service,
    tool,
    data_root: Path,
    source: Path,
    *,
    layer: str | None = None,
    object_type: str | None = None,
    max_entities: int = 5000,
    expected_digest: str | None = None,
    phase=None,
):
    """Inspect a DWG through AutoCAD without changing or saving it.

    The result is deliberately plain JSON data so the same analysis can feed
    the UI, a task record, or an Excel report in a later stage.
    """
    from agent_workflows import cad_source_copy, execute

    if not 1 <= max_entities <= 10_000:
        raise HTTPException(422, "只读分析的实体数量必须在 1 至 10000 之间。")

    async with cad_source_copy(service, tool, data_root, source, True, expected_digest) as (
        client,
        drawing,
        _staging,
        source_digest,
    ):
        path = drawing["path"]

        async def prepare(data):
            if phase:
                await phase("reading")
            units = await tool(client, "system_variable", drawing=path, name="INSUNITS")
            layers = await tool(client, "layer_list", drawing=path)
            return {
                **data,
                "unit_code": units["value"],
                "active_layer": layers.get("active"),
                "layers": layers.get("layers", []),
                "entities": [],
                "matched_count": 0,
                "truncated": False,
            }

        async def scan(data):
            catalog = await tool(
                client,
                "drawing_entity_catalog",
                drawing=path,
                layer=layer,
                object_type=object_type,
                limit=max_entities,
            )
            data["entities"] = catalog.get("entities", [])
            data["matched_count"] = catalog.get("matched_count", len(data["entities"]))
            data["truncated"] = bool(catalog.get("truncated"))
            return data

        async def validate(data):
            if phase:
                await phase("verifying")
            current_units = await tool(client, "system_variable", drawing=path, name="INSUNITS")
            if current_units["value"] != data["unit_code"]:
                raise HTTPException(502, "只读分析期间图纸单位发生变化。")
            if phase:
                await phase("closing")
            return {
                "source": str(source),
                "sourceName": source.name,
                "sourceDigest": source_digest,
                "unitCode": data["unit_code"],
                "activeLayer": data["active_layer"],
                "layers": data["layers"],
                "entities": data["entities"],
                "entityCount": len(data["entities"]),
                "matchedCount": data["matched_count"],
                "truncated": data["truncated"],
                "filters": {"layer": layer, "objectType": object_type},
                "readOnly": True,
            }

        result = await execute(
            "engineering_cad_inspect",
            {"source": str(source)},
            ("prepare", prepare),
            ("scan", scan),
            ("validate", validate),
        )
        return result
