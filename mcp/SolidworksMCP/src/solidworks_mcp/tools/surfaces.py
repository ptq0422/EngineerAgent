"""Surface modeling, seam measurement and ray-traced render tools."""

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from ..adapters.component_identity import ComponentReference
from .input_compat import CompatInput
from .tool_boundary import normalize_input, require_capability, require_success, with_tool_boundary


Frame = Literal["sketch", "part", "assembly"]


class LiveGeometryInput(CompatInput):
    document: str
    mode: Literal["mesh", "face", "edge", "vertex", "sketch"]
    reference: str | None = None
    point: tuple[FiniteFloat, FiniteFloat, FiniteFloat] | None = None


class TransformPointsInput(CompatInput):
    source: Frame
    target: Frame
    points_mm: list[tuple[FiniteFloat, FiniteFloat, FiniteFloat]] = Field(min_length=1)
    sketch: str | None = Field(default=None, min_length=1, description="Required exactly when source or target is sketch. Use the actual current sketch name.")
    component: ComponentReference | str | None = Field(default=None, description="Unique part instance or absolute reference path in the active assembly")

    @model_validator(mode="after")
    def frames(self):
        if self.source == self.target:
            raise ValueError("Choose two different frames.")
        frames = {self.source, self.target}
        if ("sketch" in frames) != bool(self.sketch):
            raise ValueError("Provide sketch exactly when converting sketch coordinates.")
        if "assembly" in frames and not self.component:
            raise ValueError("Assembly coordinates require a component.")
        return self


class BoundaryCurve(CompatInput):
    sketch: str | None = Field(default=None, min_length=1)
    edge_id: str | None = Field(default=None, pattern=r"^E[1-9]\d*$")
    point_mm: tuple[float, float, float] | None = Field(default=None, description="Optional model-space pick point on the sketch curve")

    @model_validator(mode="after")
    def one_reference(self):
        if bool(self.sketch) == bool(self.edge_id):
            raise ValueError("Supply exactly one sketch name or edge_id.")
        return self


class BoundarySurfaceInput(CompatInput):
    direction_1: list[BoundaryCurve] = Field(min_length=1)
    direction_2: list[BoundaryCurve] = Field(default_factory=list)

    @model_validator(mode="after")
    def enough_curves(self):
        if len(self.direction_1) + len(self.direction_2) < 2:
            raise ValueError("Supply at least two curves to define the boundary surface.")
        return self


class KnitInput(CompatInput):
    bodies: list[str] = Field(min_length=2)
    tolerance_mm: float = Field(default=0.01, gt=0, le=1)
    form_solid: bool = False
    merge_entities: bool = True

    @model_validator(mode="after")
    def distinct_bodies(self):
        if len({name.casefold() for name in self.bodies}) != len(self.bodies):
            raise ValueError("Supply distinct surface body names.")
        return self


class ImageInput(CompatInput):
    file_path: str = Field(min_length=1, description="New absolute PNG output path")
    width: int = Field(default=1280, ge=128, le=4096)
    height: int = Field(default=960, ge=128, le=4096)


class RenderInput(ImageInput):
    samples: int = Field(default=32, ge=4, le=256)


class SeamInput(CompatInput):
    edge_id: str = Field(pattern=r"^E[1-9]\d*$", description="Live edge ID shared by both faces")
    samples: int = Field(default=15, ge=3, le=101)
    gap_mm: float = Field(default=0.01, gt=0, le=10)
    angle_deg: float = Field(default=0.5, gt=0, le=90)
    curvature_per_mm: float = Field(default=0.005, gt=0, le=10)


def blender_executable():
    configured = os.environ.get("SOLIDWORKS_BLENDER_EXE") or shutil.which("blender")
    if configured:
        return Path(configured).resolve(strict=True)
    for root, pattern in ((os.environ.get("ProgramFiles"), "Blender Foundation/Blender */blender.exe"),
                          (os.environ.get("LOCALAPPDATA"), "EngineerAgent/renderers/blender-*/blender.exe")):
        if root and (matches := sorted(Path(root).glob(pattern), reverse=True)):
            return matches[0]
    raise ValueError("Blender 4.5+ is required. Set SOLIDWORKS_BLENDER_EXE to its executable.")


async def render_active_model(adapter, request):
    target = Path(request.file_path)
    if not target.is_absolute() or target.suffix.lower() != ".png" or target.exists():
        raise ValueError("Give a new absolute PNG output path.")
    blender = blender_executable()
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        mesh, image = Path(folder) / "model.stl", Path(folder) / "render.png"
        result = await adapter.export_file(str(mesh), "stl")
        require_success(result, "Could not export the active SolidWorks model for rendering")
        if not mesh.is_file() or not mesh.stat().st_size:
            raise RuntimeError("SolidWorks produced no STL geometry for rendering.")
        script = Path(__file__).with_name("blender_studio.py")
        with (Path(folder) / "blender.log").open("w+b") as log:
            process = await asyncio.create_subprocess_exec(
                str(blender), "--background", "--factory-startup", "--python-exit-code", "1", "--python", str(script),
                "--", str(mesh), str(image), str(request.width), str(request.height), str(request.samples),
                stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=asyncio.subprocess.STDOUT,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
            try:
                await asyncio.wait_for(process.wait(), 540)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if process.returncode or not image.is_file() or not image.stat().st_size:
                log.seek(max(0, log.tell() - 1500))
                raise RuntimeError("Blender did not produce a render. " + log.read().decode("utf-8", errors="replace"))
        with image.open("rb") as source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
    return {"status": "success", "file_path": str(target), "renderer": "Blender Cycles", "material": "neutral plastic"}


async def register_surface_tools(mcp, adapter, config):
    mcp = with_tool_boundary(mcp)

    async def native(name, request):
        require_capability(adapter, "surface_operation", "This tool requires the native SolidWorks adapter.")
        result = await adapter.surface_operation(name, request.model_dump(exclude_none=True))
        require_success(result, name)
        return {"status": "success", **result.data}

    if os.getenv("ENGINEER_SW_LIVE") == "1":
        @mcp.tool()
        async def live_geometry(input_data: LiveGeometryInput) -> dict:
            """Read a native mesh, resolve a face or edge pick, or project a pick into an active sketch."""
            return await native("live_geometry", normalize_input(input_data, LiveGeometryInput))

    @mcp.tool()
    async def transform_points(input_data: TransformPointsInput) -> dict:
        """Convert XYZ points in mm between a planar sketch, its part and the root assembly.

        Use z=0 for points on the sketch plane. In an assembly supply component
        even for sketch-to-part conversions. Returns points_mm in input order.
        """
        return await native("transform_points", normalize_input(input_data, TransformPointsInput))

    @mcp.tool()
    async def create_boundary_surface(input_data: BoundarySurfaceInput) -> dict:
        """Create a native boundary sheet from ordered sketches or live edge IDs.

        Planar sketches default to an endpoint transformed into model space.
        Optional point_mm overrides the pick in model coordinates (mm).
        created_bodies contains only new sheets. surface_bodies lists all sheets.
        """
        return await native("create_boundary_surface", normalize_input(input_data, BoundarySurfaceInput))

    @mcp.tool()
    async def knit_surfaces(input_data: KnitInput) -> dict:
        """Knit named surface bodies within tolerance and report whether the operation formed a solid."""
        return await native("knit_surfaces", normalize_input(input_data, KnitInput))

    @mcp.tool()
    async def export_zebra_stripes(input_data: ImageInput) -> dict:
        """Export the active SolidWorks view with native zebra stripes, then restore its display state."""
        return await native("export_zebra_stripes", normalize_input(input_data, ImageInput))

    @mcp.tool()
    async def check_surface_g2(input_data: SeamInput) -> dict:
        """Sample a shared edge and report positional gap, tangent-plane angle and curvature-tensor difference."""
        return await native("check_surface_g2", normalize_input(input_data, SeamInput))

    @mcp.tool()
    async def render_photorealistic(input_data: RenderInput) -> dict:
        """Ray trace the active model with a neutral studio material in Blender Cycles. Requires Blender 4.5+."""
        return await render_active_model(adapter, normalize_input(input_data, RenderInput))
