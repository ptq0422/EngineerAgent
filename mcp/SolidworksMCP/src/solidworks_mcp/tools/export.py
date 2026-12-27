"""Export tools for SolidWorks MCP Server.

Provides tools for exporting SolidWorks models to various formats including STEP, IGES,
STL, PDF, DWG, and image formats.
"""

import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Any, TypeVar
from uuid import uuid4

from fastmcp import FastMCP
from pydantic import BaseModel, Field

from ..adapters.base import SolidWorksAdapter
from .input_compat import CompatInput
from .tool_boundary import (
    UnsupportedOperationError,
    normalize_input,
    require_success,
    with_tool_boundary,
)

TInput = TypeVar("TInput", bound=BaseModel)


# Input schemas using Python 3.14 built-in types


class ExportFileInput(CompatInput):
    """Input schema for exporting files.

    Attributes:
        file_path (str): The file path value.
        format_type (str): The format type value.
    """

    file_path: str = Field(description="Full path for the exported file")
    format_type: str | None = Field(
        default=None,
        description=(
            "Not needed: the file extension sets the format; defaults to the "
            "tool's own format"
        ),
    )


class PartMesh(CompatInput):
    path: str
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration: str = Field(min_length=1)
    output: str


class PartMeshes(CompatInput):
    parts: list[PartMesh] = Field(min_length=1, max_length=6)


async def export_mesh_batch(adapter, parts):
    """Export isolated copies in order, keeping the session and restoring the original document."""
    previous = require_success(await adapter.list_open_documents(active_only=True)).data or []
    rows = []
    try:
        with TemporaryDirectory(prefix="sw-mesh-", ignore_cleanup_errors=True) as folder:
            for item in parts:
                source, target = Path(item.path), Path(item.output)
                copy = Path(folder) / (uuid4().hex + ".sldprt")
                try:
                    if (source.suffix.lower() != ".sldprt" or target.suffix.lower() != ".stl"
                            or not source.is_absolute() or not target.is_absolute()
                            or target.exists() or target.is_symlink()):
                        raise ValueError("Expected an absolute part path and a new STL destination")
                    shutil.copyfile(source, copy)
                    with copy.open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != item.digest:
                            raise ValueError("Part version changed")
                    opened = require_success(await adapter.open_model(str(copy), read_only=True)).data
                    try:
                        if opened.configuration != item.configuration:
                            raise ValueError("Part configuration changed")
                        result = require_success(await adapter.export_file(str(target), "stl", mesh_frame=True))
                        frame = (result.data or {}).get("mesh_frame") or {}
                        if Path(frame.get("path", "")) != copy or frame.get("configuration") != item.configuration:
                            raise ValueError("Could not identify the exported coordinate frame")
                    finally:
                        require_success(await adapter.close_model(save=False, file_path=str(copy)))
                    rows.append({"digest": item.digest, "configuration": item.configuration,
                                 "output": str(target), "box": frame["bounding_box_mm"]})
                except Exception as exc:
                    rows.append({"error": str(exc)[:250]})
    finally:
        if previous:
            original = previous[0].get("path") or previous[0].get("title")
            if original:
                await adapter.activate_document(original)
    return {"status": "success", "meshes": rows}


class ExportStlInput(ExportFileInput):
    mesh_frame: bool = Field(default=False, description="Include active part configuration and local bounds in mm")


class ExportImageInput(CompatInput):
    """Input schema for exporting images.

    Attributes:
        file_path (str | None): The file path value.
        format (str | None): The format value.
        format_type (str): The format type value.
        height (int): The height value.
        image_format (str | None): The image format value.
        model_path (str | None): The model path value.
        orientation (str | None): The orientation value.
        output_path (str | None): The output path value.
        resolution (str | None): The resolution value.
        view_orientation (str): The view orientation value.
        width (int): The width value.
    """

    file_path: str | None = Field(
        default=None, description="Full path for the exported image"
    )
    output_path: str | None = Field(default=None, description="Alternative output path")
    model_path: str | None = Field(default=None, description="Path to the model file")
    format_type: str = Field(
        default="jpg", description="Image format (jpg, png, bmp, tiff)"
    )
    format: str | None = Field(default=None, description="Alternative format field")
    image_format: str | None = Field(default=None, description="Image format alias")
    width: int = Field(default=1920, description="Image width in pixels")
    height: int = Field(default=1080, description="Image height in pixels")
    resolution: str | None = Field(default=None, description="Resolution alias")
    view_orientation: str = Field(
        default="isometric",
        description="View orientation (front, top, right, isometric, current)",
    )
    orientation: str | None = Field(
        default=None, description="Alternative orientation field"
    )

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the export image input.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.file_path is None:
            self.file_path = self.output_path
        if self.image_format is not None:
            self.format_type = self.image_format.lower()
        if self.resolution and "x" in self.resolution.lower():
            width, height = self.resolution.lower().split("x", 1)
            self.width = int(width)
            self.height = int(height)


def _file_input(input_data: Any, format_type: str) -> Any:
    """Fill ``format_type`` with the tool's own format when it was left out.

    The file extension decides the format; the adapter is still told which
    format the tool exports.
    """
    if not isinstance(input_data, ExportFileInput) or input_data.format_type:
        return input_data
    return input_data.model_copy(update={"format_type": format_type})


async def register_export_tools(
    mcp: FastMCP, adapter: SolidWorksAdapter, config: dict[str, Any]
) -> int:
    """Register export tools with FastMCP.

    Registers comprehensive file export tools for SolidWorks automation supporting multiple
    industry-standard formats including neutral CAD formats, manufacturing formats, and
    documentation outputs.

    Args:
        mcp (FastMCP): The mcp value.
        adapter (SolidWorksAdapter): Adapter instance used for the operation.
        config (dict[str, Any]): Configuration values for the operation.

    Returns:
        int: The computed numeric result.

    Example:
                        ```python
                        from solidworks_mcp.tools.export import register_export_tools

                        tool_count = await register_export_tools(mcp, adapter, config)
                        print(f"Registered {tool_count} export tools")
                        ```
    """
    mcp = with_tool_boundary(mcp)
    tool_count = 0

    @mcp.tool()
    async def export_step(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a STEP copy of the active document; it stays open on its own file.

        Use it to hand a model to another CAD system; it is the most widely read
        exchange format. SolidWorks picks the format from the file's extension, so end
        `file_path` in .step or .stp. Needs: an open, active part or assembly. Changes:
        writes the file, creating its folder and replacing a file already there; the
        open document is unchanged. Returns: `export` with `file_path` and `format`.

        Args:
            input_data: The export. `file_path` (ending in .step or .stp) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "step")
        file_path = input_data.file_path

        if hasattr(adapter, "export_step"):
            result = await adapter.export_step(input_data.model_dump())
        else:
            result = await adapter.export_file(file_path, "step")

        require_success(result, context="Failed to export STEP")
        if hasattr(adapter, "export_step"):
            return {
                "status": "success",
                "message": f"Exported to STEP format: {file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to STEP format: {file_path}",
            "export": {
                "file_path": file_path,
                "format": "STEP",
                "size_estimate": "Unknown",  # Would get actual file size
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def export_iges(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a IGES copy of the active document; it stays open on its own file.

        Use it only when the receiver can't read STEP; prefer `export_step`. SolidWorks
        picks the format from the file's extension, so end `file_path` in .igs or .iges.
        Needs: an open, active part or assembly. Changes: writes the file, creating its
        folder and replacing a file already there; the open document is unchanged.
        Returns: `export` with `file_path` and `format`.

        Args:
            input_data: The export. `file_path` (ending in .igs or .iges) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "iges")
        if hasattr(adapter, "export_iges"):
            result = await adapter.export_iges(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "iges")

        require_success(result, context="Failed to export IGES")
        if hasattr(adapter, "export_iges"):
            return {
                "status": "success",
                "message": f"Exported to IGES format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to IGES format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "IGES",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def export_part_meshes(input_data: PartMeshes) -> dict[str, Any]:
        """Export up to six versioned SolidWorks part copies to new STL files with local bounds."""
        return await export_mesh_batch(adapter, input_data.parts)

    @mcp.tool()
    async def export_stl(input_data: ExportStlInput) -> dict[str, Any]:
        """Write a STL copy of the active document; it stays open on its own file.

        Use it for 3D printing. An assembly is exported whole, with lightweight
        components resolved first. SolidWorks picks the format from the file's
        extension, so end `file_path` in .stl. Needs: an open, active part or assembly.
        Changes: writes the file, creating its folder and replacing a file already
        there; the open document is unchanged. Returns: `export` with `file_path` and
        `format`, plus `warning` when SolidWorks wrote the file without its STL options
        (bodies not merged into one file).

        Args:
            input_data: The export. `file_path` (ending in .stl) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "stl")
        if hasattr(adapter, "export_stl"):
            result = await adapter.export_stl(input_data.model_dump())
        elif getattr(input_data, "mesh_frame", False):
            result = await adapter.export_file(input_data.file_path, "stl", mesh_frame=True)
        else:
            result = await adapter.export_file(input_data.file_path, "stl")

        require_success(result, context="Failed to export STL")
        if hasattr(adapter, "export_stl"):
            return {
                "status": "success",
                "message": f"Exported to STL format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Exported to STL format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "STL",
                "use_case": "3D printing and rapid prototyping",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }
        if isinstance(result.data, dict) and result.data.get("mesh_frame"):
            reply["mesh_frame"] = result.data["mesh_frame"]
        if isinstance(result.data, dict) and result.data.get("warning"):
            reply["warning"] = result.data["warning"]
        return reply

    @mcp.tool()
    async def export_glb(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a binary glTF (GLB) copy of the active document; it stays open on its own file.

        Use it to hand a model to web viewers, Blender or AR/VR pipelines. Needs
        SolidWorks 2023 or newer, which added the glTF exporter. SolidWorks picks
        the format from the file's extension, so end `file_path` in .glb (binary
        glTF; .gltf writes the text form). Needs: an open, active part or assembly.
        Changes: writes the file, creating its folder and replacing a file already
        there; the open document is unchanged. Returns: `export` with `file_path`
        and `format`.

        Args:
            input_data: The export. `file_path` (ending in .glb or .gltf) is
                required; `format_type` is not needed: the file extension
                decides the format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "glb")
        result = await adapter.export_file(input_data.file_path, "glb")

        require_success(result, context="Failed to export GLB")
        return {
            "status": "success",
            "message": f"Exported to GLB (binary glTF) format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "GLB",
                "use_case": "Web viewers, Blender and AR/VR (SolidWorks 2023+)",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def export_pdf(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a PDF copy of the active document; it stays open on its own file.

        Use it to share a drawing; `generate_drawing_package` (drawing toolset) already
        saves a PDF with the drawing it creates. SolidWorks picks the format from the file's extension,
        so end `file_path` in .pdf. Needs: an open, active drawing (a part or assembly
        gives a PDF of the view). Changes: writes the file, creating its folder and
        replacing a file already there. Drawings hide model reference geometry
        before export and keep drawing annotations and section marks. Returns:
        `export` with `file_path` and `format`.

        Args:
            input_data: The export. `file_path` (ending in .pdf) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "pdf")
        if hasattr(adapter, "export_pdf"):
            result = await adapter.export_pdf(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "pdf")

        require_success(result, context="Failed to export PDF")
        if hasattr(adapter, "export_pdf"):
            return {
                "status": "success",
                "message": f"Exported to PDF format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to PDF format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "PDF",
                "use_case": "Documentation and sharing",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def export_dwg(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a DWG copy of the active document; it stays open on its own file.

        Use it to hand a drawing to AutoCAD users. SolidWorks picks the format from the
        file's extension, so end `file_path` in .dwg. Needs: an open, active drawing.
        Changes: writes the file, creating its folder and replacing a file already
        there; the open document is unchanged. Returns: `export` with `file_path` and
        `format`.

        Args:
            input_data: The export. `file_path` (ending in .dwg) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "dwg")
        if hasattr(adapter, "export_dwg"):
            result = await adapter.export_dwg(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "dwg")

        require_success(result, context="Failed to export DWG")
        if hasattr(adapter, "export_dwg"):
            return {
                "status": "success",
                "message": f"Exported to DWG format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to DWG format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "DWG",
                "use_case": "AutoCAD compatibility",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def export_image(input_data: ExportImageInput) -> dict[str, Any]:
        """Save a picture of the active model in a standard view, as PNG or JPG, at a chosen size.

        Use it to show a result, or to check a model's shape after a change. The view is
        set first (front, back, left, right, top, bottom, isometric, dimetric,
        trimetric, or current to keep the user's view). Needs: an open, active document.
        Changes: writes the image file, and turns the model to the view asked for.
        Returns: `data` with `file_path`, `format`, `dimensions` (the size written),
        `requested_dimensions` and `view`.

        Args:
            input_data: The image. `file_path` (or `output_path`) is needed; the
                format follows its extension. `width`/`height` (or `resolution` as
                "1920x1080") and `view_orientation` (isometric) have defaults.

        Returns:
            dict[str, Any]: The image written.
        """
        input_data = normalize_input(input_data, ExportImageInput)
        if hasattr(adapter, "export_image"):
            result = await adapter.export_image(input_data.model_dump())
            require_success(result, "Failed to export image")
            return {
                "status": "success",
                "message": f"Exported image: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }

        if hasattr(adapter, "export_file") and input_data.file_path:
            result = await adapter.export_file(  # type: ignore[assignment]
                input_data.file_path, input_data.format_type
            )
            require_success(result, "Failed to export image")
            return {
                "status": "success",
                "message": f"Exported image: {input_data.file_path}",
                "export": {
                    "file_path": input_data.file_path,
                    "format": input_data.format_type.upper(),
                    "dimensions": f"{input_data.width}x{input_data.height}",
                    "view": input_data.view_orientation,
                    "use_case": "Documentation and presentations",
                },
                "execution_time": result.execution_time,
            }

        raise UnsupportedOperationError(
            "Active adapter does not support export_image or "
            "export_file; no image was exported."
        )

    tool_count = 8  # Number of tools registered
    return tool_count
