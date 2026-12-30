"""Component acceptance mixin for PyWin32 SolidWorks operations.

``inspect_component`` reads one named component of the active assembly back
in a single call: identity, mass properties, file-level custom properties,
dimensions and bounding box. The component is resolved through the same
inventory ``io.py`` uses; every section reads from the component's own
``IModelDoc2`` (never by swapping the adapter's active document), and a
section that cannot be read is reported as ``None`` instead of failing the
whole inspection.
"""

from __future__ import annotations

import os
from typing import Any, cast

from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult
from ..component_identity import ComponentReference, resolve_component
from .documentation import (
    _is_folder,
    _owning_feature,
    _read_custom_property,
    _sequence,
    _strip_document_suffix,
)
from .feature_walk import walk_feature_tree
from .io import (
    _active_assembly_inventory,
    _box_from_metres,
    _dimension_reading,
)


def _component_mass(adapter: Any, doc: Any) -> dict[str, Any] | None:
    """One component document's mass properties, in mm/kg units.

    Follows ``get_mass_properties``' read order (``CreateMassProperty``
    first, ``GetMassProperties`` as the fallback) against ``doc`` instead of
    the active model.

    Args:
        adapter: The connected adapter, for its ``_attempt`` helper.
        doc: The component's flagged ``IModelDoc2`` dispatch.

    Returns:
        dict[str, Any] | None: ``mass_kg``, ``volume_mm3``,
        ``surface_area_mm2``, ``center_of_mass_mm`` and the optional
        ``moment_of_inertia`` (nine values, kg·m², about the centre of
        mass); ``None`` when neither API could be read.
    """
    if os.environ.get("ENGINEER_SW_PREVIEW") != "1":
        adapter._attempt(lambda: doc.ForceRebuild3(False), default=None)

    mass_props = adapter._attempt(
        lambda: doc.Extension.CreateMassProperty(), default=None
    )
    moment: list[float] | None = None
    if mass_props:
        volume = adapter._attempt(lambda: mass_props.Volume * 1e9, default=None)
        surface_area = adapter._attempt(
            lambda: mass_props.SurfaceArea * 1e6, default=None
        )
        mass = adapter._attempt(lambda: mass_props.Mass, default=None)
        center_of_mass: list[float] | None = None
        com = adapter._attempt(lambda: mass_props.CenterOfMass, default=None)
        if isinstance(com, (list, tuple)) and len(com) >= 3:
            center_of_mass = [com[0] * 1000, com[1] * 1000, com[2] * 1000]
        moi = adapter._attempt(
            lambda: mass_props.GetMomentOfInertia(0), default=None
        )
        if isinstance(moi, (list, tuple)) and len(moi) >= 9:
            moment = [float(v) for v in moi[:9]]
    else:
        # Fallback: GetMassProperties as attribute (tuple) or callable
        # (SW 2022), same shapes as io.get_mass_properties.
        gmp = adapter._attempt(
            lambda: adapter._get_attr_or_call(doc, "GetMassProperties"),
            default=None,
        )
        if not isinstance(gmp, (list, tuple)) or len(gmp) < 6:
            return None
        center_of_mass = [gmp[0] * 1000.0, gmp[1] * 1000.0, gmp[2] * 1000.0]
        volume = gmp[3] * 1e9
        surface_area = gmp[4] * 1e6
        mass = gmp[5]

    data: dict[str, Any] = {
        "mass_kg": mass,
        "volume_mm3": volume,
        "surface_area_mm2": surface_area,
        "center_of_mass_mm": center_of_mass,
    }
    if moment is not None:
        data["moment_of_inertia"] = moment
    return data


def _component_properties(adapter: Any, doc: Any) -> dict[str, dict[str, str]]:
    """The component document's file-level custom properties.

    Args:
        adapter: The connected adapter, for its helpers.
        doc: The component's flagged ``IModelDoc2`` dispatch.

    Returns:
        dict[str, dict[str, str]]: Name to ``{"value", "resolved"}``; empty
        when the manager cannot be read.
    """
    manager = adapter._attempt(
        lambda: _sw_type_info.flagged(
            doc.Extension.CustomPropertyManager(""), "ICustomPropertyManager"
        ),
        default=None,
    )
    props: dict[str, dict[str, str]] = {}
    if manager is None:
        return props
    names = adapter._attempt(
        lambda: adapter._get_attr_or_call(manager, "GetNames"), default=None
    )
    for name in _sequence(names):
        value, resolved = _read_custom_property(adapter, manager, str(name))
        props[str(name)] = {"value": value, "resolved": resolved}
    return props


def _component_dimensions(adapter: Any, doc: Any) -> list[dict[str, Any]]:
    """Every dimension of the component document, once each, in tree order.

    A compact version of ``list_model_dimensions`` bound to ``doc`` instead
    of the active model: the same feature walk, folder skip and display
    dimension chain, plus a converted ``value_mm`` / ``value_deg`` row key
    from the dimension's type.

    Args:
        adapter: The connected adapter, for its helpers.
        doc: The component's flagged ``IModelDoc2`` dispatch.

    Returns:
        list[dict[str, Any]]: ``full_name``, ``feature``, ``value``
        (document units), ``system_value`` (metres / radians), ``read_only``
        and ``value_mm`` or ``value_deg`` per dimension.
    """
    seen: set[str] = set()
    dims: list[dict[str, Any]] = []
    for item in walk_feature_tree(adapter, doc):
        if _is_folder(item.type_name):
            continue
        feat = _sw_type_info.flagged(item.feature, "IFeature")
        display = adapter._attempt(
            lambda f=feat: f.GetFirstDisplayDimension(), default=None
        )
        while display is not None:
            disp = _sw_type_info.flagged(display, "IDisplayDimension")
            dim = adapter._attempt(lambda d=disp: d.GetDimension2(0), default=None)
            if dim is not None:
                dim = _sw_type_info.flagged(dim, "IDimension")
                full_name = _strip_document_suffix(
                    adapter._attempt(lambda d=dim: d.FullName, default=None)
                )
                owner = _owning_feature(full_name) or item.name
                if full_name not in seen:
                    if full_name is not None:
                        seen.add(full_name)
                    system_value = adapter._attempt(
                        lambda d=dim: d.SystemValue, default=None
                    )
                    row: dict[str, Any] = {
                        "full_name": full_name,
                        "feature": owner,
                        "value": adapter._attempt(
                            lambda d=dim: d.Value, default=None
                        ),
                        "system_value": system_value,
                        "read_only": bool(
                            adapter._attempt(lambda d=dim: d.ReadOnly, default=False)
                        ),
                    }
                    if system_value is not None:
                        kind = adapter._attempt(
                            lambda d=dim: d.GetType(), default=None
                        )
                        reading = _dimension_reading(kind, float(system_value))
                        if reading["units"] == "mm":
                            row["value_mm"] = reading["value"]
                        elif reading["units"] == "deg":
                            row["value_deg"] = reading["value"]
                    dims.append(row)
            display = adapter._attempt(
                lambda f=feat, d=display: f.GetNextDisplayDimension(d), default=None
            )
    return dims


class SolidWorksAcceptanceMixin:
    """Read one assembly component back for acceptance checks."""

    @staticmethod
    def _adapter(obj: Any) -> Any:
        """Return the runtime adapter object for dynamic attribute access."""
        return cast(Any, obj)

    async def inspect_component(
        self,
        component: str | ComponentReference,
        include_mass: bool = True,
        include_properties: bool = True,
        include_dimensions: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Inspect one named component of the active assembly in one call.

        Resolves the instance through the live assembly inventory, opens its
        ``IModelDoc2`` via ``GetModelDoc2`` (a suppressed or lightweight
        component has none and is refused with a resolve hint), then reads
        the requested sections from that document. A section that cannot be
        read is ``None``; the rest of the inspection still returns.

        Args:
            component: Instance name (e.g. ``"bracket-1"``) or full file path.
            include_mass: Also read mass properties (rebuilds the component).
            include_properties: Also read file-level custom properties.
            include_dimensions: Also list the component document's dimensions.

        Returns:
            AdapterResult[dict[str, Any]]: ``name``, ``file_path``, ``title``,
            ``doc_path``, ``mass``, ``properties``, ``dimensions`` and
            ``bounding_box_mm`` (``min``/``max``/``size`` in mm).
        """
        adapter = self._adapter(self)

        def _inspect() -> dict[str, Any]:
            _model, _assembly, identity, inventory = _active_assembly_inventory(
                adapter
            )
            name, path, target = resolve_component(component, inventory, identity)
            adapter._attempt(
                lambda: _sw_type_info.flag_methods(target, "IComponent2"), default=0
            )
            doc = adapter._attempt(
                lambda: adapter._get_attr_or_call(target, "GetModelDoc2"),
                default=None,
            )
            if doc is None:
                raise ValueError(
                    f"组件文档不可用（{name} 可能被压缩或轻化），"
                    "请先在 SolidWorks 中还原该零部件"
                )
            doc_type = adapter._attempt(
                lambda: int(adapter._get_attr_or_call(doc, "GetType") or 0),
                default=0,
            )
            _sw_type_info.flag_doc(doc, doc_type or 0)

            data: dict[str, Any] = {
                "name": name,
                "file_path": path,
                "title": adapter._attempt(
                    lambda: adapter._get_attr_or_call(doc, "GetTitle"), default=None
                ),
                "doc_path": adapter._attempt(
                    lambda: adapter._get_attr_or_call(doc, "GetPathName"),
                    default=None,
                ),
                "mass": None,
                "properties": None,
                "dimensions": None,
                "bounding_box_mm": None,
            }
            if include_mass:
                data["mass"] = adapter._attempt(
                    lambda: _component_mass(adapter, doc), default=None
                )
            if include_properties:
                data["properties"] = adapter._attempt(
                    lambda: _component_properties(adapter, doc), default=None
                )
            if include_dimensions:
                data["dimensions"] = adapter._attempt(
                    lambda: _component_dimensions(adapter, doc), default=None
                )
            data["bounding_box_mm"] = _box_from_metres(
                adapter._attempt(lambda: target.GetBox(0), default=None),
                "component_box",
            )
            return data

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("inspect_component", _inspect),
        )
