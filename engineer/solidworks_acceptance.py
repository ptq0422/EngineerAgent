"""SolidWorks acceptance reads: interference, mass and dimensions, straight from COM.

Nothing here goes through the language model. Each operation opens the chosen
document, calls the same official COM wrappers the modelling tools use, and
returns numbers. Mass is normalised to kg / mm so a part read and a component
read fill the same table.
"""
import logging
from pathlib import Path

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from file_preview import solidworks_document
from sw_preview_session import PREVIEWS

logger = logging.getLogger(__name__)

OPERATIONS = {"components", "inspect", "interference", "mass", "dimensions"}
MOMENT_KEYS = ("Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz")
# IMassProperty::GetMomentOfInertia is a row-major 3x3 tensor in kg·m².
MOMENT_INDEX = {"Ixx": 0, "Iyy": 4, "Izz": 8, "Ixy": 1, "Ixz": 2, "Iyz": 5}


class SolidWorksAcceptanceRequest(BaseModel):
    path: str
    op: str
    component: str | None = None
    components: list[str] = Field(default_factory=list)
    include_hidden: bool = False


def _document_mass(props):
    """`get_mass_properties`' nested {value, units} reply as flat mm/kg numbers."""
    center = props.get("center_of_mass") or {}
    moments = props.get("moments_of_inertia") or {}
    return {
        "mass_kg": (props.get("mass") or {}).get("value"),
        "volume_mm3": (props.get("volume") or {}).get("value"),
        "surface_area_mm2": (props.get("surface_area") or {}).get("value"),
        "center_of_mass_mm": [center.get("x"), center.get("y"), center.get("z")],
        "moments_kg_mm2": {key: moments.get(key) for key in MOMENT_KEYS},
    }


def _component_mass(mass):
    """`inspect_component`'s mass section, with the inertia tensor in kg·mm²."""
    tensor = mass.get("moment_of_inertia")
    return {
        "mass_kg": mass.get("mass_kg"),
        "volume_mm3": mass.get("volume_mm3"),
        "surface_area_mm2": mass.get("surface_area_mm2"),
        "center_of_mass_mm": mass.get("center_of_mass_mm"),
        "moments_kg_mm2": {key: tensor[index] * 1e6 for key, index in MOMENT_INDEX.items()}
        if isinstance(tensor, list) and len(tensor) >= 9 else None,
    }


async def run_operation(body: SolidWorksAcceptanceRequest, service, tool):
    if body.op not in OPERATIONS:
        raise HTTPException(422, "不支持的验收操作。")
    path = Path(body.path)
    kind = path.suffix.casefold().removeprefix(".")
    if not path.is_absolute() or kind not in {"sldprt", "sldasm"}:
        raise HTTPException(422, "请选择工作区中的 SolidWorks 零件或装配体。")
    if not path.is_file():
        raise HTTPException(404, "找不到该 SolidWorks 文件，请刷新文件列表。")
    assembly = kind == "sldasm"
    if body.op == "interference" and not assembly:
        raise HTTPException(422, "干涉检查需要装配体（.sldasm）。")

    async def read(call):
        result = {"op": body.op, "path": str(path), "kind": kind,
                  "target": body.component if assembly else None}
        if body.op == "components":
            inventory = await call("list_components") if assembly else {}
            result["components"] = inventory.get("instances") or []
            return result
        if body.op == "interference":
            result["interference"] = (await call("check_interference", components=body.components,
                                                 include_hidden=body.include_hidden))["data"]
            return result
        if assembly and body.component:
            data = (await call("inspect_component", component=body.component,
                               include_mass=body.op in {"inspect", "mass"},
                               include_properties=body.op == "inspect",
                               include_dimensions=body.op in {"inspect", "dimensions"}))["data"]
            result.update(name=data.get("name"), file_path=data.get("file_path"),
                          mass=_component_mass(data["mass"]) if data.get("mass") else None,
                          properties=data.get("properties"), dimensions=data.get("dimensions"),
                          bounding_box_mm=data.get("bounding_box_mm"))
            return result
        if body.op in {"inspect", "mass"}:
            result["mass"] = _document_mass((await call("get_mass_properties"))["mass_properties"])
        if body.op == "inspect":
            result["properties"] = ((await call("get_custom_properties")).get("data") or {}).get("properties")
        if body.op in {"inspect", "dimensions"}:
            result["dimensions"] = (await call("list_model_dimensions")).get("data") or []
        return result
    if body.op == "inspect":
        async def inspect(call, folder):
            result = await read(call)
            return result, [result.get("file_path")]

        return await PREVIEWS.read(path, service, tool, ("inspect", body.component), inspect)
    async with solidworks_document(path, service, tool) as (call, _, _folder):
        return await read(call)
