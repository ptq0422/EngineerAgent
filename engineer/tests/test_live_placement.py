import asyncio
import base64
import io
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from PIL import Image

from live_modeling.agent import Turn
from live_modeling.document import Part
from live_modeling.geometry import Pick
from live_modeling.placement import Placement, plan, sketch_entities
from live_modeling.references import ReferenceImage, decode
from live_modeling.runtime import Request


TOP = dict(surface="plane", kind="face", point=[8, 5, 10], center=[0, 0, 10], normal=[0, 0, 1], face_id="F")
EDGE = dict(TOP, kind="edge", curve="line", direction=[-1,0,0], length_mm=100,
            point=[3,-40,10], start_mm=[50,-40,10], end_mm=[-50,-40,10])
OTHER = dict(TOP, point=[0,0,40], center=[0,0,40], normal=[0,0,-1], face_id="G")


def test_box_center_offset_and_projection():
    box = Placement(shape="box", width=60, height=40, depth=10, gap=5)
    s = plan(box, [TOP])
    assert s["origin"] == [0,0,15] and s["feature"] == dict(depth=10, merge_result=False)
    lines, reverse = sketch_entities(s, dict(point=[4,7,0], axes=[[0,1,0],[1,0,0],[0,0,-1]]))
    assert reverse and len(lines) == 4
    assert lines[0]["params"] == dict(x1=-16, y1=-23, x2=-16, y2=37)
    with pytest.raises(ValueError, match="不一致"):
        sketch_entities(s, dict(point=[0,0,5], axes=[[1,0,0],[0,1,0],[0,0,1]]))


def test_bridge_partition_and_gusset():
    s = plan(Placement(shape="cylinder", width=8, anchor="between"), [TOP, OTHER])
    assert s["feature"] == dict(depth=30, merge_result=True)
    s = plan(Placement(shape="box", width=8, depth=4, anchor="middle"), [TOP, OTHER])
    assert s["offset"] == 13 and not s["feature"]["merge_result"]
    with pytest.raises(ValueError, match="相向"):
        plan(Placement(shape="box", width=8, anchor="between"), [TOP, dict(OTHER, normal=TOP["normal"])])
    side = dict(TOP, normal=[1,0,0], point=[-10,7,12], center=[-10,0,12])
    s = plan(Placement(shape="gusset", width=6, height=8, depth=2), [TOP, side])
    assert s["polygons"] == [[[-10,0,10], [-4,0,10], [-10,0,18]]]
    assert s["feature"]["both_directions"]


def test_edge_array_and_multiple_points():
    s = plan(Placement(shape="hole", width=4, anchor="edge", count=5, v=6), [TOP, EDGE])
    assert [p for p,r in s["circles"]] == [[i,-34,10] for i in [-40,-20,0,20,40]]
    assert s["feature"]["end_condition"] == "ThroughAll"
    s = plan(Placement(shape="box", width=8, height=4, depth=5, anchor="edge", angle=90), [EDGE])
    assert s["polygons"][0][0] == pytest.approx([2,-44,10])
    s = plan(Placement(shape="cylinder", width=4, depth=3, anchor="points"), [TOP, EDGE])
    assert len(s["circles"]) == 2
    with pytest.raises(ValueError, match="同一个"):
        plan(Placement(shape="hole", width=4, anchor="points"), [TOP, OTHER])


def test_relative_profile_scales_and_closes():
    spec = Placement(shape="cut_polygon", width=30, outline=[(0,0),(3,0),(1,2),(0,0)])
    s = plan(spec, [TOP])
    assert s["polygons"] == [[[-15,-10,10],[15,-10,10],[-5,10,10]]]
    assert s["cut"]
    with pytest.raises(ValueError):
        plan(Placement(shape="polygon", width=20, depth=4, outline=[(1,1),(2,1),(1,1)]), [TOP])


def test_image_validation():
    with pytest.raises(ValueError, match="无效"):
        decode(ReferenceImage(name="bad", data="abcd"))
    with pytest.raises(ValueError):
        Request(user_id=uuid4(), action="send", images=[dict(name="f", data="a")]*5)


def test_image_with_selection_uses_cached_geometry_and_react(tmp_path, monkeypatch):
    async def scenario():
        part = Part(tmp_path, None, lambda *_: None)
        part.path.write_bytes(b"part")
        part.mesh = part.geometry.key = uuid4().hex
        part.geometry.faces = [dict(body="body", ref="private")]
        part.geometry.read = AsyncMock(return_value=TOP)
        await part.commit([], "", [])
        pick = Pick(mesh=part.mesh, face=0, kind="face", point=TOP["point"])
        await part.geometry.inspect(part.geometry.resolve(pick))
        part.geometry.build = AsyncMock(return_value={})
        part.guard = AsyncMock()
        part.save = AsyncMock()
        part.preview = AsyncMock(return_value=True)
        part.read_dimensions = AsyncMock(return_value=[])
        picture = io.BytesIO()
        Image.new("RGB", (30, 30), "blue").save(picture, format="PNG")
        img = ReferenceImage(name="ref.png", data=base64.b64encode(picture.getvalue()).decode())
        async def read(images, query, **kwargs):
            assert images[0]["image"].startswith("/9j/")
            return [dict(detail="width 26", status="observed")]
        async def react(query, prompt, *tools, **kwargs):
            assert "width 26" in prompt and "private" not in prompt and img.data not in prompt
            tool = next(t for t in tools if t.name == "place_relative")
            return await tool.invoke(dict(shape="box", width=26, depth=3))
        monkeypatch.setattr("live_modeling.references.read_visual_sources", read)
        monkeypatch.setattr("live_modeling.agent.run_react", react)
        await Turn(part, [pick], [img]).run("按参考图贴着这里放")
        assert part.geometry.read.await_count == 1 and part.geometry.build.await_count == 1
        assert part.head.steps[-1].params["width"] == 26
        assert img.data not in json.dumps(part.head.observations)
    asyncio.run(scenario())
