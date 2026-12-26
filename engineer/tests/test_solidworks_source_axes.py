import asyncio
import json
from unittest.mock import AsyncMock

import solidworks_checklist as checklist
from solidworks_axes import sketch_coordinates
from solidworks_parallel import unit_requirements


def test_short_original_passes_through_without_location_or_sign_checks():
    sources = {"ref1": {"label": "设计.xlsx · 零件", "text": "H132=X=100"}}
    item = {"parameter": "孔位", "specification": "草图局部 X=-100", "original": "X=100"}
    run = AsyncMock(return_value=json.dumps(dict(groups=[dict(target="Bed", frame="part",
                    source_ids=["ref1"], items=[item])], conditions=[], issues=[])))
    draft = asyncio.run(checklist.ask({"sources": sources}, checklist.PROMPT, run))
    run.assert_awaited_once()
    fields = run.await_args.kwargs["output_schema"]["$defs"]["Item"]["properties"]
    assert set(fields) == set(item)
    assert all(field["type"] == "string" for field in fields.values())
    table = checklist.table(draft, sources)
    table["dispatch"] = {"parts": ["Bed"]}
    row, = unit_requirements(table, {"id": "Bed", "targets": ["Bed"]})["parameters"]
    assert row["original"] == "X=100"
    assert row["source"] == "设计.xlsx · 零件"
    assert "location" not in row


def test_standard_signed_plane_axes():
    assert sketch_coordinates("XY", (1, 2, 3)) == (1, 2, 3)
    assert sketch_coordinates("Top Plane", (1, 2, 3)) == (1, -3, 2)
    assert sketch_coordinates("右视基准面", (1, 2, 3)) == (-3, 2, 1)
