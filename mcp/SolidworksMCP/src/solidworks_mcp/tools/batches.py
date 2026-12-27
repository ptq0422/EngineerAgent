"""Ordered, typed batches. Reuse the same bound tools and sketch naming session."""
from typing import Literal
from math import hypot, isfinite

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..adapters.modeling_scope import drawing_entities, modeling_batch, profile_before
from .tool_boundary import ToolOperationError
from .modeling import (AddFilletInput, CreateCutExtrudeInput, CreateExtrusionInput,
                       CreateReferencePlaneInput)
from .sketching import (AddArcInput, AddCircleInput, AddLineInput, AddRectangleInput,
                        AddSlotInput, AddSplineInput, CreateSketchInput)
from .topology import ListEdgesInput, ListFacesInput, ListRayHitsInput


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Entity(Input):
    tool: Literal["add_line", "add_circle", "add_arc", "add_rectangle", "add_spline", "add_slot"]
    params: dict = Field(description="Native tool input_data without wrapper, coordinates in sketch mm")
    node: str | None = None


class Entities(Input):
    entities: list[Entity] = Field(min_length=1)


class RoundedPolygon(Input):
    vertices: list[tuple[float, float]] = Field(
        min_length=3, max_length=64,
        description="Strictly convex polygon vertices in counterclockwise order, in sketch mm. "
                    "Use the same first vertex and order at every loft section.",
    )
    radius: float = Field(gt=0, description="Outward circular offset in mm. Produces tangent lines and vertex-centered arcs.")

    @field_validator("vertices")
    @classmethod
    def strictly_convex(cls, vertices):
        following = vertices[1:] + vertices[:1]
        for index, ((x, y), (u, v)) in enumerate(zip(vertices, following)):
            dx, dy = u - x, v - y
            next_index = (index + 1) % len(vertices)
            if hypot(dx, dy) < 1e-8:
                raise ValueError(f"Edge {index + 1} is degenerate. Use distinct vertices.")
            for j, (a, b) in enumerate(vertices):
                if j not in (index, next_index) and dx * (b - y) - dy * (a - x) <= 1e-8:
                    raise ValueError(f"Vertex {j + 1} must be strictly left of edge {index + 1} "
                                     "in a convex counterclockwise contour. Use explicit entities for concave profiles.")
        return vertices

    def entities(self):
        vertices = self.vertices
        following = vertices[1:] + vertices[:1]
        normals = []
        for ((x, y), (u, v)) in zip(vertices, following):
            dx, dy = u - x, v - y
            length = hypot(dx, dy)
            normals.append((dy / length, -dx / length))

        def offset(point, normal):
            return tuple(coordinate + self.radius * direction for coordinate, direction in zip(point, normal))

        rows = []
        for index, (vertex, end) in enumerate(zip(vertices, following)):
            x, y = offset(vertex, normals[index])
            u, v = offset(end, normals[index])
            next_x, next_y = offset(end, normals[(index + 1) % len(normals)])
            rows.extend((
                Entity(tool="add_line", params=dict(x1=x, y1=y, x2=u, y2=v)),
                Entity(tool="add_arc", params=dict(center_x=end[0], center_y=end[1], start_x=u, start_y=v,
                                                   end_x=next_x, end_y=next_y)),
            ))
        return rows


class SketchGeometry(Input):
    entities: list[Entity] | None = Field(default=None, min_length=1)
    rounded_polygon: RoundedPolygon | None = Field(default=None, description="Exact outward offset of a convex polygon.")

    @model_validator(mode="after")
    def one_geometry(self):
        if (self.entities is None) == (self.rounded_polygon is None):
            raise ValueError("Provide exactly one of entities and rounded_polygon.")
        return self

    def prepared(self):
        rows = self.rounded_polygon.entities() if self.rounded_polygon is not None else self.entities
        return prepare(rows)


class Extruded(Entities):
    sketch: CreateSketchInput
    feature: CreateExtrusionInput


class Cut(Entities):
    sketch: CreateSketchInput
    feature: CreateCutExtrudeInput


class Holes(Input):
    sketch: CreateSketchInput
    circles: list[AddCircleInput] = Field(min_length=1)
    feature: CreateCutExtrudeInput

    @model_validator(mode="after")
    def cutting(self):
        if any(c.construction for c in self.circles):
            raise ValueError("Hole profiles must be real circles")
        return self


class Section(SketchGeometry):
    plane: CreateReferencePlaneInput = Field(
        description="Section plane. A named reference with zero offset and zero angle is reused directly."
    )
    sketch_name: str = Field(min_length=1)


class Sections(Input):
    sections: list[Section] = Field(min_length=1)


class Fillets(Input):
    groups: list[AddFilletInput] = Field(min_length=1)

    @model_validator(mode="after")
    def selectors(self):
        for group in self.groups:
            if not group.edge_names:
                raise ValueError("Each fillet group needs explicit selectors")
            for selector in group.edge_names:
                kind, _, coords = selector.partition(":")
                try:
                    values = [float(value) for value in coords.split(",")]
                except ValueError:
                    values = []
                if kind.strip().lower() not in {"face_mm", "edge_mm"} or len(values) != 3 or not all(map(isfinite, values)):
                    raise ValueError("Use edge_mm:x,y,z or face_mm:x,y,z in each fillet group")
        return self


class Ray(ListRayHitsInput):
    node: str | None = None


class Rays(Input):
    rays: list[Ray] = Field(min_length=1)


class Geometry(Input):
    bodies: bool = True
    faces: ListFacesInput | None = None
    edges: ListEdgesInput | None = None


class State(Input):
    bodies: bool = False
    model: bool = True


_TYPES = {"add_line": AddLineInput, "add_arc": AddArcInput, "add_circle": AddCircleInput,
          "add_rectangle": AddRectangleInput, "add_slot": AddSlotInput, "add_spline": AddSplineInput}


def prepare(entities):
    rows = []
    for index, entity in enumerate(entities):
        schema = _TYPES[entity.tool]
        extra = entity.params.keys() - schema.model_fields.keys()
        if extra:
            raise ValueError(f"entities[{index}] unknown fields {sorted(extra)}")
        params = schema.model_validate(entity.params)
        if entity.tool in ("add_line", "add_rectangle") and None in (params.x1, params.x2, params.y1, params.y2):
            raise ValueError(f"entities[{index}] needs x1, y1, x2, y2")
        rows.append((entity.tool, params, entity.node))
    return rows


class Batch:
    def __init__(self, calls):
        self.calls = calls
        self.steps = []

    async def call(self, name, params=None, *, node=None, **kwargs):
        if params is not None:
            kwargs["input_data"] = params
        reply = await self.calls[name](**kwargs)
        if reply.get("status") != "success":
            completed = [s["node"] or s["tool"] for s in self.steps]
            raise ToolOperationError(f"Batch step {len(completed)+1} ({node or name}) failed. "
                               f"Completed {len(completed)}: {completed[-10:]}. "
                               f"Inspect partial changes before retry. {reply.get('message', reply)}",
                               data={"failed_index": len(completed), "failed_tool": name,
                                     "node": node, "completed": self.steps, "failure": reply})
        self.steps.append({"tool": name, "node": node, "result": reply})
        return reply

    async def draw(self, rows):
        with modeling_batch():
            token = drawing_entities.set(True)
            try:
                for name, params, node in rows:
                    await self.call(name, params, node=node)
            finally:
                drawing_entities.reset(token)

    async def profile(self, sketch, rows):
        opened = await self.call("create_sketch", sketch)
        await self.draw(rows)
        return (await self.call("exit_sketch")).get("sketch") or opened["sketch"]

    def result(self, **fields):
        return {"status": "success", "count": len(self.steps), "steps": self.steps, **fields}


def register_batch_tools(mcp):
    calls = mcp.native_calls

    @mcp.tool()
    async def add_sketch_entities(input_data: SketchGeometry) -> dict:
        """Draw mixed entities or an exact convex polygon offset in an open sketch. Returns ordered steps."""
        batch = Batch(calls)
        await batch.draw(input_data.prepared())
        return batch.result()

    async def build(data, tool, rows):
        batch = Batch(calls)
        if data.feature.sketch_name:
            raise ValueError("Set sketch.sketch_name only. The feature uses the actual closed sketch.")
        with modeling_batch():
            inventory = await calls["list_bodies"]() if "list_bodies" in calls else {}
            if tool == "create_cut_extrude":
                if inventory.get("status") != "success":
                    raise ToolOperationError(f"Could not verify solids before creating a cut profile: {inventory.get('message')}")
                if not inventory.get("bodies"):
                    raise ToolOperationError("No solid body to cut. Verify that the surfaces are closed and the knit formed a solid.")
            # Drawing an unconsumed sketch does not change solid geometry.
            sketch = await batch.profile(data.sketch, rows)
            feature = data.feature.model_copy(update={"sketch_name": sketch["name"]})
            token = profile_before.set(inventory.get("geometry_summary"))
            try:
                reply = await batch.call(tool, feature)
            finally:
                profile_before.reset(token)
        return {**reply, **batch.result(sketch=sketch)}

    @mcp.tool()
    async def create_extruded_profile(input_data: Extruded) -> dict:
        """Create sketch, draw entities and extrude the actual closed sketch. Returns sketch, extrusion, measured_change."""
        return await build(input_data, "create_extrusion", prepare(input_data.entities))

    @mcp.tool()
    async def create_cut_profile(input_data: Cut) -> dict:
        """Create sketch, draw entities and cut. Use feature.bodies for multi-body parts. Returns sketch and cut_extrude."""
        return await build(input_data, "create_cut_extrude", prepare(input_data.entities))

    @mcp.tool()
    async def create_hole_group(input_data: Holes) -> dict:
        """One parametric sketch of circles and a shared cut. Put depth and bodies under feature."""
        return await build(input_data, "create_cut_extrude", [("add_circle", c, None) for c in input_data.circles])

    @mcp.tool()
    async def create_section_profiles(input_data: Sections) -> dict:
        """Create ordered editable sections from entities or exact rounded polygons.

        A named plane with zero offset and zero angle is reused for its sketch.
        Other sections create a reference plane. Returns sections and sketch_names.
        """
        batch = Batch(calls)
        sections = []
        prepared = [s.prepared() for s in input_data.sections]
        for section, rows in zip(input_data.sections, prepared):
            definition = section.plane
            reference = definition.reference.strip()
            if reference and definition.offset == 0 and definition.angle == 0:
                plane = {"name": reference, "reference": reference, "reused": True}
            else:
                plane = (await batch.call("create_reference_plane", definition))["plane"]
            sketch = await batch.profile(CreateSketchInput(plane=plane["name"], sketch_name=section.sketch_name), rows)
            sections.append({"plane": plane, "sketch": sketch})
        return batch.result(sections=sections, sketch_names=[s["sketch"]["name"] for s in sections])

    @mcp.tool()
    async def apply_fillets(input_data: Fillets) -> dict:
        """Round groups in order. Use edge_mm:x,y,z or face_mm:x,y,z on surviving geometry. Each group resolves against the current model."""
        batch = Batch(calls)
        for group in input_data.groups:
            await batch.call("add_fillet", group)
        return batch.result()

    @mcp.tool()
    async def list_ray_hits_batch(input_data: Rays) -> dict:
        """Cast ordered rays against one model. rays[i].hits and rays[i].count correspond to input i."""
        batch = Batch(calls)
        hits = []
        for ray in input_data.rays:
            query = ListRayHitsInput(origin=ray.origin, direction=ray.direction)
            hits.append({**await batch.call("list_ray_hits", query, node=ray.node), "node": ray.node})
        return {"status": "success", "count": len(hits), "rays": hits}

    @mcp.tool()
    async def inspect_geometry(input_data: Geometry) -> dict:
        """Read solid envelopes plus requested topology. Pass faces={} or edges={} to include each paged query."""
        batch = Batch(calls)
        result = {}
        if input_data.bodies:
            result["body_report"] = await batch.call("list_bodies")
        for name in ("faces", "edges"):
            query = getattr(input_data, name)
            if query is not None:
                result[name] = await batch.call("list_" + name, query)
        return {"status": "success", **result}

    @mcp.tool()
    async def inspect_model_state(input_data: State) -> dict:
        """Read active document, configuration, sketch and rebuild state, optionally include measured body_report."""
        batch = Batch(calls)
        docs = (await batch.call("list_open_documents", active_only=True))["documents"]
        if len(docs) != 1 or not docs[0].get("is_active"):
            raise RuntimeError("No unique active document")
        result = {"status": "success", "document": docs[0]}
        if input_data.model:
            result["model_info"] = (await batch.call("get_model_info"))["model_info"]
        if input_data.bodies:
            result["body_report"] = await batch.call("list_bodies")
        return result
