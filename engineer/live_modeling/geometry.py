"""Per-revision face ranges and persistent references. Browser gets no COM ids."""
import asyncio
import base64
import json
import re
import struct
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, FiniteFloat, PositiveFloat
from typing import Literal


class Pick(BaseModel):
    mesh: UUID
    face: int = Field(ge=0)
    kind: Literal["face", "edge"]
    point: tuple[FiniteFloat, FiniteFloat, FiniteFloat]


class PickEdit(BaseModel):
    action: Literal["fillet", "chamfer", "hole", "boss", "pocket"]
    size: PositiveFloat = Field(description="圆角半径、倒角距离或圆直径，单位 mm")
    depth: PositiveFloat | None = Field(default=None, description="凸台或盲孔深度，省略表示通孔")


def store_mesh(folder, reply, previous=None):
    vertices = base64.b64decode(reply["vertices"], validate=True)
    faces = reply["faces"]
    ends = [row["end"] for row in faces]
    if not ends or len(vertices) != 36 * ends[-1] or any(a >= b for a, b in zip([0] + ends, ends)):
        raise ValueError("三角网格与面索引不一致")
    binary = struct.pack("<I", len(ends)) + struct.pack(f"<{len(ends)}I", *ends) + vertices
    if previous and (folder / (previous + ".bin")).read_bytes() == binary:
        return previous, faces
    key = uuid4().hex
    (folder / (key + ".bin")).write_bytes(binary)
    (folder / (key + ".faces.json")).write_text(json.dumps(faces), encoding="utf8")
    return key, faces


class Geometry:
    def __init__(self, part):
        self.part = part
        self.key = None
        self.faces = []
        self.latest = []

    async def read(self, mode, **kw):
        return await self.part.call("live_geometry", mode=mode, document=str(self.part.path), **kw)

    async def refresh(self):
        reply = await self.read("mesh")
        self.latest = reply.get("last_dimensions") or []
        # Keep early clicks valid only if the reopened B-rep has the same faces and triangles.
        cached = self.key if self.part.index < 0 and self.faces == reply["faces"] else None
        self.key, self.faces = await asyncio.to_thread(store_mesh, self.part.folder, reply, cached)
        self.part.mesh = self.key
        self.part.publish()

    def load(self, key):
        if self.key != key:
            path = self.part.folder / f"{key}.faces.json"
            self.faces = json.loads(path.read_text(encoding="utf8")) if key and path.exists() else []
            self.key = key if self.faces else None

    def resolve(self, pick):
        if pick.mesh.hex != self.part.mesh or self.key != self.part.mesh or pick.face >= len(self.faces):
            raise ValueError("模型已更新，请重新点选面或边")
        return dict(mode=pick.kind, point=list(pick.point), reference=self.faces[pick.face]["ref"])

    async def edit(self, params):
        edit = PickEdit.model_validate(params)
        pick = params["pick"]
        hit = await self.read(**pick)
        if edit.action in ("fillet", "chamfer"):
            op, key = ("add_fillet", "radius") if edit.action == "fillet" else ("add_chamfer", "distance")
            await self.part.guard()
            return await self.part.call(op, edge_names=[hit["id"]], **{key: edit.size})
        if pick["mode"] != "face" or hit["surface"] != "plane":
            raise ValueError("打孔或拉伸需要选择平面")
        if edit.action in ("boss", "pocket") and not edit.depth:
            raise ValueError("请指定深度")
        await self.part.guard()
        opened = await self.part.call("create_sketch", face_id=hit["id"])
        try:
            x, y, z = (await self.read("sketch", point=hit["point"]))["point"]
            if abs(z) > 0.01:
                raise ValueError("选点偏离草图平面")
            await self.part.guard()
            await self.part.call("add_circle", center_x=x, center_y=y, radius=edit.size / 2)
        finally:
            await self.part.guard()
            sketch = await self.part.call("exit_sketch")
        await self.part.guard()
        name = (sketch.get("sketch") or opened["sketch"])["name"]
        if edit.action == "boss":
            return await self.part.call("create_extrusion", sketch_name=name, depth=edit.depth)
        return await self.part.call("create_cut_extrude", sketch_name=name,
                                    depth=edit.depth or 1, end_condition="Blind" if edit.depth else "ThroughAll")


def quick_pick(text):
    """Only unambiguous one-operation commands bypass the model."""
    command = re.sub(r"\s+|毫米|mm", "", text.lower()).strip("。！")
    match = re.fullmatch(r"(?:给|在|把)?(?:这里|这条边|这个面|选中[的]?边)?(?:做|加|倒)?(圆角|倒角|r|c)(?:半径|为|r|=)?(\d+(?:\.\d+)?)", command)
    if match:
        return dict(action="fillet" if match[1] in ("圆角", "r") else "chamfer", size=float(match[2]))
    match = re.fullmatch(r"(?:在)?(?:这里|此处|这个面上)?(?:打|开|钻|创建)(?:一个|个)?(?:直径|[φø])(?:为)?(\d+(?:\.\d+)?)的?通孔", command)
    if match:
        return dict(action="hole", size=float(match[1]))
