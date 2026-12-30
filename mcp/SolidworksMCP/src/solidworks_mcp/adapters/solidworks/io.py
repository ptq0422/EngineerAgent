"""Model I/O mixin for PyWin32 SolidWorks operations."""

from __future__ import annotations

import math
import ntpath
import os
import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from ...utils.sw_dependencies import dependency_paths
from ...utils.document_identity import matches_document
from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult, AdapterResultStatus, MassProperties, SolidWorksModel
from ..component_identity import ComponentReference, is_full_path, resolve_component
from . import default_entities
from .com_utils import SAVE_AS_COPY, SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT, double_array, selection_count, string_array
from .configurations import (
    SPECIFY_CONFIGURATION,
    THIS_CONFIGURATION,
    configuration_scope,
)
from .configurations import _names as _configuration_names
from .configurations import _active as _active_configuration
from .face_selection import mate_entity_label
from .drawing_visibility import prepare_drawing_output

try:
    import pythoncom
    import win32com.client
    import win32com.client.dynamic as _dynamic
except ImportError:
    pythoncom = SimpleNamespace()
    win32com = SimpleNamespace(client=SimpleNamespace())
    _dynamic = SimpleNamespace(Dispatch=lambda *_a, **_kw: None)

_MATE_TYPES: dict[str, int] = {
    "coincident": 0,
    "concentric": 1,
    "perpendicular": 2,
    "parallel": 3,
    "tangent": 4,
    "distance": 5,
    "angle": 6,
    "lock": 16,  # swMateLOCK
}


_MATE_ALIGNMENTS: dict[str, int] = {
    "aligned": 0,
    "anti_aligned": 1,
    "closest": 2,
}

#: What each ``swAddMateError_e`` refusal means, and what to try.
#: Added in 2.2.0 (#264): why SolidWorks refused a mate, by swAddMateError_e.
_MATE_ERRORS: dict[int, str] = {
    2: "The two entities can't take this mate type.",
    3: "The alignment doesn't fit these entities; try alignment 'closest'.",
    4: "The selection is wrong for this mate: check both entities.",
    5: (
        "The mate conflicts with the mates already there (over-defined). A "
        "concentric mate's 'aligned' compares the cylinders' axis "
        "directions, which depend on how each feature was built and can flip "
        "the part against an earlier mate; try alignment 'closest'."
    ),
}


#: ``swDwgTemplates_e`` / ``swDwgPaperSizes_e`` values (read from swconst.tlb).
_SW_DWG_TEMPLATE_NONE = 13
_SW_DWG_PAPER_A_SIZE = 0
_SW_DWG_PAPERS_USER_DEFINED = 12


#: SolidWorks named views. The leading asterisk is part of the name and
#: ``CreateDrawViewFromModelView3`` rejects the name without it.
_NAMED_VIEWS: dict[str, str] = {
    "front": "*Front",
    "back": "*Back",
    "left": "*Left",
    "right": "*Right",
    "top": "*Top",
    "bottom": "*Bottom",
    "isometric": "*Isometric",
    "iso": "*Isometric",
    "trimetric": "*Trimetric",
    "dimetric": "*Dimetric",
    "current": "*Current",
}


#: Points to millimetres. Note schemas express text height in points.
_POINTS_TO_MM = 25.4 / 72.0


#: How far (mm) a note's top-left may sit from where it was asked for.
_NOTE_TOLERANCE_MM = 0.5


def _note_extent_mm(adapter: Any, note: Any) -> list[float] | None:
    """A note's ``[left, bottom, right, top]`` on the sheet, mm, or None."""
    flagged = _sw_type_info.flagged(note, "INote")
    raw = adapter._attempt(lambda: list(flagged.GetExtent()), default=None)
    if not raw or len(raw) < 5:
        return None
    return [round(float(v) * 1000.0, 2) for v in (raw[0], raw[1], raw[3], raw[4])]


# Added in 2.2.0 (#275).
def _note_top_left(
    adapter: Any, note: Any, annotation: Any, x: float, y: float
) -> list[float] | None:
    """Put a note's top-left corner at (x, y) mm, wherever it is anchored.

    ``IAnnotation.SetPosition`` puts the top-left there on SW 2026; on SW
    2024 the note was centred on the point instead and ran off the sheet
    (#275, fixed in 2.2.0). The note's extent is read back and the note moved by the
    difference, so it lands the same on both.

    Returns:
        list[float] | None: The note's extent after the move, mm; ``None``
        when it can't be read.
    """
    extent = _note_extent_mm(adapter, note)
    if extent is None:
        return None
    dx, dy = x - extent[0], y - extent[3]
    if abs(dx) <= _NOTE_TOLERANCE_MM and abs(dy) <= _NOTE_TOLERANCE_MM:
        return extent
    pos = adapter._attempt(lambda: list(annotation.GetPosition()), default=None)
    if not pos or len(pos) < 2:
        return extent
    adapter._attempt(
        lambda: annotation.SetPosition(
            float(pos[0]) + dx / 1000.0, float(pos[1]) + dy / 1000.0, 0.0
        ),
        default=None,
    )
    return _note_extent_mm(adapter, note)


def _payload(data: Any) -> dict[str, Any]:
    """Coerce a tool payload into a plain dict.

    The drawing tools hand the adapter either a ``model_dump()`` result or a
    raw dict, depending on the tool. Accept a Pydantic model too, so a direct
    adapter call from a test or script behaves the same as one through a tool.

    Args:
        data: A dict, a Pydantic model, or an object with attributes.

    Returns:
        dict[str, Any]: The payload as a dict; empty when nothing was given.
    """
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    dump = getattr(data, "model_dump", None)
    if callable(dump):
        return cast("dict[str, Any]", dump())
    return {key: value for key, value in vars(data).items() if not key.startswith("_")}


def _first(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """Return the first key present and not None.

    The drawing tools disagree on field names for the same thing — a model is
    ``model_path`` on one schema and ``model_file`` on another — so each
    adapter method accepts every spelling its callers use.

    Args:
        payload: The tool payload.
        *keys: Candidate key names, in priority order.
        default: Returned when no key is present.

    Returns:
        Any: The first value found, otherwise ``default``.
    """
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return default


def _drawing_view_items(adapter: Any, drawing: Any) -> Iterator[tuple[str, Any]]:
    """Enumerate views in sheet order, resolving only GetName2 on each dispatch."""
    sheets = adapter._attempt(lambda: drawing.GetViews(), default=None)
    if not isinstance(sheets, (list, tuple)):
        return

    for sheet in sheets:
        views = sheet if isinstance(sheet, (list, tuple)) else [sheet]
        for index, view in enumerate(views):
            # GetViews returns (sheet, view, view, ...) per sheet; entry 0 is
            # the sheet itself, not a drawing view.
            if index == 0 and isinstance(sheet, (list, tuple)):
                continue
            wrapped = adapter._attempt(lambda v=view: _dynamic.Dispatch(v), default=None)
            if wrapped is None:
                continue
            _sw_type_info.flag_members(wrapped, "GetName2")
            name = adapter._attempt(lambda w=wrapped: w.GetName2(), default=None)
            if name:
                yield str(name), wrapped


def _view_names(adapter: Any, drawing: Any) -> list[str]:
    """Return the drawing's view names, excluding sheet formats."""
    return [name for name, _ in _drawing_view_items(adapter, drawing)]


def _sheet_reading(adapter: Any, drawing: Any) -> tuple[Any, list[float] | None]:
    """The active sheet and its ``GetProperties2`` values, or None unread.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        drawing: The drawing document, flagged for ``IDrawingDoc``.

    Returns:
        tuple: The sheet (``ISheet``) and its properties: paper size, template,
        scale numerator and denominator, first angle, width and height (m).
    """
    sheet = adapter._attempt(
        lambda: _sw_type_info.flagged(drawing.GetCurrentSheet(), "ISheet"),
        default=None,
    )
    props = adapter._attempt(lambda: sheet.GetProperties2(), default=None)
    if isinstance(props, (list, tuple)) and len(props) >= 7:
        return sheet, [float(v) for v in props[:7]]
    return sheet, None


def _scale_text(props: list[float]) -> str:
    """A sheet's scale as ``"1:2"`` from its properties."""
    return f"{props[2]:g}:{props[3]:g}"


def _on_paper(adapter: Any, view: Any, props: list[float]) -> bool | None:
    """Whether a view's outline lies on the sheet's paper, or None unread.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        view: The placed view (``IView``), or None.
        props: The sheet's ``GetProperties2`` values; width and height in m.

    Returns:
        bool | None: True when the outline is inside the paper.
    """
    wrapped: Any = _as_com(adapter, view, "IView") if view is not None else None
    outline = adapter._attempt(lambda: wrapped.GetOutline(), default=None)
    if not (isinstance(outline, (list, tuple)) and len(outline) >= 4):
        return None
    x0, y0, x1, y1 = (float(v) for v in outline[:4])
    return x0 >= 0 and y0 >= 0 and x1 <= props[5] and y1 <= props[6]


def _component_transforms(adapter: Any, assembly: Any) -> dict[str, tuple[float, ...]]:
    """Snapshot every component's placement, for before/after comparison.

    ``IComponent2.Transform2`` is the component's position relative to the
    assembly root, as a ``MathTransform`` whose ``ArrayData`` is 16 doubles
    (a 3x3 rotation, a translation, and a scale). Comparing the snapshot
    before and after a mate is what distinguishes a mate that actually
    positioned geometry from one that SolidWorks accepted and ignored.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The ``IAssemblyDoc`` dispatch to snapshot.

    Returns:
        dict[str, tuple[float, ...]]: Component name to transform matrix.
        Components whose transform cannot be read are omitted rather than
        recorded as unchanged — an unreadable transform is not evidence of
        anything, and treating it as "same" would fake a passing comparison.
    """
    snapshot: dict[str, tuple[float, ...]] = {}
    for name, component in _component_pairs(adapter, assembly):
        if component is None:
            continue
        transform = adapter._attempt(lambda c=component: c.Transform2, default=None)
        if transform is None:
            continue
        data = adapter._attempt(lambda t=transform: t.ArrayData, default=None)
        if not isinstance(data, (list, tuple)):
            continue
        try:
            snapshot[name] = tuple(round(float(value), 9) for value in data)
        except (TypeError, ValueError):
            continue
    return snapshot


#: ``swFileLoadError_e.swFileWithSameTitleAlreadyOpen``: a document with the
#: same file name, from another folder, is already open.
_SAME_TITLE_ALREADY_OPEN = 65536


def _files_to_pack(source: Path, dependencies: list[Path], out_dir: Path) -> list[Path]:
    """The assembly and each file it uses, checked before anything is copied.

    Args:
        source: The assembly.
        dependencies: The files ``GetDependencies2`` listed.
        out_dir: The folder they are copied into, under their own names.

    Returns:
        list[Path]: The assembly first, then each dependency once.

    Raises:
        FileNotFoundError: A file is not on disk.
        ValueError: Two files share a name (renaming one would break the
            reference to it), or ``out_dir`` is a folder they are in.
    """
    files = [source]
    keys = {os.path.normcase(str(source))}
    for path in dependencies:
        if os.path.normcase(str(path)) not in keys:
            keys.add(os.path.normcase(str(path)))
            files.append(path)
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        raise FileNotFoundError(
            f"Files the assembly uses were not found on disk: {', '.join(missing)}. "
            "Nothing was copied."
        )
    by_name: dict[str, list[str]] = {}
    for f in files:
        by_name.setdefault(f.name.casefold(), []).append(str(f))
    clashes = [path for group in by_name.values() if len(group) > 1 for path in group]
    if clashes:
        raise ValueError(
            f"These files share a name and can't go in one folder: {', '.join(clashes)}. "
            "Nothing was copied."
        )
    target = os.path.normcase(str(out_dir.resolve()))
    if any(os.path.normcase(str(f.parent.resolve())) == target for f in files):
        raise ValueError(
            "target_dir holds the files being packed; choose another folder. "
            "Nothing was copied."
        )
    return files


def _open_or_find_assembly(adapter: Any, source: Path) -> Any:
    """Open the assembly, or use it when it is already open; never close anything.

    ``OpenDoc6`` returns nothing for a file that can't be opened, including
    when a document with the same file name is already open. The assembly
    itself, if open, is found by its path (``ISldWorks.GetOpenDocumentByName``)
    and used as it is, unsaved changes included.

    Args:
        adapter: A connected adapter.
        source: The assembly file.

    Returns:
        Any: The assembly's ``IModelDoc2``.

    Raises:
        RuntimeError: When it can neither be opened nor found open.
    """
    err, warn = _byref_int(), _byref_int()
    model = adapter.swApp.OpenDoc6(str(source), 2, 1, "", err, warn)
    if model is not None:
        return model
    model = adapter._attempt(
        lambda: adapter.swApp.GetOpenDocumentByName(str(source)), default=None
    )
    if model is not None:
        return model
    if err.value == _SAME_TITLE_ALREADY_OPEN:
        raise RuntimeError(
            f"another document named {source.name} is already open; close it, "
            "then pack again (nothing was closed)"
        )
    raise RuntimeError(f"OpenDoc6 failed err={err.value} warn={warn.value}")


#: ``swDimensionParamType_e`` (read from swconst.tlb, 2026): what
#: ``IDimension.GetType`` returns for a length and an angle. 2 is an integer
#: (a count); -1 unknown.
_DIMENSION_LINEAR = 0
_DIMENSION_ANGULAR = 1


def _dimension_reading(kind: Any, system_value: float) -> dict[str, Any]:
    """A dimension's value in the unit its type gives it.

    Args:
        kind: ``IDimension.GetType``'s value, or ``None`` when unreadable.
        system_value: ``IDimension.SystemValue``: metres, radians or a count.

    Returns:
        dict[str, Any]: ``value`` and ``units``: mm for a length, degrees for
        an angle, and the number with ``units: None`` for anything else.
    """
    if kind == _DIMENSION_LINEAR:
        return {"value": system_value * 1000.0, "units": "mm"}
    if kind == _DIMENSION_ANGULAR:
        return {"value": math.degrees(system_value), "units": "deg"}
    return {"value": system_value, "units": None}


class _ByrefFallback:
    """Stand-in for a byref VARIANT when pywin32 is unavailable.

    The callers' contract for a byref holder is "an object whose ``.value``
    the COM call fills in". Returning a bare ``0`` or ``""`` broke that: on any
    machine without pywin32 (Linux CI, mock runs) ``_read_material_name`` could
    never read its database out-parameter back, so it silently reported
    ``None``. This keeps the contract on both platforms.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: Any) -> bool:
        """Compare equal to the seeded value, so callers can treat it as one."""
        if isinstance(other, _ByrefFallback):
            return bool(self.value == other.value)
        return bool(self.value == other)

    def __hash__(self) -> int:
        """Hash as the seeded value."""
        return hash(self.value)

    def __bool__(self) -> bool:
        """Truthiness follows the seeded value."""
        return bool(self.value)

    def __repr__(self) -> str:
        """Show the seeded value for readable assertion output."""
        return f"_ByrefFallback({self.value!r})"


def _byref_bstr() -> Any:
    """Return a byref string VARIANT for a SolidWorks ``String`` out-parameter.

    Under forced late binding an omitted out-parameter raises "Parameter not
    optional", and ``pythoncom.Missing`` cannot be converted to a COM VARIANT,
    so pass ``VARIANT(VT_BYREF | VT_BSTR, "")`` and read ``.value`` afterwards
    (e.g. ``IPartDoc::GetMaterialPropertyName2``'s ``Database``; confirmed live
    on R2026x).

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback("")`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback("")
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_BSTR", 0)),
        "",
    )


def _find_components(
    adapter: Any, assembly: Any, names: list[str], *, members: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The named top-level components of ``assembly``, as ``IComponent2``.

    Args:
        adapter: The connected adapter.
        assembly: The ``IAssemblyDoc`` dispatch.
        names: Instance names, e.g. ``["bracket-1", "pin-1"]``.
        members: Only flag these methods for the matching components, when supplied.

    Returns:
        dict[str, Any]: Name to wrapped component, one per name.

    Raises:
        Exception: When the components can't be read, or a name isn't there
            (the message lists what the assembly holds).
    """
    components = adapter._attempt(lambda: assembly.GetComponents(True), default=None)
    if not isinstance(components, (list, tuple)):
        raise Exception("Could not read the assembly's components")

    found: dict[str, Any] = {}
    available = []
    requested = set(names)
    for component in components:
        wrapped = adapter._attempt(lambda c=component: _dynamic.Dispatch(c), default=None)
        if wrapped is None:
            continue
        name = adapter._attempt(lambda w=wrapped: w.Name2, default=None)
        if name:
            name = str(name)
            available.append(name)
            if name in requested:
                if members:
                    _sw_type_info.flag_members(wrapped, *members)
                else:
                    _sw_type_info.flag_methods(wrapped, "IComponent2")
                found[name] = wrapped

    missing = [n for n in names if n not in found]
    if missing:
        raise Exception(
            f"Component(s) not found: {', '.join(missing)}. "
            f"The assembly holds: {', '.join(available)}."
        )
    return found


def _component_state(adapter: Any, component: Any) -> dict[str, Any]:
    """Read what ``CompConfigProperties5`` sets, plus whether it is fixed."""
    visible = adapter._attempt(lambda: component.Visible, default=None)
    return {
        "fixed": adapter._attempt(lambda: bool(component.IsFixed()), default=None),
        "flexible": adapter._attempt(lambda: component.Solving == 1, default=None),
        "suppression": adapter._attempt(
            lambda: component.GetSuppression2(), default=None
        ),
        "visible": None if visible is None else visible == 1,
        "referenced_configuration": adapter._attempt(
            lambda: component.ReferencedConfiguration, default=None
        ),
        "exclude_from_bom": adapter._attempt(
            lambda: bool(component.ExcludeFromBOM), default=None
        ),
        "envelope": adapter._attempt(
            lambda: bool(component.IsEnvelope()), default=None
        ),
    }


def _apply_component_state(model, assembly, target, before, fixed, flexible, selection):
    def select():
        model.ClearSelection2(True)
        if not target.Select4(False, selection, False):
            raise ValueError("Could not select the component.")

    if fixed is not None and fixed != before["fixed"]:
        select()
        (assembly.FixComponent if fixed else assembly.UnfixComponent)()
    if flexible is not None and flexible != before["flexible"]:
        if any(before[key] is None for key in ("suppression", "visible", "exclude_from_bom", "envelope")):
            raise ValueError("Could not read the settings needed to change solving without affecting other properties.")
        select()
        config = before["referenced_configuration"] or ""
        applied = assembly.CompConfigProperties5(
            before["suppression"], int(flexible), before["visible"], bool(config),
            config, before["exclude_from_bom"], before["envelope"],
        )
        if not applied:
            raise ValueError("SolidWorks refused to change the solving mode; only a sub-assembly can be flexible.")


def _origin_distance_flip(names, entities, poses, distance):
    """Preserve the signed side of the support plane at the saved pose."""
    indices = [default_entities.default_index(entity) for entity in entities]
    i = indices.index(3)
    plane = indices[1-i]
    if plane not in (0, 1, 2) or not set(names) <= poses.keys():
        raise ValueError("Origin distance requires a default plane and readable component poses")
    point, base = poses[names[i]], poses[names[1-i]]
    # Front, Top, Right have local normals +Z, +Y, +X respectively.
    offset = 3 * (2 - plane)
    signed = sum((point[9+k] - base[9+k]) * base[offset+k] for k in range(3)) * 1000
    if not math.isclose(abs(signed), distance, abs_tol=1e-5):
        raise ValueError("Origin distance does not match the saved component positions")
    return signed < 0


def _select_component_origin(adapter, model, feature, component_name, append):
    """Select the component's origin point in assembly context, not the sketch feature."""
    sketch = _sw_type_info.flagged(feature, "IFeature").GetSpecificFeature2()
    points = _sw_type_info.flagged(sketch, "ISketch").GetSketchPoints2()
    if not points or len(points) != 1:
        raise LookupError(f"No unique origin point on {component_name}")
    manager = _sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")
    point = _sw_type_info.flagged(points[0], "ISketchPoint")
    if not point.Select4(append, manager.CreateSelectData()):
        raise LookupError(f"Cannot select the origin of {component_name}")


def _select_component_face(
    adapter: Any,
    model: Any,
    component: Any,
    component_name: str,
    point: list[float],
    append: bool,
    mate_type: str,
) -> list[float] | None:
    """Select the face of ``component`` at ``point`` (its part coordinates, mm).

    Only that component's faces are searched, so coincident surfaces of two
    parts (a pin in its hole) can't be confused.

    Args:
        adapter: The connected adapter.
        model: The active assembly document.
        component: The ``IComponent2`` dispatch.
        component_name: Its instance name, for messages.
        point: ``[x, y, z]`` mm on the face, in the component's part coordinates.
        append: Add to the current selection.

    Raises:
        Exception: When no face of the component lies at the point, or it
            won't select.
    """
    from .face_selection import FaceEdgeSelector

    selector = FaceEdgeSelector(adapter)
    axial = mate_type in {"concentric", "gear", "screw"} or (mate_type == "rack_pinion" and append)
    face, wall = selector.mate_face(selector.component_faces(component), point, axial)
    sel_mgr = _sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")
    select_data = adapter._attempt(lambda: sel_mgr.CreateSelectData(), default=None)
    handle = _sw_type_info.flagged(face.handle, "IEntity")
    if not adapter._attempt(lambda: handle.Select4(append, select_data), default=False):
        raise Exception(
            f"Failed to select the face of {component_name} at {list(point)} mm"
        )
    return wall


def _byref_int() -> Any:
    """Return a byref long VARIANT for a SolidWorks out-parameter.

    See :func:`_byref_bstr` for why ``pythoncom.Missing`` does not work.

    Returns:
        Any: A ``VARIANT(VT_BYREF | VT_I4, 0)``, or ``0`` when pywin32 is
        unavailable (test/mock environments).
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(0)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_I4", 0)), 0
    )


def _byref_variant() -> Any:
    """Return a byref VARIANT for an array/variant out-parameter.

    ``IModelDocExtension::GetWhatsWrong`` fills three of these (features,
    error codes, warning flags); confirmed live on R2026x that late binding
    accepts ``VARIANT(VT_BYREF | VT_VARIANT, None)`` and exposes the result on
    ``.value``. ``pythoncom.Missing`` is rejected ("can not be converted to a
    COM VARIANT").

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback(None)`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(None)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0))
        | int(getattr(pythoncom, "VT_VARIANT", 0)),
        None,
    )


def _byref_bool() -> Any:
    """Return a byref bool VARIANT (e.g. ``IFeature::GetErrorCode2(IsWarning)``).

    Returns:
        Any: The byref VARIANT, or a ``_ByrefFallback(False)`` without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(False)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_BOOL", 0)),
        False,
    )


def _byref_double() -> Any:
    """Return a byref double VARIANT for a SolidWorks ``Double`` out-parameter.

    ``IBody2::GetExtremePoint`` reports its point through three of these. See
    :func:`_byref_bstr` for why ``pythoncom.Missing`` does not work.

    Returns:
        Any: A ``VARIANT(VT_BYREF | VT_R8, 0.0)``, or a ``_ByrefFallback(0.0)``
        without pywin32.
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    if not callable(variant_ctor):
        return _ByrefFallback(0.0)
    return variant_ctor(
        int(getattr(pythoncom, "VT_BYREF", 0)) | int(getattr(pythoncom, "VT_R8", 0)),
        0.0,
    )


def _doc_type(adapter: Any) -> int | None:
    """Return the active document's type: 1 part, 2 assembly, 3 drawing.

    ``GetType`` is one of the members pywin32 late binding may expose as either
    a bound method or a plain value, so calling it directly returns ``None`` on
    some documents.  ``_get_attr_or_call`` handles both shapes.

    Args:
        adapter: A connected ``PyWin32Adapter``.

    Returns:
        int | None: The document type, or ``None`` when it cannot be read.
    """
    value = adapter._attempt(
        lambda: adapter._get_attr_or_call(adapter.currentModel, "GetType"),
        default=None,
    )
    return int(value) if isinstance(value, (int, float)) else None


def _payload_dict(data: Any) -> dict[str, Any]:
    """Coerce a tool payload into a plain dict.

    ``tools/analysis.py`` hands the adapter ``input_data.model_dump()``, but a
    direct call from a test or script may pass the model itself or nothing.

    Args:
        data: A dict, a Pydantic model, or ``None``.

    Returns:
        dict[str, Any]: The payload as a dict; empty when nothing was given.
    """
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    dump = getattr(data, "model_dump", None)
    if callable(dump):
        return cast("dict[str, Any]", dump())
    return {key: value for key, value in vars(data).items() if not key.startswith("_")}


def _interference_details(adapter: Any, interferences: Any) -> list[dict[str, Any]]:
    """Describe each interference: the components involved and the overlap.

    ``IInterference::Volume`` is in cubic metres and is converted to mm^3 to
    match every other volume this adapter reports.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        interferences: The sequence returned by ``GetInterferences``.

    Returns:
        list[dict[str, Any]]: One entry per interference. Empty when the
        sequence is absent, which is what SolidWorks returns for a clean
        assembly.
    """
    if not isinstance(interferences, (list, tuple)):
        return []

    details: list[dict[str, Any]] = []
    for item in interferences:
        wrapped = _as_com(adapter, item, "IInterference")
        if wrapped is None:
            continue

        volume_m3 = adapter._attempt(lambda w=wrapped: w.Volume, default=None)
        try:
            volume_mm3 = (
                round(float(volume_m3) * 1e9, 6) if volume_m3 is not None else None
            )
        except (TypeError, ValueError):
            volume_mm3 = None

        component_count = adapter._attempt(
            lambda w=wrapped: w.GetComponentCount(), default=None
        )
        # ``Components`` is a property, not a method. ``GetComponents()``
        # does not exist on IInterference and ``IGetComponents(n)`` rejects
        # its own documented argument with "Invalid number of parameters".
        raw_components = adapter._attempt(lambda w=wrapped: w.Components, default=None)

        names: list[str] = []
        if isinstance(raw_components, (list, tuple)):
            for component in raw_components:
                comp = _as_com(adapter, component, "IComponent2")
                if comp is None:
                    continue
                name = adapter._attempt(lambda c=comp: c.Name2, default=None)
                names.append(str(name) if name else "<unnamed>")

        details.append(
            {
                "components": names,
                "component_count": int(component_count)
                if component_count
                else len(names),
                "volume_mm3": volume_mm3,
            }
        )
    return details


def _component_pairs(adapter: Any, assembly: Any, *, require_readable: bool = False) -> list[tuple[str, Any]]:
    """Return an assembly's top-level components as ``(name, dispatch)``.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The assembly document, flagged for ``IAssemblyDoc``.

    Returns:
        list[tuple[str, Any]]: Component name and its ``IComponent2``
        dispatch. A component whose dispatch cannot be wrapped is reported
        as ``("<unnamed>", None)`` so callers still see the correct count.
    """
    components, read_error = adapter._attempt_with_error(lambda: assembly.GetComponents(True))
    if not isinstance(components, (list, tuple)):
        # Pywin32 may marshal an empty SAFEARRAY from GetComponents as None.
        # Confirm that case with IAssemblyDoc::GetComponentCount so a failed
        # inventory read cannot silently masquerade as an empty assembly.
        count, count_error = adapter._attempt_with_error(lambda: assembly.GetComponentCount(True))
        if isinstance(count, int) and not isinstance(count, bool) and count == 0:
            return []
        if require_readable:
            returned = "None" if components is None else f"{type(components).__name__} {components!r}"
            details = []
            if read_error is not None:
                details.append(f"GetComponents(True) raised {type(read_error).__name__}: {read_error}")
            else:
                details.append(f"GetComponents(True) returned {returned}")
            if count_error is not None:
                details.append(f"GetComponentCount(True) raised {type(count_error).__name__}: {count_error}")
            else:
                details.append(f"GetComponentCount(True) returned {count!r}")
            raise ValueError("Could not read the current assembly's component inventory. " + ". ".join(details))
        return []

    if read_error is not None:
        # Defensive: _attempt_with_error should return None when it raises, but
        # retain the failure if an adapter supplies both a value and an error.
        if require_readable:
            raise ValueError(
                "Could not read the current assembly's component inventory. "
                f"GetComponents(True) raised {type(read_error).__name__}: {read_error}"
            )
        return []

    pairs: list[tuple[str, Any]] = []
    for component in components:
        wrapped = _as_com(adapter, component, "IComponent2")
        if wrapped is None:
            pairs.append(("<unnamed>", None))
            continue
        name = adapter._attempt(lambda c=wrapped: c.Name2, default=None)
        if not name:
            name = adapter._attempt(lambda c=wrapped: c.GetPathName(), default=None)
        pairs.append((str(name) if name else "<unnamed>", wrapped))
    return pairs


def _component_inventory(adapter: Any, assembly: Any) -> list[tuple[str, str, Any]]:
    rows = []
    for name, component in _component_pairs(adapter, assembly, require_readable=True):
        path = adapter._attempt(lambda: adapter._get_attr_or_call(component, "GetPathName")) if component is not None else None
        rows.append(("" if name == "<unnamed>" or is_full_path(name) else name, str(path or ""), component))
    return rows


def _active_assembly(adapter: Any) -> tuple[Any, Any, str]:
    sync = getattr(adapter, "_sync_current_model_from_active", None)
    model = sync() if callable(sync) else adapter.currentModel
    if model is None or _doc_type(adapter) != 2:
        raise ValueError("The active SolidWorks document is not an assembly.")
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    identity = adapter._get_attr_or_call(model, "GetPathName") or adapter._get_attr_or_call(model, "GetTitle") or "(unknown assembly)"
    return model, assembly, identity


def _active_assembly_inventory(adapter: Any) -> tuple[Any, Any, str, list[tuple[str, str, Any]]]:
    model, assembly, identity = _active_assembly(adapter)
    return model, assembly, identity, _component_inventory(adapter, assembly)


def _component_names(adapter: Any, assembly: Any) -> list[str]:
    """Return the names of an assembly's top-level components.

    ``AddComponent*`` can return an object having added nothing, so the
    component list is the ground truth for whether an insert worked.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        assembly: The assembly document, flagged for ``IAssemblyDoc``.

    Returns:
        list[str]: Component names, empty when the assembly holds none.
    """
    return [name for name, _ in _component_pairs(adapter, assembly)]


def _as_com(adapter: Any, obj: Any, interface: str, *, members: tuple[str, ...] = ()) -> Any:
    """Wrap a raw dispatch and flag its methods for an interface.

    Objects handed back inside arrays (``GetViews`` and friends) arrive as raw
    ``PyIDispatch``.  Method flagging is a no-op on those, so every call
    against them raises until they are wrapped through ``dynamic.Dispatch``.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        obj: The raw dispatch.
        interface: Interface name, e.g. ``"IView"``.
        members: Flag only these methods when the caller knows which it needs.

    Returns:
        Any: The wrapped, flagged object, or ``None``.
    """
    wrapped = adapter._attempt(lambda: _dynamic.Dispatch(obj), default=None)
    if wrapped is None:
        return None
    if members:
        _sw_type_info.flag_members(wrapped, *members)
    else:
        adapter._attempt(
            lambda: _sw_type_info.flag_methods(wrapped, interface), default=None
        )
    return wrapped


# --- Document unit system -------------------------------------------------
# swUserPreferenceIntegerValue_e - values transcribed from swconst.tlb on a
# live SW 2026 (3DEXPERIENCE R2026x) install; the published API help does not
# print the integers and they are NOT the "obvious" small numbers.
#: swUserPreferenceStringValue_e: the default template for each new document.
_SW_DEFAULT_TEMPLATES = {"part": 8, "assembly": 9, "drawing": 10}

_SW_PREF_UNIT_SYSTEM = 263
_SW_PREF_UNITS_LINEAR = 47
_SW_PREF_UNITS_LINEAR_DECIMALS = 49
# swUserPreferenceOption_e.swDetailingNoOptionSpecified
_SW_PREF_OPTION_NONE = 0
# swUnitSystem_e.swUnitSystem_Custom
_SW_UNIT_SYSTEM_CUSTOM = 4

# unit-system token -> (swUnitSystem_e, swLengthUnit_e)
#   swUnitSystem_e: CGS=1 MKS=2 IPS=3 Custom=4 MMGS=5
#   swLengthUnit_e: swMM=0 swCM=1 swMETER=2 swINCHES=3 swFEET=4
_SW_UNIT_SYSTEMS: dict[str, tuple[int, int]] = {
    "mm": (5, 0),
    "cm": (1, 1),
    "m": (2, 2),
    "in": (3, 3),
    "ft": (4, 4),
}
# Accepted aliases normalised to the canonical token above.
_SW_UNIT_ALIASES: dict[str, str] = {
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "millimetre": "mm",
    "millimetres": "mm",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "in": "in",
    "inch": "in",
    "inches": "in",
    '"': "in",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "'": "ft",
}


def _normalise_unit_system(unit_system: str) -> str | None:
    """Map a user-supplied unit token onto a canonical key of ``_SW_UNIT_SYSTEMS``.

    Args:
        unit_system: e.g. ``"mm"``, ``"inch"``, ``"Millimeters"``.

    Returns:
        str | None: ``"mm" | "cm" | "m" | "in" | "ft"``, or ``None`` when
        the token is not recognised.
    """
    return _SW_UNIT_ALIASES.get((unit_system or "").strip().lower())


def _pref_int(adapter: Any, ext: Any, pref: int) -> int | None:
    """Read one ``IModelDocExtension`` integer user preference.

    Args:
        adapter: A connected adapter (for ``_attempt``).
        ext: The document's ``IModelDocExtension`` dispatch.
        pref: A ``swUserPreferenceIntegerValue_e`` value.

    Returns:
        int | None: The preference value, or ``None`` when the COM call
        fails or returns a non-numeric result.
    """
    value = adapter._attempt(
        lambda: ext.GetUserPreferenceInteger(pref, _SW_PREF_OPTION_NONE),
        default=None,
    )
    return int(value) if isinstance(value, (int, float)) else None


def _apply_unit_system(adapter: Any, model: Any, unit_system: str) -> dict[str, Any]:
    """Set a document's linear unit system and confirm it actually took.

    ``IModelDocExtension::SetUserPreferenceInteger`` accepts the
    ``swUnitSystem`` write and returns quietly even on builds where the
    document's unit system does not move (observed on SW 2026 / 3DEXPERIENCE
    against an assembly). The change is therefore verified by reading the
    *unit-system preference itself* (``swUnitSystem`` = slot 263) back after
    a rebuild - not the ``swUnitsLinear`` slot, which echoes whatever was
    written regardless of whether the document honoured it.

    For the ``mm`` / ``cm`` / ``m`` / ``in`` presets only ``swUnitSystem`` is
    set and the preset drives the linear unit. ``ft`` has no preset, so it is
    applied as ``swUnitSystem_Custom`` plus an explicit ``swUnitsLinear``.

    Args:
        adapter: A connected adapter.
        model: The ``IModelDoc2`` to modify.
        unit_system: Already-normalised token (key of ``_SW_UNIT_SYSTEMS``).

    Returns:
        dict[str, Any]: ``unit_system``; ``applied_unit_system`` /
        ``applied_length_unit`` (the swUnitSystem_e / swLengthUnit_e targets);
        ``observed_unit_system`` / ``observed_length_unit`` (what the document
        reports afterwards); ``set_call_ok`` (bool the COM call returned);
        and ``verified`` (``True`` only when the document's own unit-system
        preference now equals the target; ``None`` when it could not be read).

    Raises:
        Exception: When the extension is unavailable, or the readback shows
            the document did not adopt the requested unit system.
    """
    system_value, length_value = _SW_UNIT_SYSTEMS[unit_system]
    is_custom = system_value == _SW_UNIT_SYSTEM_CUSTOM
    ext = adapter._attempt(lambda: model.Extension, default=None)
    if ext is None:
        raise Exception("Document has no Extension; cannot set units")

    before_system = _pref_int(adapter, ext, _SW_PREF_UNIT_SYSTEM)
    before_linear = _pref_int(adapter, ext, _SW_PREF_UNITS_LINEAR)

    set_system_ok = adapter._attempt(
        lambda: ext.SetUserPreferenceInteger(
            _SW_PREF_UNIT_SYSTEM, _SW_PREF_OPTION_NONE, system_value
        ),
        default=None,
    )
    set_linear_ok: Any = None
    if is_custom:
        set_linear_ok = adapter._attempt(
            lambda: ext.SetUserPreferenceInteger(
                _SW_PREF_UNITS_LINEAR, _SW_PREF_OPTION_NONE, length_value
            ),
            default=None,
        )

    # Nudge SolidWorks to apply and to flag the document dirty.
    adapter._attempt(lambda: model.EditRebuild3(), default=None)
    adapter._attempt(lambda: model.GraphicsRedraw2(), default=None)
    adapter._attempt(lambda: model.SetSaveFlag(), default=None)

    after_system = _pref_int(adapter, ext, _SW_PREF_UNIT_SYSTEM)
    after_linear = _pref_int(adapter, ext, _SW_PREF_UNITS_LINEAR)

    if after_system is None:
        verified: bool | None = None
    else:
        verified = after_system == system_value
        if is_custom and verified:
            verified = after_linear == length_value

    result = {
        "unit_system": unit_system,
        "applied_unit_system": system_value,
        "applied_length_unit": length_value,
        "observed_unit_system": after_system,
        "observed_length_unit": after_linear,
        "unit_system_before": before_system,
        "length_unit_before": before_linear,
        "set_call_ok": bool(set_system_ok) if set_system_ok is not None else None,
        "set_linear_call_ok": (
            bool(set_linear_ok) if set_linear_ok is not None else None
        ),
        "verified": verified,
    }

    if verified is False:
        raise Exception(
            f"Unit system '{unit_system}' (swUnitSystem={system_value}) was not "
            f"adopted: SetUserPreferenceInteger returned {result['set_call_ok']!r}, "
            f"and the document still reports swUnitSystem={after_system}, "
            f"swUnitsLinear={after_linear} (was {before_system}/{before_linear})."
        )

    return result


# --- Open-document enumeration ------------------------------------------
_DOC_TYPE_NAMES: dict[int, str] = {1: "Part", 2: "Assembly", 3: "Drawing"}

# --- Multibody / drawing detailing -------------------------------------
# swBodyType_e.swSolidBody
_SW_SOLID_BODY = 0
# swAutoInsertCenterMarkTypes_e - bitmask for IView::AutoInsertCenterMarks2
_SW_CM_TYPE_HOLE = 1
_SW_CM_TYPE_FILLET = 2
_SW_CM_TYPE_SLOT = 4
# swCenterMarkStyle_e.swCenterMark_Single
_SW_CM_STYLE_SINGLE = 2

# swAnnotationType_e.swCenterMarkSym — annotation type value for centre-mark
# annotations auto-inserted by IView::AutoInsertCenterMarks2. There is no
# member literally named "swAnnotationCenterMark" in swAnnotationType_e; that
# name was a guess and 17 is actually swWeldBeadSymbol, which would have
# reproduced the 0/0/0 bug on drawings with no weld beads (and silently
# miscounted weld bead symbols as centre marks on drawings that have any).
# Value confirmed against the published swconst enum (swAnnotationType_e):
# https://help.solidworks.com/2026/english/api/swconst/SolidWorks.Interop.swconst~SolidWorks.Interop.swconst.swAnnotationType_e.html
_SW_ANNOTATION_CENTER_MARK = 13


def _variant_array(element_vt: int, values: Any) -> Any:
    """Wrap a Python sequence as a SAFEARRAY VARIANT for a SolidWorks call.

    pywin32 late binding otherwise unpacks a bare list into positional
    arguments, so SolidWorks array parameters (``CreateSaveBodyFeature``'s
    bodies/paths, sketch entity lists, ...) need a single ``VT_ARRAY``
    VARIANT.

    Args:
        element_vt: The element type flag, e.g. ``pythoncom.VT_DISPATCH`` or
            ``pythoncom.VT_BSTR``.
        values: The sequence of elements.

    Returns:
        Any: ``VARIANT(VT_ARRAY | element_vt, list(values))``, or the plain
        list when pywin32 is unavailable (test/mock environments).
    """
    variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
    array_flag = getattr(pythoncom, "VT_ARRAY", 0)
    if not callable(variant_ctor) or not array_flag:
        return list(values)
    return variant_ctor(int(array_flag) | int(element_vt), list(values))


def _resolve_drawing_view(adapter: Any, drawing: Any, view_name: str) -> Any:
    """Return the ``IView`` on the active drawing whose name matches.

    Walks ``IDrawingDoc::GetViews`` (a list of sheets, each shaped
    ``(sheet, view, view, ...)``) the same way :func:`_view_names` does. The
    match is case-insensitive.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        drawing: The drawing document, flagged for ``IDrawingDoc``.
        view_name: The drawing-view name to look for.

    Returns:
        Any: The flagged ``IView`` dispatch, or ``None`` when nothing matches.
    """
    target = str(view_name or "").strip().lower()
    if not target:
        return None
    for name, view in _drawing_view_items(adapter, drawing):
        if name.lower() == target:
            return _sw_type_info.flagged(view, "IView")
    return None


def _coerce_dispatch_sequence(raw: Any) -> list[Any]:
    """Normalise ``ISldWorks::GetDocuments`` output into a list of dispatches.

    Depending on the SolidWorks build and how many documents are open,
    ``GetDocuments`` returns ``None``, a single ``IModelDoc2``, or a
    tuple/list of them.

    Args:
        raw: Whatever ``GetDocuments()`` returned.

    Returns:
        list[Any]: Zero or more non-``None`` dispatches.
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [d for d in raw if d is not None]
    return [raw]


def _same_document_path(first: str | None, second: str | None) -> bool:
    return bool(first and second) and ntpath.normcase(ntpath.normpath(first)) == ntpath.normcase(ntpath.normpath(second))


def _describe_open_document(
    adapter: Any,
    doc: Any,
    active_title: str | None,
    active_path: str | None,
) -> dict[str, Any]:
    """Summarise one open document: title, path, type and whether it is active.

    Args:
        adapter: A connected adapter (for ``_get_attr_or_call``).
        doc: An ``IModelDoc2`` dispatch.
        active_title: Title of ``ISldWorks::ActiveDoc``, if known.
        active_path: Path of ``ISldWorks::ActiveDoc``, if known.

    Returns:
        dict[str, Any]: ``title``, ``path``, ``type`` and ``is_active``.
    """
    title = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetTitle"), default=None
    )
    path = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetPathName"), default=None
    )
    type_raw = adapter._attempt(
        lambda: adapter._get_attr_or_call(doc, "GetType"), default=None
    )
    type_name = _DOC_TYPE_NAMES.get(
        int(type_raw) if isinstance(type_raw, (int, float)) else -1, "Unknown"
    )
    is_active = False
    if active_path:
        is_active = _same_document_path(path, active_path)
    elif not path and title and active_title:
        is_active = title == active_title
    info = {
        "title": str(title) if title else None,
        "path": str(path) if path else "",
        "type": type_name,
        "is_active": is_active,
    }
    if os.environ.get("ENGINEER_SW_PREVIEW") == "1":
        dirty = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetSaveFlag"), default=None)
        info["dirty"] = bool(dirty) if dirty is not None else None
        info["stamp"] = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetUpdateStamp"), default=None)
        info["configuration"] = adapter._attempt(lambda: doc.ConfigurationManager.ActiveConfiguration.Name, default=None)
    return info


def _open_documents(adapter: Any, *, strict: bool = False) -> list[dict[str, Any]]:
    """Every open document's title, path and type (``_describe_open_document``)."""
    app = adapter.swApp
    raw = app.GetDocuments() if strict else adapter._attempt(lambda: app.GetDocuments(), default=None)
    docs = _coerce_dispatch_sequence(raw)
    if strict and not docs and adapter._get_attr_or_call(app, "GetDocumentCount") != 0:
        raise RuntimeError("Cannot verify the open document inventory.")
    rows = []
    for doc in docs:
        row = _describe_open_document(adapter, doc, None, None)
        # A failed path lookup must never be mistaken for an unsaved document.
        if strict and not row["path"] and adapter._get_attr_or_call(doc, "GetPathName") != "":
            raise RuntimeError(f"Cannot verify the path of {row['title']!r}.")
        rows.append(row)
    return rows


def _unique_targets(paths: list[str]) -> dict[str, str]:
    targets = {}
    for path in paths:
        previous = targets.setdefault(ntpath.basename(path).casefold(), path)
        if not _same_document_path(previous, path):
            raise ValueError(f"Conflicting same-named batch files: {previous!r} and {path!r}.")
    return targets


def _discard_conflicts(adapter: Any, targets: dict[str, str], assembly: Any = None) -> list[str]:
    """Close only unambiguous same-name windows, discarding unsaved edits."""
    docs = _open_documents(adapter, strict=True)
    conflicts = []
    for doc in docs:
        existing, title = doc["path"], doc["title"]
        name = ntpath.basename(existing or title or "").casefold()
        if not existing and not ntpath.splitext(name)[1]:
            name += {"Part": ".sldprt", "Assembly": ".sldasm", "Drawing": ".slddrw"}.get(doc["type"], "")
        target = targets.get(name)
        if not target or _same_document_path(existing, target):
            continue
        if not title or sum((d["title"] or "").casefold() == title.casefold() for d in docs) != 1:
            raise RuntimeError(f"Cannot uniquely identify conflicting document for {target!r}.")
        if assembly is not None and title.casefold() == adapter._get_attr_or_call(assembly, "GetTitle").casefold():
            raise RuntimeError(f"Cannot close the target assembly {title!r} to insert {target!r}.")
        conflicts.append((title, existing, target))

    for title, existing, target in conflicts:
        adapter.swApp.CloseDoc(title)
        remaining = _open_documents(adapter, strict=True)
        if not remaining and assembly is not None:
            raise RuntimeError(f"Cannot verify document inventory after closing {title!r}.")
        if any(_same_document_path(d["path"], existing) or (d["title"] or "").casefold() == title.casefold()
               for d in remaining):
            raise RuntimeError(f"Conflict still open: {existing or title!r}, requested {target!r}.")
    return [target for _, _, target in conflicts]


def _prepare_insert_documents(adapter: Any, model: Any, paths: list[str], *, load_all: bool = False) -> None:
    targets = _unique_targets(paths)
    try:
        conflicts = _discard_conflicts(adapter, targets, model)
        to_load = targets.values() if load_all else conflicts
        for path in to_load:
            _load_document_by_path(adapter, path, 2 if path.lower().endswith(".sldasm") else 1)
    finally:
        _restore_insert_assembly(adapter, model)


def _restore_insert_assembly(adapter: Any, model: Any) -> None:
    app = adapter.swApp
    assembly_path = adapter._get_attr_or_call(model, "GetPathName")
    title = adapter._get_attr_or_call(model, "GetTitle")

    def assembly_is_active() -> bool:
        active = getattr(app, "ActiveDoc", None)
        if active is None or adapter._get_attr_or_call(active, "GetType") != 2:
            return False
        active_path = adapter._get_attr_or_call(active, "GetPathName")
        if assembly_path:
            return _same_document_path(active_path, assembly_path)
        return not active_path and title == adapter._get_attr_or_call(active, "GetTitle")

    if not assembly_is_active():
        if not title:
            raise RuntimeError("Could not identify the target assembly before inserting the component.")
        if assembly_path:
            adapter._attempt(lambda: app.ActivateDoc3(assembly_path, False, 0, _byref_int()))
        if not assembly_is_active():
            matches = [doc for doc in _open_documents(adapter)
                       if (doc["title"] or "").casefold() == title.casefold()]
            if len(matches) == 1:
                adapter._attempt(lambda: app.ActivateDoc3(title, False, 0, _byref_int()))
        if not assembly_is_active():
            raise RuntimeError("Could not restore the target assembly before inserting the component.")


def _load_document_by_path(adapter: Any, path: str, doc_type: int) -> tuple[Any, bool]:
    """Return the matching document, opening it silently only when absent."""
    app = adapter.swApp

    def matches(doc):
        name = adapter._attempt(lambda: adapter._get_attr_or_call(doc, "GetPathName"), default=None)
        return _same_document_path(name, path)

    loaded = adapter._attempt(lambda: app.GetOpenDocumentByName(path), default=None)
    if loaded is not None and matches(loaded):
        return loaded, True
    documents = _coerce_dispatch_sequence(adapter._attempt(lambda: app.GetDocuments(), default=None))
    for doc in documents:
        if matches(doc):
            return doc, True
    errors, warnings = _byref_int(), _byref_int()
    opened, load_error = adapter._attempt_with_error(lambda: app.OpenDoc6(path, doc_type, 1, "", errors, warnings))
    if opened is None:
        open_paths = [adapter._attempt(lambda d=doc: adapter._get_attr_or_call(d, "GetPathName"), default=None)
                      for doc in documents]
        same_names = [item for item in open_paths
                      if item and ntpath.basename(item).casefold() == ntpath.basename(path).casefold()]
        raise RuntimeError(
            f"Could not load {path!r}: OpenDoc6 errors={errors.value}, warnings={warnings.value}, "
            f"COM error={load_error!r}, same-named open files={same_names!r}."
        )
    if not matches(opened):
        actual = adapter._get_attr_or_call(opened, "GetPathName")
        raise RuntimeError(f"OpenDoc6 returned {actual!r}, expected {path!r}.")
    return opened, False


def _close_new_unsaved_assemblies(
    adapter: Any, before: set[str | None], return_to: str | None
) -> list[str]:
    """Close assemblies a call opened and never saved; reactivate ``return_to``.

    SolidWorks' Save Bodies feature can leave a new, unsaved assembly open
    (issue #101). Only a document that wasn't open before the call, is an
    assembly and has no file is closed, so nothing the user had open is
    touched and nothing saved is lost.

    Args:
        adapter: A connected adapter.
        before: Titles of the documents open before the call.
        return_to: Title of the document to make active again, if one was
            closed.

    Returns:
        list[str]: Titles of the documents closed.
    """
    closed = []
    for doc in _open_documents(adapter):
        title = doc["title"]
        if (
            title
            and title not in before
            and doc["type"] == "Assembly"
            and not doc["path"]
        ):
            adapter._attempt(lambda t=title: adapter.swApp.CloseDoc(t))
            closed.append(title)
    if closed and return_to:
        adapter._attempt(
            lambda: adapter.swApp.ActivateDoc3(return_to, False, 0, _byref_int())
        )
    return closed


# --- Geometry summary ------------------------------------------------------
# Read-only helpers for ``get_model_geometry_summary``. None of them rebuilds
# the model or touches the selection (COM pitfall #23), so the summary can be
# read immediately before a feature call.

_FEATURE_WALK_MEMBERS = (
    "GetTypeName2",
    "GetNextFeature",
    "GetFirstSubFeature",
    "GetNextSubFeature",
    "IsSuppressed",
)

#: The six ``GetExtremePoint`` directions, as (axis, is_max, direction).
_EXTREME_DIRECTIONS = (
    (0, False, (-1.0, 0.0, 0.0)),
    (0, True, (1.0, 0.0, 0.0)),
    (1, False, (0.0, -1.0, 0.0)),
    (1, True, (0.0, 1.0, 0.0)),
    (2, False, (0.0, 0.0, -1.0)),
    (2, True, (0.0, 0.0, 1.0)),
)


def _box_from_metres(raw: Any, method: str) -> dict[str, Any] | None:
    """Turn a SolidWorks ``[x1, y1, z1, x2, y2, z2]`` box in metres into mm.

    Args:
        raw: The six-value box, or anything else.
        method: How the box was measured, reported back to the caller.

    Returns:
        dict[str, Any] | None: ``min``, ``max``, ``size`` (mm) and ``method``,
        or ``None`` when ``raw`` is not a six-number box.
    """
    if not isinstance(raw, (list, tuple)) or len(raw) < 6:
        return None
    if not all(isinstance(v, (int, float)) for v in raw[:6]):
        return None
    values = [float(v) * 1000.0 for v in raw[:6]]
    low = [min(values[i], values[i + 3]) for i in range(3)]
    high = [max(values[i], values[i + 3]) for i in range(3)]
    return {
        "min": [round(v, 4) for v in low],
        "max": [round(v, 4) for v in high],
        "size": [round(high[i] - low[i], 4) for i in range(3)],
        "method": method,
    }


def _solid_bodies(adapter: Any, part: Any) -> list[Any] | None:
    """Return the part's solid bodies as wrapped ``IBody2`` dispatches.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        part: The part document, flagged for ``IPartDoc``.

    Returns:
        list[Any] | None: The bodies (possibly empty), or ``None`` when
        ``GetBodies2`` could not be read at all. A part with no bodies yet
        answers null rather than an empty array, so null without an error
        is an empty list.
    """
    raw, error = adapter._attempt_with_error(
        lambda: part.GetBodies2(_SW_SOLID_BODY, False)
    )
    if error is not None:
        return None
    if raw is None:
        return []
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    return [_as_com(adapter, body, "IBody2") or body for body in items if body]


def _extreme_point_box(adapter: Any, bodies: list[Any], *, contacts=None) -> dict[str, Any] | None:
    """Tight bounding box from each body's six extreme points.

    ``GetPartBox`` can be loose on curved faces; ``GetExtremePoint`` returns
    the actual farthest point of the body in a direction.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        bodies: Wrapped ``IBody2`` dispatches.

    Returns:
        dict[str, Any] | None: The box, or ``None`` when there are no bodies
        or any extreme point could not be read.
    """
    if not bodies:
        return None
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    for body in bodies:
        for axis, is_max, direction in _EXTREME_DIRECTIONS:
            out = (_byref_double(), _byref_double(), _byref_double())
            found = adapter._attempt(
                lambda b=body, d=direction, o=out: b.GetExtremePoint(*d, *o),
                default=None,
            )
            value = out[axis].value
            if not found or not isinstance(value, (int, float)):
                return None
            if contacts is not None and ((axis, bool(is_max)) not in contacts or
                    (value - contacts[axis, bool(is_max)][axis]) * (1 if is_max else -1) > 0):
                contacts[axis, bool(is_max)] = tuple(float(v.value) for v in out)
            if is_max:
                high[axis] = max(high[axis], float(value))
            else:
                low[axis] = min(low[axis], float(value))
    return _box_from_metres([*low, *high], "extreme_points")


def _bodies_volume_mm3(adapter: Any, bodies: list[Any] | None) -> float | None:
    """Sum the solid bodies' volumes, independent of the selection.

    ``IModelDocExtension.CreateMassProperty`` computes for the current
    selection and returns no volume while a sketch or plane is selected,
    which is the state a feature call runs in. ``IBody2.GetMassProperties``
    reads each body directly; element 3 of its array is the volume in m³.
    The density argument only affects mass, which is not used here.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        bodies: Wrapped ``IBody2`` dispatches, ``[]`` for an empty part.

    Returns:
        float | None: Volume in mm³ (``0.0`` for no bodies), or ``None`` when
        the bodies or any body's volume could not be read.
    """
    if bodies is None:
        return None
    total = 0.0
    for body in bodies:
        props = adapter._attempt(lambda b=body: b.GetMassProperties(1.0), default=None)
        if not isinstance(props, (list, tuple)) or len(props) < 4:
            return None
        volume = props[3]
        if not isinstance(volume, (int, float)):
            return None
        total += float(volume)
    return round(total * 1e9, 4)


def _model_volume_mm3(adapter: Any, model: Any) -> float | None:
    """Read the model's volume without forcing a rebuild.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        model: The active ``IModelDoc2``.

    Returns:
        float | None: Volume in mm³, or ``None`` when it cannot be read.
    """
    mass_props = adapter._attempt(
        lambda: model.Extension.CreateMassProperty(), default=None
    )
    if mass_props is None:
        return None
    volume = adapter._attempt(lambda: mass_props.Volume, default=None)
    if not isinstance(volume, (int, float)):
        return None
    return round(float(volume) * 1e9, 4)


def _sub_features(adapter: Any, parent: Any) -> list[Any]:
    """Return a feature's sub-features, each flagged for the tree walk.

    Args:
        adapter: A connected ``PyWin32Adapter``.
        parent: The parent ``IFeature``.

    Returns:
        list[Any]: The sub-features in tree order.
    """
    children: list[Any] = []
    child = parent.GetFirstSubFeature()
    while child is not None and len(children) < 10000:
        adapter._attempt(
            lambda c=child: _sw_type_info.flag_members(c, *_FEATURE_WALK_MEMBERS),
            default=0,
        )
        children.append(child)
        child = child.GetNextSubFeature()
    if child is not None:
        raise RuntimeError("SolidWorks sub-feature traversal did not terminate.")
    return children


def _mate_group_features(adapter: Any, mate_group: Any) -> dict[str, Any] | None:
    """Read the named mates, including suppressed ones, in the active assembly."""
    found = {}
    for child in _sub_features(adapter, mate_group):
        kind = str(child.GetTypeName2() or "")
        members = _sub_features(adapter, child) if kind.endswith("Folder") else [child]
        for mate in members:
            mate_kind = str(mate.GetTypeName2() or "")
            if mate_kind.startswith("Mate"):
                name = mate.Name
                if not isinstance(name, str) or not name or name in found:
                    return None
                found[name] = mate
    return found


def _assembly_mate_features(adapter: Any, model: Any) -> dict[str, Any] | None:
    """Read the mate inventory, or None when it could not be identified."""
    def read():
        feature = model.FirstFeature()
        if feature is None:
            return None
        for _ in range(10000):
            if feature is None:
                return {}
            _sw_type_info.flag_members(feature, *_FEATURE_WALK_MEMBERS)
            if feature.GetTypeName2() == "MateGroup":
                return _mate_group_features(adapter, feature)
            feature = feature.GetNextFeature()
        return None

    return adapter._attempt(read, default=None)


def _assembly_mate_count(adapter: Any, model: Any) -> int | None:
    mates = _assembly_mate_features(adapter, model)
    return (sum(not adapter._attempt(lambda m=mate: m.IsSuppressed(), default=False) for mate in mates.values())
            if mates is not None else None)


def _remove_rejected_mate(adapter: Any, model: Any, before: dict[str, Any], after: dict[str, Any]) -> bool:
    added = after.keys() - before.keys()
    if not before.keys() <= after.keys() or len(added) > 1:
        return False
    if not added:
        return True
    feature = _as_com(adapter, after[next(iter(added))], "IFeature")
    model.ClearSelection2(True)
    try:
        if feature is None or not feature.Select2(False, 0) or selection_count(adapter, model) != 1:
            return False
        if not model.Extension.DeleteSelection2(0):
            return False
        restored = _assembly_mate_features(adapter, model)
        return restored is not None and restored.keys() == before.keys()
    finally:
        model.ClearSelection2(True)


class SolidWorksIOMixin:
    """Expose model open/save/create/configuration methods through a mixin."""

    @staticmethod
    def _adapter(obj: Any) -> Any:
        """Return the runtime adapter object for dynamic attribute access."""
        return cast(Any, obj)

    @staticmethod
    def _is_success(value: Any) -> bool:
        """Interpret SolidWorks save API return values consistently.

        Args:
            value: Return value from ``Save*`` COM calls.

        Returns:
            bool: ``True`` when return value indicates success.
        """
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value == 0
        return bool(value)

    def _resolve_template_path(
        self, preferred_indices: list[int], extension: str
    ) -> str | None:
        """Resolve a template path from SolidWorks user preference slots.

        Args:
            preferred_indices: Preference indices to probe in order.
            extension: Expected template extension such as ``.prtdot``.

        Returns:
            str | None: First existing template match, otherwise first non-empty
            path candidate, or ``None`` if nothing is configured.
        """
        adapter = self._adapter(self)
        existing_match: str | None = None
        first_non_empty: str | None = None
        app = adapter.swApp
        if app is None:
            return None

        for index in preferred_indices:
            template = adapter._attempt(
                lambda idx=index: app.GetUserPreferenceStringValue(idx)
            )
            if not template or not isinstance(template, str):
                continue
            if first_non_empty is None:
                first_non_empty = template
            if template.lower().endswith(extension.lower()) and os.path.exists(
                template
            ):
                existing_match = template
                break

        return existing_match or first_non_empty

    def _explicit_template_path(
        self, template: str | None, extension: str
    ) -> str | None:
        """Validate a template path the caller passed explicitly.

        A bad explicit template is an error rather than a silent fall back to
        the configured default, so the caller learns their template was not
        used.

        Args:
            template: Caller-supplied template path, or ``None``/blank.
            extension: Required template extension such as ``.prtdot``.

        Returns:
            str | None: The stripped path, or ``None`` when no template was
            given.

        Raises:
            Exception: When the path has the wrong extension or is not an
                existing file.
        """
        if template is None or not str(template).strip():
            return None
        path = str(template).strip()
        if not path.lower().endswith(extension):
            raise Exception(f"Template {path!r} is not a {extension} file")
        if not os.path.isfile(path):
            raise Exception(f"Template not found: {path}")
        return path

    def _read_model_title(self, model: Any) -> str:
        """Read a model title regardless of COM exposing method or property.

        Args:
            model: SolidWorks model COM object.

        Returns:
            str: Best-effort model title, defaulting to ``"Untitled"``.
        """
        adapter = self._adapter(self)
        title = adapter._attempt(lambda: adapter._get_attr_or_call(model, "GetTitle"))
        if isinstance(title, str) and title:
            return title

        title_value = getattr(model, "Title", None)
        if isinstance(title_value, str) and title_value:
            return title_value

        return "Untitled"

    def _sync_current_model_from_active(self) -> Any:
        """Point ``adapter.currentModel`` at ``ISldWorks::ActiveDoc``.

        The adapter only tracks ``currentModel`` for documents opened or
        activated *through* a tool this session. When the user opens or
        switches documents in the SolidWorks UI, ``currentModel`` goes stale
        (or stays ``None``), so any tool that reads it first must resync -
        exactly what ``get_model_info`` already does after issue #91.

        ``ActiveDoc`` is a fresh, unflagged dispatch; it is flagged for its
        document type here so downstream zero-arg accessors (``GetTitle`` and
        friends) resolve as methods rather than property values that then
        raise when called (COM pitfall #5).

        Returns:
            Any: The active document dispatch, or ``None`` when nothing is
            open.
        """
        adapter = self._adapter(self)
        active_model = (
            getattr(adapter.swApp, "ActiveDoc", None) if adapter.swApp else None
        )
        if active_model is None:
            adapter._part_snapshot = None
            adapter._bound_model = None
            adapter.currentModel = None
            return None
        # ActiveDoc may wrap the same COM identity in a fresh Python dispatch.
        # Keep the flagged object only while the active COM identity is unchanged.
        current = getattr(adapter, "currentModel", None)
        if current is not None and current is getattr(adapter, "_bound_model", None):
            if current is active_model or adapter._attempt(
                    lambda: current._oleobj_ == active_model._oleobj_, default=False):
                return current
        adapter._part_snapshot = None
        doc_type = adapter._get_attr_or_call(active_model, "GetType")
        adapter._attempt(
            lambda: _sw_type_info.flag_doc(
                active_model,
                int(doc_type) if isinstance(doc_type, (int, float)) else 1,
            ),
            default=0,
        )
        adapter.currentModel = active_model
        adapter._bound_model = active_model
        return adapter.currentModel

    async def open_model(self, file_path: str, *, read_only: bool = False) -> AdapterResult[SolidWorksModel]:
        """Open a SolidWorks model file and set it as active on the adapter.

        Args:
            file_path: Path to a ``.sldprt``, ``.sldasm``, or ``.slddrw`` file.

        Returns:
            AdapterResult[SolidWorksModel]: Model metadata for the opened document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _open() -> SolidWorksModel:
            """Open the model document."""
            resolved_path = os.path.abspath(file_path)
            file_path_lower = resolved_path.lower()
            if file_path_lower.endswith(".sldprt"):
                doc_type = adapter.constants["swDocPART"]
                model_type = "Part"
            elif file_path_lower.endswith(".sldasm"):
                doc_type = adapter.constants["swDocASSEMBLY"]
                model_type = "Assembly"
            elif file_path_lower.endswith(".slddrw"):
                doc_type = adapter.constants["swDocDRAWING"]
                model_type = "Drawing"
            else:
                raise ValueError(f"Unsupported file type: {resolved_path}")
            if not os.path.isfile(resolved_path):
                raise FileNotFoundError(f"File not found: {resolved_path}")

            app = adapter.swApp
            variant_ctor = getattr(getattr(win32com, "client", None), "VARIANT", None)
            vt_byref = int(getattr(pythoncom, "VT_BYREF", 0))
            vt_i4 = int(getattr(pythoncom, "VT_I4", 0))
            if callable(variant_ctor):
                errors = variant_ctor(vt_byref | vt_i4, 0)
                warnings = variant_ctor(vt_byref | vt_i4, 0)
            else:
                errors = 0
                warnings = 0
            already_open = adapter._attempt(lambda: app.GetOpenDocumentByName(resolved_path), default=None)
            if already_open is not None and not _same_document_path(
                adapter._get_attr_or_call(already_open, "GetPathName"), resolved_path
            ):
                already_open = None
            options = 1 | (2 if read_only else 0)  # swOpenDocOptions_Silent | swOpenDocOptions_ReadOnly
            model = already_open if already_open is not None else app.OpenDoc6(resolved_path, doc_type, options, "", errors, warnings)
            if not model:
                code = getattr(errors, "value", errors)
                if isinstance(code, int) and code & _SAME_TITLE_ALREADY_OPEN:
                    raise RuntimeError(f"SolidWorks error {code}: A document with the same title as {resolved_path!r} "
                                       "is already open at a different path. Use a uniquely named working copy.")
                raise RuntimeError(f"Failed to open model: {resolved_path} (SolidWorks error {code})")
            if not _same_document_path(adapter._get_attr_or_call(model, "GetPathName"), resolved_path):
                raise RuntimeError(f"SolidWorks opened a different path than the requested file: {resolved_path}")

            adapter._attempt(
                lambda: _sw_type_info.flag_doc(model, int(doc_type)), default=0
            )

            adapter.currentModel = model
            title = self._read_model_title(model)

            # OpenDoc6 with swOpenDocOptions_Silent opens the file but does not
            # make it the active document - SolidWorks keeps the previously
            # focused window active. Without this, get_model_info and every
            # later tool call (exports especially) target the wrong document
            # (issue #91). ActivateDoc3 takes the titlebar name, not the path.
            active = app.ActiveDoc
            if active is None or not _same_document_path(adapter._get_attr_or_call(active, "GetPathName"), resolved_path):
                activate_error = _byref_int()
                app.ActivateDoc3(resolved_path, False, 0, activate_error)
                active = app.ActiveDoc
                if title and (active is None or not _same_document_path(
                    adapter._get_attr_or_call(active, "GetPathName"), resolved_path
                )):
                    app.ActivateDoc3(title, False, 0, activate_error)
                    active = app.ActiveDoc
                if active is None or not _same_document_path(adapter._get_attr_or_call(active, "GetPathName"), resolved_path):
                    raise RuntimeError(f"SolidWorks did not activate {resolved_path!r} (activation error {activate_error.value}).")
            adapter.currentModel = model
            # The configuration SolidWorks opened, or None: never an assumed
            # "Default". IConfiguration.Name is a property, not a method.
            config = _active_configuration(adapter)

            return SolidWorksModel(
                path=resolved_path,
                name=title,
                type=model_type,
                is_active=True,
                configuration=config,
                properties={
                    "was_open": already_open is not None,
                    "last_modified": (
                        model.GetSaveTime()
                        if callable(getattr(model, "GetSaveTime", None))
                        else None
                    ),
                },
            )

        return cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("open_model", _open),
        )

    async def open_models(self, file_paths: list[str]) -> AdapterResult[dict[str, Any]]:
        """Load documents by full path and report every request without activating each window."""
        adapter = self._adapter(self)
        types = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}

        def _open_many():
            rows = []
            paths = [os.path.abspath(requested) for requested in file_paths]
            _unique_targets(paths)
            for path in paths:
                row = {"file_path": path}
                try:
                    doc_type = types.get(Path(path).suffix.lower())
                    if not doc_type or not os.path.isfile(path):
                        raise ValueError(f"Expected an existing SolidWorks file: {path}")
                    _discard_conflicts(adapter, {ntpath.basename(path).casefold(): path})
                    model, reused = _load_document_by_path(adapter, path, doc_type)
                    row.update(status="success", reused=reused, title=self._read_model_title(model))
                except Exception as exc:
                    row.update(status="error", error=str(exc))
                rows.append(row)
            self._sync_current_model_from_active()
            return {"models": rows, "opened": sum(row["status"] == "success" and not row["reused"] for row in rows)}

        return cast(AdapterResult[dict[str, Any]], adapter._handle_com_operation("open_models", _open_many))

    async def close_model(self, save: bool = False, *, file_path: str | None = None) -> AdapterResult[dict[str, Any] | None]:
        """Close the current SolidWorks model and optionally save first.

        Args:
            save: When ``True``, calls ``Save`` before closing.
            file_path: Close the window of this exact saved, unmodified part.

        Returns:
            The result, including whether the specified window was closed or hidden.
        """
        adapter = self._adapter(self)
        if file_path is not None:
            if save:
                return AdapterResult(status=AdapterResultStatus.ERROR, error="A targeted close requires a part already saved on disk")
            return adapter._handle_com_operation("close_clean_part", lambda: self._close_clean_part(file_path))
        # After a close, SolidWorks activates another open document; close that
        # one, as the tool promises, rather than the document already closed.
        active = getattr(adapter.swApp, "ActiveDoc", None) if adapter.swApp else None
        if active is not None:
            adapter.currentModel = active
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.WARNING, error="No active model to close"
            )
        model = adapter.currentModel
        app = adapter.swApp
        if model is None or app is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="SolidWorks application is not connected",
            )

        def _close() -> None:
            """Close the model document.

            ``currentModel`` may be a raw ``swApp.ActiveDoc`` dispatch that was
            never run through ``flag_doc`` (``get_model_info`` assigns it
            straight from ``ActiveDoc``). On such a dispatch, late binding
            returns zero-arg accessors property-style, so ``model.GetTitle()``
            tries to *call* the returned string and raises
            ``'str' object is not callable`` (issue #91, COM pitfall #5).
            Read them through ``_get_attr_or_call`` which works either way.
            """
            if save:
                adapter._get_attr_or_call(model, "Save")
            title = adapter._get_attr_or_call(model, "GetTitle")
            adapter.hide_point_marks()
            app.CloseDoc(title)
            adapter.currentModel = None

        return cast(
            AdapterResult[dict[str, Any] | None],
            adapter._handle_com_operation("close_model", _close),
        )

    def _close_clean_part(self, file_path: str) -> dict[str, Any]:
        adapter = self._adapter(self)
        app = adapter.swApp
        if app is None:
            raise RuntimeError("SolidWorks application is not connected")
        path = Path(file_path)
        if not path.is_absolute() or path.suffix.casefold() != ".sldprt":
            raise ValueError("An absolute SolidWorks part path is required")

        def matching(docs):
            return [doc for doc in docs if _same_document_path(
                adapter._get_attr_or_call(doc, "GetPathName"), file_path
            )]

        docs = _coerce_dispatch_sequence(app.GetDocuments())
        targets = matching(docs)
        if not targets:
            return {"file_path": file_path, "window": "already_closed"}
        if len(targets) != 1:
            raise RuntimeError("The part path matches more than one open document")
        target, = targets
        if (adapter._get_attr_or_call(target, "GetType") != 1 or not path.is_file()
                or path.is_symlink() or not path.stat().st_size):
            raise ValueError("The target is not a saved SolidWorks part")
        dirty = adapter._get_attr_or_call(target, "GetSaveFlag")
        if dirty is None or bool(dirty):
            return {"file_path": file_path, "window": "skipped", "reason": "unsaved_changes_or_unknown"}

        if len(docs) == 1 and not app.UserControl:
            # CloseDoc on the last document of an automation-owned session can exit SolidWorks.
            if target.Visible:
                target.Visible = False
            if target.Visible:
                raise RuntimeError("SolidWorks did not hide the last part window")
            return {"file_path": file_path, "window": "hidden"}

        app.CloseDoc(file_path)
        remaining = matching(_coerce_dispatch_sequence(app.GetDocuments()))
        if remaining and (len(remaining) != 1 or remaining[0].Visible):
            raise RuntimeError("SolidWorks did not close the requested part window")
        self._sync_current_model_from_active()
        return {"file_path": file_path, "window": "hidden" if remaining else "closed"}

    async def create_part(
        self,
        name: str | None = None,
        units: str | None = None,
        template: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new part document and set it as active.

        Args:
            name: Reserved for future naming policy.
            units: Optional linear unit system for the new part - ``mm``,
                ``cm``, ``m``, ``in`` or ``ft`` (aliases such as ``inch``
                accepted). Applied after creation; the outcome is recorded
                under ``properties["units"]`` (or ``properties["units_error"]``
                if it could not be applied). An unrecognised token is an error.
            template: Optional ``.prtdot`` path. When given the part is made
                from it with ``NewDocument``; otherwise ``NewPart`` and then
                the user-preference default templates are tried.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new part document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        unit_token: str | None = None
        if units is not None and str(units).strip():
            unit_token = _normalise_unit_system(str(units))
            if unit_token is None:
                return AdapterResult(
                    status=AdapterResultStatus.ERROR,
                    error=(
                        f"Unrecognised units {units!r}. "
                        "Expected one of: mm, cm, m, in, ft."
                    ),
                )

        def _create() -> SolidWorksModel:
            """Create a new part."""
            _ = name
            model = None
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            explicit = self._explicit_template_path(template, ".prtdot")
            if explicit:
                model = app.NewDocument(explicit, 0, 0, 0)
            else:
                new_part = getattr(app, "NewPart", None)
                if callable(new_part):
                    model = adapter._attempt(new_part)

                if not model:
                    part_template = self._resolve_template_path(
                        [8, 0, 1, 2, 3], ".prtdot"
                    )
                    if not part_template:
                        raise Exception(
                            "No part template configured in SolidWorks; "
                            "pass template with the path of a .prtdot file"
                        )
                    model = app.NewDocument(part_template, 0, 0, 0)

            if not model:
                if explicit:
                    raise Exception(f"Failed to create new part from {explicit!r}")
                raise Exception("Failed to create new part")

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 1), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            properties: dict[str, Any] = {"created": datetime.now().isoformat()}
            if unit_token is not None:
                # A units failure must not lose the part that was just made;
                # record it and carry on.
                try:
                    properties["units"] = _apply_unit_system(adapter, model, unit_token)
                except Exception as exc:  # noqa: BLE001 - surfaced, not raised
                    properties["units_error"] = str(exc)
            return SolidWorksModel(
                path="",
                name=title,
                type="Part",
                is_active=True,
                configuration="Default",
                properties=properties,
            )

        return cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("create_part", _create),
        )

    async def create_assembly(
        self, name: str | None = None, template: str | None = None
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new assembly document and set it as active.

        Args:
            name: Reserved for future naming policy.
            template: Optional ``.asmdot`` path. When given the assembly is
                made from it with ``NewDocument``; otherwise ``NewAssembly``
                and then the user-preference default templates are tried.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new assembly document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _create() -> SolidWorksModel:
            """Create a new assembly."""
            _ = name
            model = None
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            explicit = self._explicit_template_path(template, ".asmdot")
            if explicit:
                model = app.NewDocument(explicit, 0, 0, 0)
            else:
                new_assembly = getattr(app, "NewAssembly", None)
                if callable(new_assembly):
                    model = adapter._attempt(new_assembly)

                if not model:
                    asm_template = self._resolve_template_path(
                        [9, 2, 3, 1, 0], ".asmdot"
                    )
                    if not asm_template:
                        raise Exception(
                            "No assembly template configured in SolidWorks; "
                            "pass template with the path of a .asmdot file"
                        )
                    model = app.NewDocument(asm_template, 0, 0, 0)

            if not model:
                if explicit:
                    raise Exception(f"Failed to create new assembly from {explicit!r}")
                raise Exception("Failed to create new assembly")

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 2), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            return SolidWorksModel(
                path="",
                name=title,
                type="Assembly",
                is_active=True,
                configuration="Default",
                properties={"created": datetime.now().isoformat()},
            )

        return cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("create_assembly", _create),
        )

    async def create_drawing(
        self, name: str | None = None, template: str | None = None
    ) -> AdapterResult[SolidWorksModel]:
        """Create a new drawing document and set it as active.

        Args:
            name: Reserved for future naming policy.
            template: Optional ``.drwdot`` path, used in place of the
                user-preference default. An explicit template that fails is
                an error; it does not fall back to a blank drawing.

        Returns:
            AdapterResult[SolidWorksModel]: Metadata for the new drawing document.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _create() -> SolidWorksModel:
            """Create a new drawing."""
            _ = name
            app = adapter.swApp
            if app is None:
                raise Exception("SolidWorks application is not connected")

            # Slot 10 is swDefaultTemplateDrawing. Slot 1 was read here
            # before and comes back empty on SW 2025, after which the
            # fallback did GetUserPreferenceStringValue(0).replace("Part",
            # "Drawing") on another empty string - so NewDocument got "" and
            # every drawing operation was unreachable. Measured live on
            # SW 2025: 8=Part.prtdot, 9=Assembly.asmdot, 10=Drawing.drwdot,
            # 0-3 all empty.
            explicit = self._explicit_template_path(template, ".drwdot")
            drw_template = explicit or self._resolve_template_path(
                [10, 1, 0, 2, 3], ".drwdot"
            )
            model = None
            if drw_template:
                model = app.NewDocument(
                    drw_template, _SW_DWG_PAPERS_USER_DEFINED, 0.2794, 0.2159
                )
            if not model and explicit:
                raise Exception(f"Failed to create a drawing from {explicit!r}")
            if not model:
                # No usable template (a settings reset blanks the slot, or it
                # names a deleted file). Like create_part's NewPart fallback,
                # let SolidWorks make a blank A-size drawing with no sheet
                # format; views can still be placed on it.
                model = adapter._attempt(
                    lambda: app.NewDrawing2(
                        _SW_DWG_TEMPLATE_NONE, "", _SW_DWG_PAPER_A_SIZE, 0.2794, 0.2159
                    )
                )
            if not model:
                if drw_template:
                    tried = f"template {drw_template!r}"
                else:
                    tried = "no drawing template is configured"
                raise Exception(
                    f"Failed to create a drawing: {tried}, and a blank drawing "
                    "without a template (NewDrawing2) also failed"
                )

            adapter._attempt(lambda: _sw_type_info.flag_doc(model, 3), default=0)
            adapter.currentModel = model
            title = self._read_model_title(model)
            if not explicit:
                _apply_unit_system(adapter, model, "mm")
            return SolidWorksModel(
                path="",
                name=title,
                type="Drawing",
                is_active=True,
                configuration="Default",
                properties={"created": datetime.now().isoformat()},
            )

        return cast(
            AdapterResult[SolidWorksModel],
            adapter._handle_com_operation("create_drawing", _create),
        )

    async def get_dimension(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Read a named model dimension in the unit its type gives it.

        ``IDimension.SystemValue`` is metres for a length, radians for an
        angle and the number itself for a count; ``IDimension.GetType`` says
        which (:func:`_dimension_reading`). ``GetValue3`` is not used: it is
        in the document's units, which this can't convert without reading
        the document's unit system.

        Args:
            name: Fully-qualified dimension name, e.g. ``"D1@Boss-Extrude1"``.

        Returns:
            AdapterResult[dict[str, Any]]: ``value`` and ``units`` ("mm",
            "deg", or ``None`` for a count or a dimension of unknown type).
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get() -> dict[str, Any]:
            """Get the dimension value and its unit."""
            dimension = adapter.currentModel.Parameter(name)
            if not dimension:
                raise Exception(
                    f"Dimension '{name}' not found; list the names with "
                    "list_model_dimensions"
                )
            dimension = _sw_type_info.flagged(dimension, "IDimension")
            value = adapter._attempt(lambda: dimension.SystemValue, default=None)
            if value is None:
                raise Exception(f"Failed to read dimension '{name}'")
            kind = adapter._attempt(lambda: dimension.GetType(), default=None)
            return _dimension_reading(kind, float(value))

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_dimension", _get),
        )

    async def set_dimension(
        self, name: str, value: float, configurations: str | list[str] = "this"
    ) -> AdapterResult[dict[str, Any]]:
        """Set a named model dimension in millimetres and rebuild.

        In the active configuration the proven ``SystemValue`` write is kept;
        ``"all"`` or a list of names goes through
        ``IDimension.SetSystemValue3(value, option, names)``.

        Args:
            name: Fully-qualified dimension name.
            value: New value in millimetres.
            configurations: ``"this"``, ``"all"`` or configuration names.

        Returns:
            AdapterResult[dict[str, Any]]: ``configurations``, the names the
            value was set in.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _set() -> dict[str, Any]:
            """Set the dimension value."""
            from .rebuild_diagnostics import explain
            from .rebuild_inspector import collect_rebuild_issues

            option, names, array = configuration_scope(adapter, configurations)
            model = adapter.currentModel
            dimension = model.Parameter(name)
            if not dimension:
                raise Exception(f"Dimension '{name}' not found")
            old_m = adapter._attempt(lambda: dimension.SystemValue, default=None)

            value_m = value / 1000.0
            if not math.isfinite(value_m):
                raise ValueError("Dimension value must be finite.")
            if (
                option == THIS_CONFIGURATION
                and names
                and len(_configuration_names(adapter)) > 1
            ):
                # A dimension never yet set per configuration takes a
                # SystemValue write in every configuration (#266, fixed in 2.2.0; seen on SW
                # 2024 and 2026), so with several configurations "this" names
                # the active one, as an explicit list does.
                # Fixed in 2.2.0 (#266).
                option, array = SPECIFY_CONFIGURATION, string_array(names)

            def write(current, scope=option, targets=array, target_names=names):
                if scope == THIS_CONFIGURATION:
                    dimension.SystemValue = current
                else:
                    status = model.Parameter(name).SetSystemValue3(current, scope, targets)
                    if status != 0:  # swSetValue_Successful
                        raise RuntimeError(
                            f"SetSystemValue3 refused {name} in {', '.join(target_names)} "
                            f"(swSetValueReturnStatus_e {status})."
                        )

            def readback(target):
                actual = adapter._attempt(lambda: model.Parameter(name).SystemValue, default=None)
                return isinstance(actual, (int, float)) and math.isclose(actual, target, rel_tol=1e-8, abs_tol=1e-9)

            def rebuild():
                return (adapter._attempt(lambda: model.EditRebuild3(), default=False)
                        or adapter._attempt(lambda: model.ForceRebuild3(False), default=False))

            def rebuild_problem(target):
                issues = [explain(issue) for issue in collect_rebuild_issues(adapter, model) if not issue.is_warning]
                causes = "; ".join(f"{issue['feature']}: {issue['description']}" for issue in issues[:5])
                message = f"Model failed to rebuild after setting '{name}' to {target * 1000:g} mm."
                return f"{message} {causes}" if causes else message

            previous_by_config = {}
            if configurations != "this":
                original = _active_configuration(adapter)
                if not original or not names:
                    raise RuntimeError("Could not identify the active and target configurations before editing.")

                def activate(target):
                    if (_active_configuration(adapter) != target
                            and (not model.ShowConfiguration2(target) or _active_configuration(adapter) != target)):
                        raise RuntimeError(f"SolidWorks could not activate configuration '{target}'.")

                # GetSystemValue3 has returned zero for an inactive configuration after a
                # successful change. Snapshot the live value in each configuration instead.
                try:
                    for target in dict.fromkeys(names):
                        activate(target)
                        previous = adapter._attempt(lambda: model.Parameter(name).SystemValue, default=None)
                        if not isinstance(previous, (int, float)) or not math.isfinite(previous):
                            raise RuntimeError(f"Could not snapshot dimension '{name}' in configuration '{target}'.")
                        previous_by_config[target] = previous
                finally:
                    activate(original)

                def verify(target, expected):
                    activate(target)
                    if not rebuild():
                        raise RuntimeError(f"Configuration '{target}': {rebuild_problem(expected)}")
                    if not readback(expected):
                        raise RuntimeError(f"Configuration '{target}' did not retain {expected * 1000:g} mm for '{name}'.")

                try:
                    write(value_m)
                    for target in previous_by_config:
                        verify(target, value_m)
                    activate(original)
                except Exception as exc:
                    rollback_errors = []
                    for target, previous in previous_by_config.items():
                        try:
                            write(previous, SPECIFY_CONFIGURATION, string_array([target]), [target])
                        except Exception as rollback:
                            rollback_errors.append(f"{target}: {rollback}")
                    for target, previous in previous_by_config.items():
                        try:
                            verify(target, previous)
                        except Exception as rollback:
                            rollback_errors.append(f"{target}: {rollback}")
                    try:
                        activate(original)
                    except Exception as rollback:
                        rollback_errors.append(str(rollback))
                    outcome = ("Previous dimensions and rebuilds were restored in all target configurations."
                               if not rollback_errors else f"Rollback could not be verified: {'; '.join(rollback_errors)}")
                    raise RuntimeError(f"{exc} {outcome}") from exc
                return {
                    "configurations": names,
                    "old_value": round(old_m * 1000.0, 6) if isinstance(old_m, (int, float)) else None,
                    "old_values_by_configuration": {key: round(old * 1000, 6) for key, old in previous_by_config.items()},
                    "new_value": value,
                }

            write(value_m)
            if not rebuild():
                problem = rebuild_problem(value_m)
            elif not readback(value_m):
                problem = f"SolidWorks did not retain the requested {value:g} mm for '{name}'."
            else:
                problem = None
            if problem:
                if isinstance(old_m, (int, float)) and math.isfinite(old_m):
                    try:
                        write(old_m)
                        restored = rebuild() and readback(old_m)
                    except Exception:
                        restored = False
                    problem += (" The previous dimension and model rebuild were restored." if restored
                                else " The previous dimension or rebuild could not be verified after rollback.")
                raise RuntimeError(problem)
            return {
                "configurations": names,
                "old_value": (
                    round(float(old_m) * 1000.0, 6)
                    if isinstance(old_m, (int, float))
                    else None
                ),
                "new_value": value,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_dimension", _set),
        )

    async def set_units(self, unit_system: str) -> AdapterResult[dict[str, Any]]:
        """Set the active document's linear unit system.

        Accepts ``mm``, ``cm``, ``m``, ``in`` or ``ft`` (plus common aliases
        such as ``inch`` / ``millimeters``). The choice is applied by setting
        both ``swUnitSystem`` and the exact ``swUnitsLinear`` preference, then
        reading the linear unit back - a mismatch is reported as an error.

        Args:
            unit_system: The target unit token.

        Returns:
            AdapterResult[dict[str, Any]]: What was applied and whether the
            readback confirmed it. ``ERROR`` when there is no active model or
            the token is not recognised.
        """
        adapter = self._adapter(self)
        # Resync from ActiveDoc in case the user switched documents in the UI.
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        token = _normalise_unit_system(unit_system)
        if token is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unrecognised unit system {unit_system!r}. "
                    "Expected one of: mm, cm, m, in, ft."
                ),
            )

        def _apply() -> dict[str, Any]:
            return _apply_unit_system(adapter, adapter.currentModel, token)

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_units", _apply),
        )

    async def save_file(self, file_path: str | None = None, *, expected_document: str | None = None) -> AdapterResult[dict[str, Any]]:
        """Save one bound document and report its identity before and after the write."""
        adapter = self._adapter(self)

        def _save() -> dict[str, Any]:
            model = self._sync_current_model_from_active()
            if model is None:
                raise RuntimeError("No active model")
            before_path = adapter._get_attr_or_call(model, "GetPathName") or ""
            before = before_path or adapter._get_attr_or_call(model, "GetTitle")
            if expected_document:
                if not matches_document(expected_document, before_path, before):
                    raise ValueError(f"The expected source document is {expected_document!r}, but the active document is {before!r}.")
            if not file_path and not before_path:
                raise ValueError("An unsaved document needs a target file path.")
            target = os.path.abspath(file_path or before_path)
            # A rebuild can mark referenced documents dirty. For a native assembly,
            # use Silent alone, never SaveReferenced or the interactive Save fallback.
            assembly = target.casefold().endswith(".sldasm")
            if _same_document_path(before_path, target):
                prepare_drawing_output(adapter, model)
                result = adapter._attempt(lambda: model.Save3(SAVE_AS_SILENT, _byref_int(), _byref_int()))
                if result is None and not assembly and callable(getattr(model, "Save", None)):
                    result = model.Save()
            else:
                if any(_same_document_path(doc["path"], target) for doc in _open_documents(adapter)):
                    raise ValueError(f"Another open document already uses the target path: {target}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                prepare_drawing_output(adapter, model)
                result = model.SaveAs3(target, SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT if assembly else 0)
            if not self._is_success(result):
                raise RuntimeError(f"SolidWorks did not confirm saving to {target} (returned {result!r}).")
            after = adapter._get_attr_or_call(model, "GetPathName")
            if not _same_document_path(after, target):
                raise RuntimeError(f"The saved document path is {after!r}, expected {target!r}.")
            if not os.path.isfile(target) or not os.path.getsize(target):
                raise RuntimeError(f"No usable file was written at {target}.")
            return {"source_document": before, "saved_document_path": after}

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("save_file", _save),
        )

    # Added in 2.2.0 (#276).
    async def save_copy(self, file_path: str) -> AdapterResult[dict[str, Any]]:
        """Write a copy of the active document and keep working on the original.

        ``IModelDoc2.SaveAs3(path, 0, swSaveAsOptions_Copy)``: File > Save As
        with "Save as copy and continue" (#276, fixed in 2.2.0). The open document keeps its
        own path, so an assembly using it still uses it.

        Args:
            file_path: Where to write the copy; not the document's own path.

        Returns:
            AdapterResult[dict[str, Any]]: ``file_path``, ``current_path``
            (the path the open document has afterwards) and
            ``kept_original`` (whether that is still its own path).
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        resolved = os.path.abspath(file_path)

        def _path() -> str:
            return str(
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(
                        adapter.currentModel, "GetPathName"
                    ),
                    default="",
                )
                or ""
            )

        def _same(a: str, b: str) -> bool:
            return os.path.normcase(os.path.abspath(a)) == os.path.normcase(
                os.path.abspath(b)
            )

        def _copy() -> dict[str, Any]:
            if adapter.swApp.ActiveDoc is None or self._sync_current_model_from_active() is None:
                raise RuntimeError("No active model")
            before = _path()
            if before and _same(before, resolved):
                raise ValueError(
                    f"{resolved} is the open document's own path; save it with "
                    "save_file, or give the copy another path."
                )
            if any(_same_document_path(doc["path"], resolved) for doc in _open_documents(adapter)):
                raise ValueError(f"Another open document already uses the target path: {resolved}")
            os.makedirs(os.path.dirname(resolved) or ".", exist_ok=True)
            prepare_drawing_output(adapter, adapter.currentModel)
            returned = adapter.currentModel.SaveAs3(
                resolved, SAVE_AS_CURRENT_VERSION,
                SAVE_AS_COPY | SAVE_AS_SILENT if resolved.lower().endswith(".sldasm") else SAVE_AS_COPY
            )
            if not os.path.isfile(resolved) or not os.path.getsize(resolved):
                errors, warnings = _byref_int(), _byref_int()
                if resolved.lower().endswith(".sldprt") and _path() == before:
                    from .features import _null_callout

                    ext = _sw_type_info.flagged(adapter.currentModel.Extension, "IModelDocExtension")
                    ext.SaveAs(resolved, SAVE_AS_CURRENT_VERSION, SAVE_AS_COPY | 1,
                               _null_callout(), errors, warnings)
                if not os.path.isfile(resolved) or not os.path.getsize(resolved):
                    raise RuntimeError(f"No copy was written at {resolved} (SaveAs3 returned {returned}; "
                                       f"SaveAs errors={errors.value}, warnings={warnings.value}).")
            after = _path()
            if before != after and not (before and after and _same(before, after)):
                raise RuntimeError(f"Source document path changed while saving a copy: {before!r} -> {after!r}.")
            return {
                "file_path": resolved,
                "current_path": after or None,
                "kept_original": _same(after, before) if before and after else None,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("save_copy", _copy),
        )

    async def rebuild_model(
        self, top_level_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Force a rebuild and report exactly which features fail and why.

        Args:
            top_level_only: Rebuild only the top level of an assembly.
                Defaults to False (full rebuild).

        Returns:
            AdapterResult[dict[str, Any]]: ``rebuilt``, ``top_level_only``,
            ``errors`` (see ``rebuild_diagnostics.explain``), ``error_count``,
            ``warning_count`` and a one-line ``summary``. ERROR - still
            carrying that ``data`` - when any error-severity entry remains or
            SolidWorks reports the rebuild itself failed.
        """
        from .com_utils import strip_op_prefix
        from .rebuild_diagnostics import explain, summarize
        from .rebuild_inspector import collect_rebuild_issues

        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _rebuild() -> dict[str, Any]:
            model = adapter.currentModel
            # ForceRebuild3 returns False whenever a feature fails to rebuild
            # (confirmed live 2026-10-13), so False is not "the rebuild call
            # broke" - collect the per-feature issues either way and only fall
            # back to a generic failure when SolidWorks names none.
            rebuilt = bool(model.ForceRebuild3(top_level_only))
            entries = [explain(i) for i in collect_rebuild_issues(adapter, model)]
            error_count, warning_count, summary = summarize(entries)
            if not rebuilt and not error_count:
                # Keep any warnings in data; only the cause is unnamed.
                summary = (
                    "SolidWorks reported that the rebuild failed (ForceRebuild3 "
                    "returned False) but listed no failing feature."
                    + (f" Warnings: {summary}" if warning_count else "")
                )
            return {
                "rebuilt": rebuilt,
                "top_level_only": top_level_only,
                "errors": entries,
                "error_count": error_count,
                "warning_count": warning_count,
                "summary": summary,
            }

        result = cast(
            "AdapterResult[dict[str, Any]]",
            adapter._handle_com_operation("rebuild_model", _rebuild),
        )
        if not result.is_success:
            result.error = strip_op_prefix(result.error, "rebuild_model")
        elif result.data and (result.data["error_count"] or not result.data["rebuilt"]):
            result.status = AdapterResultStatus.ERROR
            result.error = result.data["summary"]
        return result

    async def get_model_info(self) -> AdapterResult[dict[str, Any]]:
        """Collect summary metadata about the active model.

        Returns:
            AdapterResult[dict[str, Any]]: Model information payload.
        """
        adapter = self._adapter(self)
        # Resync from ActiveDoc: the user may have opened or switched
        # documents in the SolidWorks UI since the last tool call (issue #91).
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get_info() -> dict[str, Any]:
            """Get model information."""
            config_name = _active_configuration(adapter)
            # Try GetSaveFlag (method) first, fallback to property
            is_dirty_raw = adapter._attempt(
                lambda: adapter._get_attr_or_call(adapter.currentModel, "GetSaveFlag"),
                default=None,
            )
            is_dirty = bool(is_dirty_raw) if is_dirty_raw is not None else None
            feature_count = adapter._attempt(
                lambda: int(
                    adapter.currentModel.FeatureManager.GetFeatureCount(True) or 0
                ),
                default=0,
            )
            rebuild_status_raw = adapter._attempt(
                lambda: adapter.currentModel.GetRebuildStatus(), default=None
            )
            # GetRebuildStatus returns 0=ok, 1=needs rebuild, or None=failed
            rebuild_status = (
                rebuild_status_raw if rebuild_status_raw is not None else None
            )
            return {
                "title": adapter._get_attr_or_call(adapter.currentModel, "GetTitle"),
                "path": adapter._get_attr_or_call(adapter.currentModel, "GetPathName"),
                "type": adapter._get_document_type(),
                "configuration": config_name,
                "is_dirty": is_dirty,
                "feature_count": feature_count,
                "sketch_active": adapter._attempt(lambda: adapter.currentModel.SketchManager.ActiveSketch is not None),
                "rebuild_status": rebuild_status,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_model_info", _get_info),
        )

    async def list_open_documents(self, active_only: bool = False) -> AdapterResult[list[dict[str, Any]]]:
        """Enumerate every document currently open in SolidWorks.

        Read-only: uses ``ISldWorks::GetDocuments`` and does not touch the
        active-document selection. Each entry carries ``title``, ``path``,
        ``type`` (``Part`` / ``Assembly`` / ``Drawing`` / ``Unknown``) and
        ``is_active``.

        Returns:
            AdapterResult[list[dict[str, Any]]]: One entry per open document
            (possibly empty). ``ERROR`` only when not connected.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _list() -> list[dict[str, Any]]:
            app = adapter.swApp

            if active_only:
                active = app.ActiveDoc
                if active is None:
                    adapter._part_snapshot = None
                    return []
                title = adapter._get_attr_or_call(active, "GetTitle")
                path = adapter._get_attr_or_call(active, "GetPathName")
                if not title and not path:
                    raise LookupError("Could not identify the active SolidWorks document")
                doc_type = adapter._get_attr_or_call(active, "GetType")
                doc = {"title": title, "path": path or "", "is_active": True,
                       "type": _DOC_TYPE_NAMES.get(doc_type, "Unknown")}
                if getattr(adapter, "_part_snapshot", None):
                    token = adapter._active_body_token(active)
                    if token:
                        doc["body_snapshot_id"] = token
                return [doc]

            docs = _coerce_dispatch_sequence(app.GetDocuments())
            active = app.ActiveDoc
            active_title = (
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(active, "GetTitle"), default=None
                )
                if active is not None
                else None
            )
            active_path = (
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(active, "GetPathName"),
                    default=None,
                )
                if active is not None
                else None
            )
            return [
                _describe_open_document(adapter, d, active_title, active_path)
                for d in docs
            ]

        return cast(
            AdapterResult[list[dict[str, Any]]],
            adapter._handle_com_operation("list_open_documents", _list),
        )

    async def activate_document(
        self, title_or_path: str
    ) -> AdapterResult[dict[str, Any]]:
        """Make an already-open document the active one.

        Matches saved documents by full path and unsaved documents by exact
        title (case-insensitive), then calls
        ``ISldWorks::ActivateDoc3`` and updates the adapter's tracked
        ``currentModel``. The resulting ``ActiveDoc`` is read back and a
        mismatch is reported as an error.

        Args:
            title_or_path: A full path or an unsaved document's window title.

        Returns:
            AdapterResult[dict[str, Any]]: ``activated`` (the title switched
            to) and ``verified`` (bool, or ``None`` when the readback could
            not be performed). ``ERROR`` when not connected, the argument is
            blank, or nothing open matches.
        """
        adapter = self._adapter(self)
        if not adapter.is_connected():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )
        target = (title_or_path or "").strip()
        if not target:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="title_or_path is required"
            )

        def _activate() -> dict[str, Any]:
            app = adapter.swApp

            docs = _open_documents(adapter)
            matches = [doc for doc in docs if matches_document(target, doc["path"], doc["title"])]
            if len(matches) != 1 or not matches[0]["title"]:
                raise ValueError(f"Cannot identify one open document for {target!r}. Use its full path.")
            match = matches[0]

            def active_matches() -> bool:
                active = getattr(app, "ActiveDoc", None)
                if active is None:
                    return False
                path = adapter._get_attr_or_call(active, "GetPathName")
                return matches_document(match["path"] or match["title"], path, adapter._get_attr_or_call(active, "GetTitle"))

            if not active_matches():
                if match["path"]:
                    adapter._attempt(lambda: app.ActivateDoc3(match["path"], False, 0, _byref_int()))
                same_titles = sum((doc["title"] or "").casefold() == match["title"].casefold() for doc in docs)
                if not active_matches() and same_titles == 1:
                    adapter._attempt(lambda: app.ActivateDoc3(match["title"], False, 0, _byref_int()))
            if not active_matches():
                raise RuntimeError(f"SolidWorks did not activate the requested document {target!r}.")
            self._sync_current_model_from_active()
            return {"activated": match["title"], "path": match["path"], "verified": True}

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("activate_document", _activate),
        )

    async def list_configurations(self) -> AdapterResult[list[str]]:
        """List all configuration names on the active model.

        Returns:
            AdapterResult[list[str]]: Configuration names, or empty list when unavailable.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="No active model",
            )

        def _list() -> list[str]:
            """List configurations."""
            raw_names = getattr(adapter.currentModel, "GetConfigurationNames", None)
            names = raw_names() if callable(raw_names) else raw_names
            if names is None:
                names = []
            if isinstance(names, str):
                return [names]

            normalized_names = [str(name) for name in names]
            if normalized_names:
                return normalized_names

            active_config = adapter._attempt(
                lambda: adapter.currentModel.GetActiveConfiguration(), default=None
            )
            # IConfiguration.Name is a property; it has no GetName method.
            active_name = adapter._attempt(
                lambda: adapter._get_attr_or_call(active_config, "Name"), default=None
            )
            if active_name:
                return [str(active_name)]
            return []

        return cast(
            AdapterResult[list[str]],
            adapter._handle_com_operation("list_configurations", _list),
        )

    async def get_mass_properties(self) -> AdapterResult[MassProperties]:
        """Get mass properties for the active model.

        Returns:
            AdapterResult[MassProperties]: Computed mass, volume, area, COM, and inertia.
        """
        adapter = self._adapter(self)
        # A document opened by an earlier session is active in SolidWorks but
        # untracked here, so resync before refusing.
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        def _get() -> MassProperties:
            """Get mass properties."""
            # Rebuilding on a preview read dirties the document and invalidates its version.
            if os.environ.get("ENGINEER_SW_PREVIEW") != "1":
                adapter._attempt(
                    lambda: adapter.currentModel.ForceRebuild3(False), default=None
                )

            # Primary: Extension.CreateMassProperty() object API (most detailed)
            mass_props = adapter._attempt(
                lambda: adapter.currentModel.Extension.CreateMassProperty(),
                default=None,
            )

            if mass_props:
                volume = mass_props.Volume * 1e9
                surface_area = mass_props.SurfaceArea * 1e6
                mass = mass_props.Mass

                center_of_mass = [0.0, 0.0, 0.0]
                com = adapter._attempt(lambda: mass_props.CenterOfMass, default=None)
                if isinstance(com, (list, tuple)) and len(com) >= 3:
                    center_of_mass = [com[0] * 1000, com[1] * 1000, com[2] * 1000]

                moi = adapter._attempt(
                    lambda: mass_props.GetMomentOfInertia(0), default=None
                )
                if not isinstance(moi, (list, tuple)) or len(moi) < 9:
                    moi = [0.0] * 9
            else:
                # Fallback: GetMassProperties as attribute (tuple) or callable (SW 2022)
                gmp = getattr(adapter.currentModel, "GetMassProperties", None)
                if callable(gmp):
                    raw = adapter._attempt(gmp, default=None)
                elif isinstance(gmp, (list, tuple)):
                    raw = gmp
                else:
                    raw = None

                if not isinstance(raw, (list, tuple)) or len(raw) < 6:
                    raise Exception("Failed to get mass properties")

                center_of_mass = [
                    raw[0] * 1000.0,
                    raw[1] * 1000.0,
                    raw[2] * 1000.0,
                ]
                volume = raw[3] * 1e9
                surface_area = raw[4] * 1e6
                mass = raw[5]

                # GetMassProperties gives Lxx, Lyy, Lzz, Lxy, Lzx, Lyz at
                # 6-11 (API docs); moi is the row-major 3 x 3 tensor that
                # IMassProperty.GetMomentOfInertia returns.
                moi = [0.0] * 9
                if len(raw) >= 12:
                    moi[0] = raw[6]
                    moi[4] = raw[7]
                    moi[8] = raw[8]
                    moi[1] = raw[9]  # Lxy
                    moi[2] = raw[10]  # Lzx = Ixz
                    moi[5] = raw[11]  # Lyz

            return MassProperties(
                volume=volume,
                surface_area=surface_area,
                mass=mass,
                center_of_mass=center_of_mass,
                moments_of_inertia={
                    "Ixx": moi[0],
                    "Iyy": moi[4],
                    "Izz": moi[8],
                    "Ixy": moi[1],
                    "Ixz": moi[2],
                    "Iyz": moi[5],
                },
            )

        return cast(
            AdapterResult[MassProperties],
            adapter._handle_com_operation("get_mass_properties", _get),
        )

    async def get_model_geometry_summary(self) -> AdapterResult[dict[str, Any]]:
        """Summarise the active part or assembly without rebuilding it.

        Unlike ``get_mass_properties`` this never calls ``ForceRebuild3``, so
        it leaves the live selection intact (COM pitfall #23) and can be read
        right before a feature call. A value that cannot be read is ``None``.

        Returns:
            AdapterResult[dict[str, Any]]: See
            ``SolidWorksAdapter.get_model_geometry_summary``.
        """
        adapter = self._adapter(self)

        def _summarise() -> dict[str, Any]:
            model = self._sync_current_model_from_active()
            doc_type = _doc_type(adapter)
            if doc_type not in (1, 2):
                raise ValueError("get_model_geometry_summary needs an active part or assembly.")
            summary: dict[str, Any] = {}
            if doc_type == 1:
                part = _sw_type_info.flagged(model, "IPartDoc")
                bodies = _solid_bodies(adapter, part)
                volume = _bodies_volume_mm3(adapter, bodies)
                summary["volume_mm3"] = (
                    volume if volume is not None else _model_volume_mm3(adapter, model)
                )
                box = _extreme_point_box(adapter, bodies or [])
                if box is None:
                    box = _box_from_metres(
                        adapter._attempt(lambda: part.GetPartBox(True), default=None),
                        "part_box",
                    )
                summary["document_type"] = "part"
                summary["solid_body_count"] = None if bodies is None else len(bodies)
            else:
                assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
                summary["volume_mm3"] = _model_volume_mm3(adapter, model)
                box = None
                try:
                    entries = adapter._list_assembly_bodies(model, include_volume=False)["bodies"]
                    if entries:
                        boxes = [row["bounding_box_mm"] for row in entries]
                        low = [min(box["min"][axis] for box in boxes) for axis in range(3)]
                        high = [max(box["max"][axis] for box in boxes) for axis in range(3)]
                        box = {"min": low, "max": high,
                               "size": [round(b - a, 4) for a, b in zip(low, high, strict=True)],
                               "method": "assembly_body_extreme_points"}
                except Exception as error:
                    summary["bounding_box_error"] = str(error)
                summary["document_type"] = "assembly"
                summary["solid_body_count"] = None
                summary["component_count"] = len(_component_names(adapter, assembly))
                summary["mate_count"] = _assembly_mate_count(adapter, model)
            summary["bounding_box_method"] = box.pop("method") if box else None
            summary["bounding_box_mm"] = box
            return summary

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_model_geometry_summary", _summarise),
        )

    async def get_application_info(self) -> AdapterResult[dict[str, Any]]:
        """Read SolidWorks' revision, language and default templates.

        Each value is read on its own, so one unreadable value is ``None``
        and the rest still come back. Templates are reported by file name
        only, so no path under the user's profile leaves the adapter.

        Returns:
            AdapterResult[dict[str, Any]]: See
            ``SolidWorksAdapter.get_application_info``.
        """
        adapter = self._adapter(self)
        app = adapter.swApp
        if app is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="Not connected to SolidWorks"
            )

        def _text(read: Any) -> str | None:
            value = adapter._attempt(read, default=None)
            return str(value) if value else None

        def _template(preference: int) -> dict[str, Any]:
            path = _text(lambda: app.GetUserPreferenceStringValue(preference))
            return {
                "file_name": os.path.basename(path) if path else None,
                "exists": bool(path) and os.path.isfile(str(path)),
            }

        def _read() -> dict[str, Any]:
            return {
                "revision": _text(
                    lambda: adapter._get_attr_or_call(app, "RevisionNumber")
                ),
                "language": _text(lambda: app.GetCurrentLanguage()),
                "templates": {
                    kind: _template(preference)
                    for kind, preference in _SW_DEFAULT_TEMPLATES.items()
                },
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("get_application_info", _read),
        )

    async def pack_and_go_assembly(
        self,
        source_path: str,
        target_dir: str,
    ) -> AdapterResult[dict[str, Any]]:
        """Copy an assembly and every file it uses into one folder.

        SolidWorks lists the files (``IModelDoc2.GetDependencies2``) and each
        is copied, as saved on disk, into ``target_dir`` under its own name.
        The copy opens with its own parts: SolidWorks looks for a referenced
        file in the assembly's folder before the stored path. (SolidWorks'
        own Pack and Go, ``IPackAndGo``, listed only the assembly on
        SolidWorks 2026.) No document is closed or changed.

        Args:
            source_path: The ``.sldasm`` file.
            target_dir: The folder to copy into; created if needed. A file
                already there with a copied file's name is replaced.

        Returns:
            AdapterResult[dict]: ``source_assembly``, ``target_dir``,
            ``copied_files``, ``source_files`` and ``unsaved_changes`` (the
            files open with changes the copy doesn't have).
        """
        adapter = self._adapter(self)
        source = Path(source_path)
        out_dir = Path(target_dir)

        def _pack() -> dict[str, Any]:
            model = _open_or_find_assembly(adapter, source)
            _sw_type_info.flag_doc(model, 2)
            adapter.currentModel = model
            listed = dependency_paths(model.GetDependencies2(True, True, False))
            files = _files_to_pack(source, listed, out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            copied = [str(shutil.copy2(f, out_dir / f.name)) for f in files]
            unsaved = [
                f.name
                for f in files
                if adapter._attempt(
                    lambda f=f: bool(
                        adapter._get_attr_or_call(
                            adapter.swApp.GetOpenDocumentByName(str(f)),
                            "GetSaveFlag",
                        )
                    ),
                    default=False,
                )
            ]
            return {
                "source_assembly": str(source),
                "target_dir": str(out_dir),
                "copied_files": sorted(copied),
                "source_files": [str(f) for f in files],
                "unsaved_changes": unsaved,
            }

        result = adapter._handle_com_operation("pack_and_go_assembly", _pack)
        if not result.is_success:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Pack and Go failed: {result.error}",
            )
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data=result.data,
            execution_time=result.execution_time,
        )

    async def insert_component(
        self, file_path: str, x: float = 0.0, y: float = 0.0, z: float = 0.0
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a part or sub-assembly into the active assembly.

        Wraps ``IAssemblyDoc::AddComponent4(CompName, ConfigName, X, Y, Z)``,
        falling back to ``AddComponent5``.  Position is in **millimetres**.

        **The component file must contain solid geometry.**  SolidWorks
        silently refuses to insert an empty part — every overload returns
        ``None`` and the component count stays put.  That behaviour is what
        made this look unimplementable until the ``save_file`` bug that was
        writing empty parts got fixed.

        Reuse a loaded document with the requested full path. After insertion,
        confirm that one new component references that path.

        Args:
            file_path (str): Absolute path to the ``.sldprt`` or ``.sldasm``.
            x (float): X position in millimetres.
            y (float): Y position in millimetres.
            z (float): Z position in millimetres.

        Returns:
            AdapterResult[dict[str, Any]]: Component name and before/after
            counts.  ``ERROR`` when the active document is not an assembly, the
            file is missing, or nothing was inserted.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.insert_component(r"C:\\parts\\bracket.sldprt", 0, 0, 0)
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        path = os.path.abspath(file_path)
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Component file not found: {file_path}",
            )

        doc_type = _doc_type(adapter)
        if doc_type != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "insert_component requires an assembly document "
                    f"(active document type is {doc_type!r}, expected 2). "
                    "Call create_assembly first."
                ),
            )

        def _insert() -> dict[str, Any]:
            model = adapter.currentModel
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
            before = _component_names(adapter, assembly)

            _prepare_insert_documents(adapter, model, [path], load_all=True)

            component = adapter._attempt(
                lambda: assembly.AddComponent4(
                    path, "", x / 1000.0, y / 1000.0, z / 1000.0
                ),
                default=None,
            )
            if component is None and _component_names(adapter, assembly) == before:
                component = adapter._attempt(
                    lambda: assembly.AddComponent5(
                        path,
                        0,
                        "",
                        False,
                        "",
                        x / 1000.0,
                        y / 1000.0,
                        z / 1000.0,
                    ),
                    default=None,
                )

            adapter._attempt(lambda: assembly.EditRebuild3(), default=None)

            after = _component_pairs(adapter, assembly)
            added = [(name, instance) for name, instance in after if name not in before]
            if len(after) <= len(before):
                raise Exception(
                    f"Component was not inserted - the assembly still has "
                    f"{len(after)} component(s). The most common cause is a "
                    f"part with no solid geometry: SolidWorks refuses those "
                    f"silently. Check '{file_path}' opens with a body."
                )
            if len(after) != len(before) + 1 or len(added) != 1:
                raise RuntimeError(f"Could not identify a single new component after inserting {path!r}.")

            added_name, instance = added[0]
            actual_path = adapter._attempt(lambda: adapter._get_attr_or_call(instance, "GetPathName"), default=None)
            if not _same_document_path(actual_path, path):
                raise RuntimeError(f"Inserted component {added_name!r} references {actual_path!r}, expected {path!r}.")
            return {
                "component": added_name,
                "file_path": path,
                "position": {"x": x, "y": y, "z": z},
                "components_before": len(before),
                "components_after": len(after),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("insert_component", _insert),
        )

    async def insert_components(self, components: list[dict[str, Any]]) -> AdapterResult[dict[str, Any]]:
        """Insert a batch via one AddComponents3 call and identify each new component."""
        adapter = self._adapter(self)

        def _insert_many():
            model = self._sync_current_model_from_active()
            if model is None or _doc_type(adapter) != 2:
                raise ValueError("insert_components requires an active assembly.")
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
            paths = [os.path.abspath(row["file_path"]) for row in components]
            for path in paths:
                if Path(path).suffix.casefold() not in {".sldprt", ".sldasm"} or not os.path.isfile(path):
                    raise ValueError(f"Expected an existing part or assembly: {path}")
            positions = [tuple(float(row[axis]) for axis in ("x", "y", "z")) for row in components]
            transforms = []
            for x, y, z in positions:
                transforms.extend([1., 0., 0., 0., 1., 0., 0., 0., 1., x / 1000, y / 1000, z / 1000, 1., 0., 0., 0.])
            _prepare_insert_documents(adapter, model, paths)
            before = set(_component_names(adapter, assembly))
            _, com_error = adapter._attempt_with_error(lambda: assembly.AddComponents3(
                string_array(paths), double_array(transforms), string_array([""] * len(paths))
            ))
            available = []
            after = _component_pairs(adapter, assembly)
            for name, component in after:
                if name in before or component is None:
                    continue
                actual_path = adapter._attempt(lambda: adapter._get_attr_or_call(component, "GetPathName"), default=None)
                transform = adapter._attempt(lambda: component.Transform2.ArrayData, default=None)
                translation = tuple(float(v) * 1000 for v in transform[9:12]) if isinstance(transform, (tuple, list)) and len(transform) >= 12 else None
                available.append((name, actual_path, translation))
            rows = []
            pending = []
            for request_index, (path, position) in enumerate(zip(paths, positions, strict=True)):
                matching = [index for index, (_, actual, _) in enumerate(available) if _same_document_path(actual, path)]
                placed = next((index for index in matching if available[index][2] is not None
                               and all(abs(a - b) <= 1e-3 for a, b in zip(available[index][2], position, strict=True))), None)
                if placed is None:
                    pending.append((request_index, path, position))
                    continue
                name, actual_path, _ = available.pop(placed)
                rows.append({"request_index": request_index, "file_path": actual_path, "component": name,
                             "status": "success", "position": dict(zip(("x", "y", "z"), position, strict=True)),
                             "position_verified": True})

            # AddComponents3 can complete while SolidWorks returns incomplete or stale
            # component transforms. If the full count and exact path multiset agree,
            # report insertion as successful and expose the missing position check.
            # Never use this fallback when COM reported an error or any component/path
            # is missing, since that could hide a genuinely partial insertion.
            expected_delta = len(components)
            exact_batch_present = (
                com_error is None
                and len(after) - len(before) == expected_delta
                and len(available) == len(pending)
                and all(
                    sum(_same_document_path(actual, path) for _, actual, _ in available)
                    == sum(_same_document_path(requested, path) for _, requested, _ in pending)
                    for _, path, _ in pending
                )
            )
            if pending and exact_batch_present:
                for request_index, path, position in pending:
                    match = next((index for index, (_, actual, _) in enumerate(available)
                                  if _same_document_path(actual, path)), None)
                    if match is None:
                        break
                    name, actual_path, _ = available.pop(match)
                    rows.append({"request_index": request_index, "file_path": actual_path, "component": name,
                                 "status": "success", "position": dict(zip(("x", "y", "z"), position, strict=True)),
                                 "position_verified": False,
                                 "warning": "Inserted and matched by exact file path; SolidWorks did not return a verifiable instance transform."})

            rows.sort(key=lambda row: row["request_index"])
            for row in rows:
                row.pop("request_index", None)
            for request_index, path, _ in pending:
                if not any(row.get("file_path") and _same_document_path(row["file_path"], path)
                           and row.get("position_verified") is False for row in rows):
                    rows.append({"file_path": path, "status": "error",
                                 "error": "Could not confirm a new instance at the requested path and position."})
            return {"components": rows, "components_before": len(before), "components_after": len(after),
                    "position_unverified_count": sum(row.get("position_verified") is False for row in rows),
                    "unmatched_components": [name for name, _, _ in available],
                    **({"com_error": str(com_error)} if com_error is not None else {})}

        return cast(AdapterResult[dict[str, Any]], adapter._handle_com_operation("insert_components", _insert_many))

    async def mechanism(self, request: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        from .mechanism import execute
        adapter = self._adapter(self)
        return adapter._handle_com_operation(request["action"], lambda: execute(adapter, request))

    async def add_mate(
        self,
        component_a: str | ComponentReference,
        component_b: str | ComponentReference,
        entity_a: str = "Front Plane",
        entity_b: str = "Front Plane",
        mate_type: str = "coincident",
        alignment: str = "aligned",
        distance: float = 0.0,
        angle: float = 0.0,
        face_a: list[float] | None = None,
        face_b: list[float] | None = None,
        mechanical: dict[str, Any] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Mate two components together.

        Wraps ``IAssemblyDoc::AddMate5``. A named entity (a reference plane or
        axis) is selected via ``IComponent2::FeatureByName`` +
        ``IFeature::Select2``. A face is given as a point on it in the
        component's own part coordinates: the face is found among *that
        component's* faces only (``IComponent2::GetBodies2``, which report
        part coordinates; measured on SW 2026) and selected with
        ``IEntity::Select4``. Searching one component means a pin and the
        hole it sits in, whose surfaces share points, can't be confused.

        Args:
            component_a (str): First component instance name, as reported by
                :meth:`list_components`.
            component_b (str): Second component instance name.
            entity_a (str): Named feature on the first component.
            entity_b (str): Named feature on the second component.
            mate_type (str): ``coincident``, ``concentric``, ``perpendicular``,
                ``parallel``, ``tangent``, ``distance`` or ``angle``.
            alignment (str): ``aligned``, ``anti_aligned`` or ``closest``.
            distance (float): Distance in millimetres, for a distance mate.
            angle (float): Angle in degrees, for an angle mate.
            face_a (list[float] | None): ``[x, y, z]`` mm on a face of the
                first component, in its part coordinates; used instead of
                ``entity_a``.
            face_b (list[float] | None): The same for the second component.

        Returns:
            AdapterResult[dict[str, Any]]: The mate created, plus the bounding
            box before and after so the caller can see what moved.  ``ERROR``
            when the entities cannot be selected or SolidWorks rejects the
            mate.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.add_mate("plate-1", "plate-2")
        """
        adapter = self._adapter(self)
        mate_key = str(mate_type).strip().lower()
        import json
        from .mechanism import (
            TYPES, create_mechanical, describe_mate, mate_difference, correct_screw_pitch, reciprocal_gear_write,
        )
        if mate_key in TYPES and not mechanical:
            return AdapterResult(status=AdapterResultStatus.ERROR, error="Missing mechanical mate parameters")
        if mate_key not in _MATE_TYPES and mate_key not in TYPES:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown mate type '{mate_type}'. "
                    f"Use one of: {', '.join(sorted(_MATE_TYPES))}."
                ),
            )
        align_key = str(alignment).strip().lower()
        if align_key not in _MATE_ALIGNMENTS:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown alignment '{alignment}'. "
                    f"Use one of: {', '.join(sorted(_MATE_ALIGNMENTS))}."
                ),
            )

        def _create_mate(gear_write=None) -> dict[str, Any]:
            from .rebuild_inspector import collect_rebuild_issues

            model, assembly, identity, inventory = _active_assembly_inventory(adapter)
            first = resolve_component(component_a, inventory, identity)
            second = resolve_component(component_b, inventory, identity)
            names = [first[0], second[0]]
            origin_mate = any(point is None and default_entities.default_index(entity) == 3
                              for entity, point in ((entity_a, face_a), (entity_b, face_b)))
            if origin_mate and (mate_key not in {"distance", "coincident"} or
                                face_a is not None or face_b is not None):
                raise ValueError("Origin points require a distance or coincident mate to a default plane")
            if names[0] == names[1]:
                raise ValueError(f"Both mate references resolve to {names[0]!r} in {identity!r}.")
            mates_before = _assembly_mate_features(adapter, model)
            resolved_faces = {}

            adapter._attempt(lambda: model.ClearSelection2(True), default=None)
            if mate_key != "lock":
                for index, ((component_name, _, wrapped), entity_name, point) in enumerate(
                    zip((first, second), (entity_a, entity_b), (face_a, face_b))
                ):
                    if point is not None:
                        field = "face_b" if index else "face_a"
                        try:
                            wall = _select_component_face(
                                adapter, model, wrapped, component_name, point, index > 0, mate_key
                            )
                        except LookupError as exc:
                            failure = {"code": "MATE_FACE_NOT_FOUND", "mate": mate_key, "field": field,
                                       "component": component_name, "partPointMm": point, "rollback": "not_needed",
                                       "reason": str(exc)}
                            raise ValueError("MATE_FAILURE " + json.dumps(failure, ensure_ascii=False)) from exc
                        if wall is not None:
                            resolved_faces[field] = {"component": component_name, "axisPointMm": point, "wallPointMm": wall}
                        continue
                    # A default plane is found in the component's own tree, in
                    # any language (#262, fixed in 2.2.0).
                    local_name = default_entities.entity_name(
                        adapter, entity_name, owner=wrapped
                    )
                    feature = adapter._attempt(
                        lambda w=wrapped, e=local_name: w.FeatureByName(e), default=None
                    )
                    if feature is None:
                        raise Exception(
                            f"'{entity_name}' not found on {component_name}. "
                            "Only named tree features (reference planes and axes) "
                            "can be selected here."
                        )
                    if default_entities.default_index(entity_name) == 3:
                        _select_component_origin(adapter, model, feature, component_name, index > 0)
                        continue
                    flagged = _as_com(adapter, feature, "IFeature")
                    if flagged is None or not adapter._attempt(
                        lambda f=flagged, a=index > 0: f.Select2(a, 0), default=False
                    ):
                        raise Exception(
                            f"Failed to select '{entity_name}' on {component_name}"
                        )

                selected = adapter._attempt(
                    lambda: model.SelectionManager.GetSelectedObjectCount2(-1), default=0
                )
                if selected != 2:
                    raise Exception(
                        f"Expected 2 selected entities for the mate, got {selected}"
                    )

            transforms_before = _component_transforms(adapter, assembly)
            flip = origin_mate and _origin_distance_flip(
                names, (entity_a, entity_b), transforms_before, distance if mate_key == "distance" else 0
            )
            status = _byref_int()
            verified = None
            if mate_key == "lock":
                from .lock_batch import create_lock

                if (mates_before is None or not set(names) <= transforms_before.keys()
                        or face_a is not None or face_b is not None):
                    raise ValueError("Lock requires two readable components and no face selectors")
                mate = create_lock(assembly, first[2], second[2])
                error_status = None
            elif mate_key in TYPES:
                if mates_before is None:
                    raise ValueError("Cannot verify existing mates")
                mate = create_mechanical(assembly, model.SelectionManager, mate_key, _MATE_ALIGNMENTS[align_key],
                                         gear_write or mechanical)
                error_status = None
            else:
                mate = adapter._attempt(
                    lambda: assembly.AddMate5(
                        _MATE_TYPES[mate_key],
                        _MATE_ALIGNMENTS[align_key],
                        flip,
                        distance / 1000.0,  # Distance (m)
                        distance / 1000.0,  # upper limit
                        distance / 1000.0,  # lower limit
                        0.0,  # gear ratio numerator
                        0.0,  # gear ratio denominator
                        math.radians(float(angle)),
                        math.radians(float(angle)),
                        math.radians(float(angle)),
                        False,  # ForPositioningOnly
                        False,  # LockRotation
                        0,  # WidthMateOption
                        status,
                    ),
                    default=None,
                )
                error_status = getattr(status, "value", None)
            model.ClearSelection2(True)
            rejected = mate is None or error_status not in (None, 1)
            rebuilt = (adapter._attempt(lambda: model.EditRebuild3(), default=False)
                       or adapter._attempt(lambda: model.ForceRebuild3(False), default=False)) if not rejected else False
            issues = collect_rebuild_issues(adapter, model) if not rejected else []
            errors = [issue.feature for issue in issues if not issue.is_warning]
            mismatch = None
            retry_write = None
            if (mechanical or mate_key == "lock" or origin_mate) and rebuilt and not rejected:
                after = _assembly_mate_features(adapter, model) or {}
                added = set(after) - set(mates_before or {})
                if len(added) == 1:
                    label = next(iter(added))
                    verified = adapter._attempt(lambda: describe_mate(adapter, after[label], label))
                if mate_key == "lock":
                    from .mechanism import _unchanged_pose

                    if (not verified or verified.get("type") != "lock"
                            or verified.get("suppressed") is not False
                            or set(verified.get("components", ())) != set(names)
                            or not _unchanged_pose(transforms_before, _component_transforms(adapter, assembly))):
                        mismatch = {"code": "LOCK_MISMATCH", "mate": "lock", "components": names}
                elif origin_mate:
                    from .mechanism import _unchanged_pose

                    mismatch = mate_difference(mate_key, names,
                                               {"value": distance} if mate_key == "distance" else {}, verified)
                    if not mismatch and not _unchanged_pose(transforms_before, _component_transforms(adapter, assembly)):
                        mismatch = {"code": "ORIGIN_MATE_MOVED", "mate": mate_key, "components": names}
                else:
                    mismatch = mate_difference(mate_key, names, mechanical, verified)
                if (not errors and mismatch and mate_key == "screw"
                        and mismatch["field"] == "travel_per_rev_mm" and verified
                        and verified.get("reverse") is mechanical["reverse"]):
                    try:
                        verified = correct_screw_pitch(adapter, model, after[label], verified, mechanical["travel_per_rev_mm"])
                        mismatch = mate_difference(mate_key, names, mechanical, verified)
                    except Exception as exc:
                        mismatch["correctionError"] = str(exc)[:160]
                if not errors and mismatch and mate_key == "gear" and gear_write is None:
                    retry_write = reciprocal_gear_write(names, mechanical, verified)
                if mismatch:
                    errors.append("Native mate readback differs from the requested definition")
            # swAddMateError_e reports 1 for success on this build (measured:
            # a mate that demonstrably moved a component returned 1).
            if rejected or not rebuilt or errors:
                if rejected:
                    reason = _MATE_ERRORS.get(error_status) or "Check that the selected entities can satisfy this mate."
                    if error_status == 5 and mate_key != "concentric":
                        reason = "The mate conflicts with existing constraints. Check the selected entities and earlier mates."
                    message = f"SolidWorks rejected the {mate_key} mate (error status {error_status!r}). {reason}"
                else:
                    message = ("Native mate verification failed after rebuild." if rebuilt and mismatch
                               else "SolidWorks did not rebuild the assembly after adding the mate.")
                    if errors:
                        message += " Failing features: " + ", ".join(errors[:5]) + "."
                def rejection(rollback):
                    detail = mismatch or {"code":"MATE_REJECTED" if rejected else "MATE_REBUILD_FAILED",
                                         "mate":mate_key,"components":list(names),"features":errors[:5]}
                    return "MATE_FAILURE " + json.dumps({
                        **detail, "rollback": rollback, "alignment": align_key,
                        "reverse": (mechanical or {}).get("reverse"),
                        "readReverse": (verified or {}).get("reverse"),
                        "references": names if mate_key == "lock" else [
                            mate_entity_label(entity_a, face_a), mate_entity_label(entity_b, face_b)],
                    }, ensure_ascii=False) + " " + message
                mates_after = _assembly_mate_features(adapter, model)
                removed = (mates_before is not None and mates_after is not None
                           and adapter._attempt(lambda: _remove_rejected_mate(adapter, model, mates_before, mates_after), False))
                if not removed:
                    raise RuntimeError(f"{rejection('unverified')} The rejected mate could not be isolated and removed safely.")
                restored = (adapter._attempt(lambda: model.ForceRebuild3(False), default=False)
                            and not any(not issue.is_warning for issue in collect_rebuild_issues(adapter, model)))
                positions = _component_transforms(adapter, assembly)
                same_positions = set(names) <= transforms_before.keys() and transforms_before == positions
                if restored and same_positions:
                    if retry_write:
                        # The second readback must match the ORIGINAL request.
                        result = _create_mate(gear_write=retry_write)
                        result["native"]["correction"] = {
                            "method": "reciprocal_gear_write", "before": mismatch,
                            "writtenPair": [retry_write["numerator"], retry_write["denominator"]],
                        }
                        return result
                    raise RuntimeError(f"{rejection('restored')} The previous mates and component placements were restored.")
                raise RuntimeError(f"{rejection('partial')} The prior mate list was restored. Rebuild or placement could not be verified.")

            transforms_after = _component_transforms(adapter, assembly)
            moved = sorted(
                name
                for name, matrix in transforms_after.items()
                if name in transforms_before and transforms_before[name] != matrix
            )
            # An empty snapshot means no transform could be read, which is
            # not the same as "nothing moved" - report it as unknown rather
            # than as a negative result the caller would read as fact.
            comparable = bool(transforms_before and transforms_before.keys() == transforms_after.keys()
                              and len(transforms_before) == len(inventory))
            return {
                "native": verified,
                **({"resolvedFaces": resolved_faces} if resolved_faces else {}),
                "mate_type": mate_key,
                "alignment": align_key,
                "components": names,
                "component_paths": [first[1], second[1]],
                "entities": names if mate_key == "lock" else [
                    mate_entity_label(entity_a, face_a),
                    mate_entity_label(entity_b, face_b),
                ],
                "distance": distance or None,
                "angle": angle or None,
                "moved_components": moved,
                **({"placement_mm": {
                    key: {"before": [v * 1000 for v in transforms_before[key][9:12]],
                          "after": [v * 1000 for v in transforms_after[key][9:12]]}
                    for key in moved
                }} if mate_key == "limit_distance" else {}),
                "geometry_moved": bool(moved) if comparable else None,
            }

        def _mate() -> dict[str, Any]:
            try:
                return _create_mate()
            finally:
                adapter._attempt(lambda: adapter.currentModel.ClearSelection2(True), default=None)

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("add_mate", _mate),
        )

    async def set_component_state(
        self,
        component: str | ComponentReference,
        fixed: bool | None = None,
        flexible: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Fix or float a component, and make a sub-assembly rigid or flexible.

        Fixing selects the component and calls ``IAssemblyDoc::FixComponent``
        or ``UnfixComponent``. Solving goes through
        ``IAssemblyDoc::CompConfigProperties5``, which also sets suppression,
        visibility, configuration, BOM and envelope for the selected
        component: each is read from the component first and passed back, so
        only solving changes.

        Args:
            component (str): Instance name, as ``list_components`` reports it.
            fixed (bool | None): True fixes it, False floats it.
            flexible (bool | None): True flexible, False rigid (sub-assemblies).

        Returns:
            AdapterResult[dict[str, Any]]: The state before and after.
        """
        adapter = self._adapter(self)
        if fixed is None and flexible is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="Nothing to change: give fixed, flexible or both.",
            )

        def _state() -> dict[str, Any]:
            model, assembly, identity, inventory = _active_assembly_inventory(adapter)
            name, path, target = resolve_component(component, inventory, identity)
            before = _component_state(adapter, target)
            sel_mgr = _sw_type_info.flagged(model.SelectionManager, "ISelectionMgr")

            try:
                _apply_component_state(model, assembly, target, before, fixed, flexible,
                                       sel_mgr.CreateSelectData())
            finally:
                adapter._attempt(lambda: model.ClearSelection2(True), default=None)
            adapter._attempt(lambda: model.EditRebuild3(), default=None)
            after = _component_state(adapter, target)
            if fixed is not None and after["fixed"] is not fixed:
                raise Exception(
                    f"{component} is still {'floating' if fixed else 'fixed'} "
                    "after the change."
                )
            return {"component": name, "file_path": path, "before": before, "after": after}

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("set_component_state", _state),
        )

    async def set_component_states(self, components: list[dict[str, Any]]) -> AdapterResult[dict[str, Any]]:
        """Resolve each component once and verify the changes after one rebuild."""
        adapter = self._adapter(self)
        if _doc_type(adapter) != 2:
            return AdapterResult(status=AdapterResultStatus.ERROR,
                                 error="set_component_states requires an assembly document")

        def update_states():
            model = adapter.currentModel
            assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
            names = [row["component"] for row in components]
            targets = _find_components(adapter, assembly, names, members=(
                "IsFixed", "GetSuppression2", "IsEnvelope", "Select4",
            ))
            before = {name: _component_state(adapter, targets[name]) for name in names}
            edits = [row for row in components if any(
                row.get(key) is not None and row[key] != before[row["component"]][key]
                for key in ("fixed", "flexible")
            )]
            errors = {}
            if edits:
                selection_manager = model.SelectionManager
                _sw_type_info.flag_members(selection_manager, "CreateSelectData")
                selection = selection_manager.CreateSelectData()
                try:
                    for row in edits:
                        name = row["component"]
                        try:
                            _apply_component_state(model, assembly, targets[name], before[name],
                                                   row.get("fixed"), row.get("flexible"), selection)
                        except ValueError as exc:
                            errors[name] = str(exc)
                finally:
                    adapter._attempt(lambda: model.ClearSelection2(True), default=None)
                model.EditRebuild3()

            rows = []
            for row in components:
                name = row["component"]
                after = _component_state(adapter, targets[name]) if edits else before[name]
                error = errors.get(name)
                if not error and any(row.get(key) is not None and row[key] is not after[key]
                                     for key in ("fixed", "flexible")):
                    error = "SolidWorks did not confirm the requested component state."
                rows.append({"component": name, "before": before[name], "after": after,
                             "status": "error" if error else "success", "error": error})
            return {"components": rows}

        return adapter._handle_com_operation("set_component_states", update_states)

    async def list_components(self) -> AdapterResult[dict[str, Any]]:
        """List the top-level components of the active assembly.

        Returns:
            AdapterResult[list[str]]: Component names, or an error when the
            active document is not an assembly.
        """
        adapter = self._adapter(self)
        def _list() -> dict[str, Any]:
            _, _, identity, inventory = _active_assembly_inventory(adapter)
            instances = []
            for name, path, component in inventory:
                item = {"name": name, "file_path": path or None}
                if component is not None:
                    data = adapter._attempt(lambda: component.Transform2.ArrayData, default=None)
                    if isinstance(data, (list, tuple)) and len(data) == 16 and all(
                        isinstance(v, (int, float)) and math.isfinite(v) for v in data
                    ):
                        item["transform"] = list(data)
                    config = adapter._attempt(lambda: component.ReferencedConfiguration, default=None)
                    if isinstance(config, str) and config:
                        item["configuration"] = config
                    fixed = adapter._attempt(lambda: adapter._get_attr_or_call(component, "IsFixed"), default=None)
                    if fixed is not None:
                        item["fixed"] = bool(fixed)
                    suppressed = adapter._attempt(lambda: adapter._get_attr_or_call(component, "IsSuppressed"), default=None)
                    if suppressed is not None:
                        item["suppressed"] = bool(suppressed)
                    model = adapter._attempt(lambda: adapter._get_attr_or_call(component, "GetModelDoc2"), default=None)
                    if model is not None:
                        dirty = adapter._attempt(lambda: adapter._get_attr_or_call(model, "GetSaveFlag"), default=None)
                        if dirty is not None:
                            item["dirty"] = bool(dirty)
                instances.append(item)
            return {"components": [name for name, _, _ in inventory], "assembly_path": identity,
                    "instances": instances}

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("list_components", _list),
        )

    def _require_drawing(self) -> AdapterResult[Any] | None:
        """Return an error result unless the active document is a drawing.

        Returns:
            AdapterResult[Any] | None: ``None`` when the active document is a
            drawing, otherwise the error to hand back.
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        doc_type = _doc_type(adapter)
        if doc_type != 3:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "This operation requires a drawing document "
                    f"(active document type is {doc_type!r}, expected 3). "
                    "Call create_drawing first."
                ),
            )
        return None

    def _place_view(self, payload: Any) -> AdapterResult[dict[str, Any]]:
        """Place one named view of a model on the active drawing sheet.

        Shared by ``create_drawing_view`` and ``add_drawing_view``, which are
        two registered tools reaching the same operation through different
        input schemas.

        Wraps ``IDrawingDoc::CreateDrawViewFromModelView3(ModelName, ViewName,
        LocX, LocY, LocZ)``. Position is accepted in millimetres and converted
        to metres. Success is confirmed by the sheet's view count going up:
        the call returns ``None`` for a model SolidWorks could not resolve, so
        its return value proves nothing on its own.

        Args:
            payload: Tool payload. Reads ``model_path``/``model_file``,
                ``orientation``/``view_type``, ``position_x``/``position_y``
                (or a two-element ``position``), and ``scale``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        model_path = _first(data, "model_path", "model_file", "path")
        if not model_path:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="A model path is required (model_path or model_file)",
            )

        path = os.path.abspath(str(model_path))
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Model file not found: {model_path}",
            )

        position = data.get("position")
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            x, y = float(position[0]), float(position[1])
        else:
            x = float(_first(data, "position_x", "x", default=100.0))
            y = float(_first(data, "position_y", "y", default=150.0))

        # With no orientation, a view_type that names a view ("top",
        # "isometric", or a model view's own "*Name") is the orientation; any
        # other ("orthographic") is front (#256: view_type alone used to leave
        # every view a front view; #262, fixed in 2.2.0: "*Isometrisch" fell back to front).
        view_type = str(_first(data, "view_type", default="")).strip()
        names_a_view = view_type.lower() in _NAMED_VIEWS or view_type.startswith("*")
        requested = str(
            _first(data, "orientation", default=view_type if names_a_view else "front")
        ).strip()
        view_name = _NAMED_VIEWS.get(requested.lower())
        if view_name is None and requested.startswith("*"):
            view_name = requested
        if view_name is None:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"Unknown orientation '{requested}'. Use one of: "
                    f"{', '.join(sorted(_NAMED_VIEWS))}, or a raw '*Name'."
                ),
            )

        try:
            scale = float(_first(data, "scale", default=0.0) or 0.0)
        except (TypeError, ValueError):
            # The DrawingCreationInput schema types scale as a string ratio
            # ("1:1"), which is not a view scale factor. Ignore it rather than
            # failing the whole call over a display preference.
            scale = 0.0

        def _add() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            before = _view_names(adapter, drawing)
            _, sheet_before = _sheet_reading(adapter, drawing)

            # The model has to be loaded before a view of it can be placed,
            # and OpenDoc6's errors/warnings out-params must be byref VARIANTs
            # - with pythoncom.Missing it returns None, the model stays
            # unloaded, and CreateDrawViewFromModelView3 then silently makes
            # no view.
            app = adapter.swApp
            doc_type = 2 if path.lower().endswith(".sldasm") else 1
            opened = adapter._attempt(
                lambda: app.OpenDoc6(path, doc_type, 1, "", _byref_int(), _byref_int()),
                default=None,
            )
            if not opened:
                raise Exception(
                    f"Could not load '{model_path}' - OpenDoc6 returned nothing."
                )

            # Opening the model made it active; the drawing has to be active
            # again before a view can be added to it.
            drawing_title = adapter._attempt(
                lambda: _sw_type_info.flagged(
                    adapter.currentModel, "IModelDoc2"
                ).GetTitle(),
                default=None,
            )
            if drawing_title:
                adapter._attempt(
                    lambda: app.ActivateDoc3(drawing_title, False, 0, _byref_int()),
                    default=None,
                )

            # A standard view goes by the model's own name for it, read from
            # its view list by position, so it is right in any language (#262, fixed in 2.2.0).
            local_view = default_entities.standard_view_name(adapter, opened, view_name)
            view = adapter._attempt(
                lambda: drawing.CreateDrawViewFromModelView3(
                    path, local_view, x / 1000.0, y / 1000.0, 0.0
                ),
                default=None,
            )

            after = _view_names(adapter, drawing)
            if len(after) <= len(before):
                raise Exception(
                    f"View was not created - the sheet still has {len(after)} "
                    f"view(s). Check that '{model_path}' opens on its own and "
                    f"that '{local_view}' is a valid named view for it."
                )

            added = [n for n in after if n not in before]
            new_view = added[-1] if added else after[-1]

            # The view's own scale: UseSheetScale off, then ScaleDecimal,
            # read back (#256: the view kept the sheet's scale, and
            # scale_applied tested setattr's return value, always None).
            scale_read = None
            if scale and view is not None:
                wrapped = _as_com(adapter, view, "IView")
                if wrapped is not None:
                    adapter._attempt(
                        lambda: setattr(wrapped, "UseSheetScale", 0), default=None
                    )
                    adapter._attempt(
                        lambda: setattr(wrapped, "ScaleDecimal", scale), default=None
                    )
                    scale_read = adapter._attempt(
                        lambda: float(wrapped.ScaleDecimal), default=None
                    )
            scale_applied = scale_read is not None and math.isclose(
                scale_read, scale, rel_tol=1e-6
            )

            # SolidWorks's "Automatically scale new drawing views" option
            # rescales an empty sheet to fit its first view (a 1:2 sheet read
            # 2:1). The scale is set back unless the caller asked for the fit;
            # the user's option itself is never touched.
            sheet, sheet_after = _sheet_reading(adapter, drawing)
            rescale_undone = None
            if (
                sheet_before is not None
                and sheet_after is not None
                and sheet_after[2:4] != sheet_before[2:4]
                and not _first(data, "fit_sheet_scale", default=False)
            ):
                rescale_undone = _scale_text(sheet_after)
                kept = sheet_before
                adapter._attempt(
                    lambda: sheet.SetScale(kept[2], kept[3], True, False),
                    default=None,
                )
                adapter._attempt(
                    lambda: adapter.currentModel.EditRebuild3(), default=None
                )
                _, sheet_after = _sheet_reading(adapter, drawing)
            fits_sheet = _on_paper(adapter, view, sheet_after) if sheet_after else None

            shows_exploded = None
            if _first(data, "exploded", default=False):
                shown = _as_com(adapter, view, "IView") if view is not None else None
                shows_exploded = bool(
                    shown is not None
                    and adapter._attempt(
                        lambda: shown.ShowExploded(True), default=False
                    )
                )
            return {
                "name": new_view,
                "model_path": path,
                "orientation": view_name,
                "exploded": shows_exploded,
                "position": {"x": x, "y": y},
                "scale": scale or None,
                "scale_applied": scale_applied if scale else None,
                "scale_read": scale_read,
                "views_before": len(before),
                "views_after": len(after),
                "sheet_scale": _scale_text(sheet_after) if sheet_after else None,
                "sheet_rescale_undone": rescale_undone,
                "fits_sheet": fits_sheet,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("create_drawing_view", _add),
        )

    async def create_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Place a view of a model on the active drawing sheet.

        Args:
            payload: Tool payload; see ``_place_view``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.

        Example::

            await adapter.create_drawing_view(
                {"model_path": r"C:\\parts\\bracket.sldprt", "orientation": "front"}
            )
        """
        return self._place_view(payload)

    async def add_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add a view of a model to the active drawing sheet.

        The same operation as ``create_drawing_view``; both tool entry points
        exist upstream and reach this one implementation.

        Args:
            payload: Tool payload; see ``_place_view``.

        Returns:
            AdapterResult[dict[str, Any]]: The new view's name and position.
        """
        return self._place_view(payload)

    async def create_technical_drawing(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Lay out the three standard views of a model on the active sheet.

        Wraps ``IDrawingDoc::Create3rdAngleViews2`` (or
        ``Create1stAngleViews2``), which places front, top and side in one
        call. Both return a bare boolean, so the view list before and after is
        what actually confirms the views exist.

        Args:
            payload: Tool payload. Reads ``model_path``/``model_file`` and
                ``third_angle`` (default ``True``; ``projection`` set to
                ``"first_angle"`` selects the other).

        Returns:
            AdapterResult[dict[str, Any]]: The view names that appeared.

        Example::

            await adapter.create_technical_drawing(
                {"model_file": r"C:\\parts\\bracket.sldprt"}
            )
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        model_path = _first(data, "model_path", "model_file", "path")
        if not model_path:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="A model path is required (model_path or model_file)",
            )

        path = os.path.abspath(str(model_path))
        if not os.path.exists(path):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Model file not found: {model_path}",
            )

        third_angle = bool(data.get("third_angle", True))
        if str(data.get("projection", "")).lower() in {"first", "first_angle"}:
            third_angle = False

        def _standard() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            before = _view_names(adapter, drawing)

            created = adapter._attempt(
                lambda: (
                    drawing.Create3rdAngleViews2(path)
                    if third_angle
                    else drawing.Create1stAngleViews2(path)
                ),
                default=False,
            )

            after = _view_names(adapter, drawing)
            added = [n for n in after if n not in before]
            if not added:
                raise Exception(
                    f"No views were created from '{model_path}' (the call "
                    f"returned {created!r}). Check the model has solid "
                    "geometry and opens on its own."
                )

            from .assembly_dimensions import dimension_assembly

            if path.lower().endswith(".sldasm"):
                dimensions = dimension_assembly(adapter, {
                    n: v for n, v in _drawing_view_items(adapter, drawing) if n in added
                })
            else:
                dimensions = adapter._import_dimensions(None, True, only_views=added)
            return {
                "views": added,
                "dimensions": dimensions,
                "model_path": path,
                "projection": "third_angle" if third_angle else "first_angle",
                "views_before": len(before),
                "views_after": len(after),
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("create_technical_drawing", _standard),
        )

    async def add_note(self, payload: Any = None) -> AdapterResult[dict[str, Any]]:
        """Place a text note on the active drawing sheet.

        Wraps ``IModelDoc2::InsertNote(Text)`` and then positions the returned
        annotation: ``InsertNote`` places the note wherever SolidWorks likes,
        so the position is applied afterwards via ``IAnnotation::SetPosition``.

        Args:
            payload: Tool payload. Reads ``text``, ``position_x``/``position_y``
                (or a two-element ``position``) in millimetres, and
                ``font_size`` in **points**, matching the tool schema.

        Returns:
            AdapterResult[dict[str, Any]]: The note text and where it landed.

        Example::

            await adapter.add_note(
                {"text": "MATERIAL: AISI 1018", "position_x": 200.0,
                 "position_y": 50.0}
            )
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        data = _payload(payload)
        text = _first(data, "text", "note", default="")
        if not text:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="add_note requires text",
            )

        position = data.get("position")
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            x, y = float(position[0]), float(position[1])
        else:
            x = float(_first(data, "position_x", "x", default=100.0))
            y = float(_first(data, "position_y", "y", default=50.0))

        # The schema expresses font size in points, not millimetres.
        font_points = float(_first(data, "font_size", default=0.0) or 0.0)
        font_mm = font_points * _POINTS_TO_MM

        def _add_note() -> dict[str, Any]:
            model = adapter.currentModel
            adapter._attempt(lambda: model.ClearSelection2(True), default=None)

            note = adapter._attempt(lambda: model.InsertNote(str(text)), default=None)
            if note is None:
                raise Exception(
                    "InsertNote returned nothing - the note was not created."
                )

            # The size first: it changes the note's extent.
            if font_mm:
                adapter._attempt(
                    lambda: _sw_type_info.flagged(note, "INote").SetTextFormat(
                        0, False, font_mm / 1000.0
                    ),
                    default=None,
                )

            positioned = False
            annotation = adapter._attempt(
                lambda: _sw_type_info.flagged(note, "INote").GetAnnotation(),
                default=None,
            )
            if annotation is not None:
                annotation = _sw_type_info.flagged(annotation, "IAnnotation")
                positioned = bool(
                    adapter._attempt(
                        lambda: annotation.SetPosition(x / 1000.0, y / 1000.0, 0.0),
                        default=False,
                    )
                )
            extent = (
                _note_top_left(adapter, note, annotation, x, y) if positioned else None
            )

            adapter._attempt(lambda: model.EditRebuild3(), default=None)
            return {
                "text": text,
                "position": {"x": x, "y": y},
                "positioned": positioned,
                "extent_mm": extent,
                "font_size_points": font_points or None,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("add_note", _add_note),
        )

    async def list_drawing_views(self) -> AdapterResult[list[str]]:
        """List the views on the active drawing.

        Returns:
            AdapterResult[list[str]]: View names, sheet formats excluded.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[list[str]]", guard)

        def _list_views() -> list[str]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            return _view_names(adapter, drawing)

        return cast(
            AdapterResult[list[str]],
            adapter._handle_com_operation("list_drawing_views", _list_views),
        )

    async def auto_center_marks(
        self,
        view_name: str,
        mark_holes: bool = True,
        mark_fillets: bool = False,
        mark_slots: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Auto-insert centre marks on circular features in a drawing view.

        Wraps ``IView::AutoInsertCenterMarks2`` (falling back to
        ``AutoInsertCenterMarks`` on older builds) using the document's
        default size/gap/font. ``IView::GetCenterMarkCount()`` returns 0
        regardless of marks actually present on SW 3DEXPERIENCE R2026x, so
        the count is derived instead from ``IView::GetAnnotations()``: the
        view's annotations are enumerated and those flagged as
        ``swCenterMarkSym`` (``swAnnotationType_e``) are counted.
        ``center_marks_before == center_marks_after == 0`` is reported when
        the annotation enumeration cannot be performed (COM unavailable or
        older builds).

        Adding nothing is still a success - the view may simply have no
        un-marked circular features.

        Args:
            view_name: Name of a view on the active drawing.
            mark_holes: Mark holes / bores. Defaults to ``True``.
            mark_fillets: Mark fillets. Defaults to ``False``.
            mark_slots: Mark slots. Defaults to ``True``.

        Returns:
            AdapterResult[dict[str, Any]]: The view, the feature types acted
            on, and ``center_marks_before`` / ``center_marks_after`` /
            ``center_marks_added``. ``ERROR`` when the active document is not
            a drawing, no feature type is selected, or the view is not found.
        """
        adapter = self._adapter(self)
        guard = self._require_drawing()
        if guard is not None:
            return cast("AdapterResult[dict[str, Any]]", guard)

        insert_type = (
            (_SW_CM_TYPE_HOLE if mark_holes else 0)
            | (_SW_CM_TYPE_FILLET if mark_fillets else 0)
            | (_SW_CM_TYPE_SLOT if mark_slots else 0)
        )
        if insert_type == 0:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "Select at least one feature type: mark_holes, "
                    "mark_fillets or mark_slots."
                ),
            )

        def _auto_marks() -> dict[str, Any]:
            drawing = _sw_type_info.flagged(adapter.currentModel, "IDrawingDoc")
            view = _resolve_drawing_view(adapter, drawing, view_name)
            if view is None:
                raise Exception(
                    f"No view named {view_name!r} on the active drawing. "
                    f"Views: {', '.join(_view_names(adapter, drawing)) or 'none'}"
                )

            def _center_mark_count() -> int:
                """Count annotations on the view flagged as swCenterMarkSym.

                Enumerates ``IView::GetAnnotations()`` and inspects each
                annotation's type via ``IAnnotation::GetType()``. Returns 0 when
                the enumeration cannot be performed (COM unavailable, older
                builds, or the annotation type is unknown). This is the count
                source for both ``center_marks_before`` and ``center_marks_after``.
                """
                raw_annos = adapter._attempt(
                    lambda: view.GetAnnotations(), default=None
                )
                if not isinstance(raw_annos, (list, tuple)):
                    return 0
                count = 0
                for raw in raw_annos:
                    anno = _as_com(adapter, raw, "IAnnotation")
                    if anno is None:
                        continue
                    anno_type = adapter._attempt(
                        lambda anno=anno: anno.GetType(), default=None
                    )
                    if (
                        isinstance(anno_type, (int, float))
                        and anno_type == _SW_ANNOTATION_CENTER_MARK
                    ):
                        count += 1
                return count

            before = _center_mark_count()

            ran = adapter._attempt(
                lambda: view.AutoInsertCenterMarks2(
                    insert_type,
                    _SW_CM_STYLE_SINGLE,
                    True,  # LinearSlotCenter
                    True,  # ArcSlotCenter
                    True,  # UseDocumentDefaults
                    0.0,  # Size (ignored when UseDocumentDefaults)
                    0.0,  # Gap
                    True,  # ExtendedLines
                    False,  # CenterLineFont
                    0.0,  # Angle
                ),
                default=None,
            )
            if ran is None:
                ran = adapter._attempt(
                    lambda: view.AutoInsertCenterMarks(
                        insert_type,
                        _SW_CM_STYLE_SINGLE,
                        True,
                        True,
                        True,
                        0.0,
                        True,
                        False,
                        0.0,
                    ),
                    default=None,
                )

            adapter._attempt(lambda: adapter.currentModel.EditRebuild3(), default=None)

            after = _center_mark_count()

            return {
                "view": view_name,
                "feature_types": [
                    label
                    for label, on in (
                        ("holes", mark_holes),
                        ("fillets", mark_fillets),
                        ("slots", mark_slots),
                    )
                    if on
                ],
                "center_marks_before": before,
                "center_marks_after": after,
                "center_marks_added": after - before,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("auto_center_marks", _auto_marks),
        )

    async def save_body_as_part(
        self, body_name: str, file_path: str
    ) -> AdapterResult[dict[str, Any]]:
        """Extract one solid body from the active multibody part to a new file.

        Wraps ``IFeatureManager::CreateSaveBodyFeature`` - the API behind
        Insert > Features > Save Bodies. ``body_name`` is matched against
        ``IPartDoc::GetBodies2(swSolidBody)`` by ``IBody2::Name``; a Save
        Bodies feature is added and the standalone part is written to
        ``file_path``. ``CreateSaveBodyFeature`` returns the feature (or
        ``None``) but no write status, so success is confirmed by the file
        existing afterwards.

        Args:
            body_name: Name of a solid body in the active part.
            file_path: Absolute path for the new ``.sldprt``; its parent
                directory must already exist.

        Returns:
            AdapterResult[dict[str, Any]]: The body, the written path, the new
            feature's name, every solid-body name found, and
            ``closed_documents``: any new, unsaved assembly SolidWorks opened
            alongside, which is closed (issue #101). ``ERROR`` when
            the active document is not a part, the body is absent, the parent
            directory is missing, or no file was written.
        """
        adapter = self._adapter(self)
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        if _doc_type(adapter) != 1:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="save_body_as_part requires an active part document",
            )
        if not str(body_name or "").strip():
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="body_name is required"
            )
        target = str(file_path or "").strip()
        if not target:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="file_path is required"
            )
        target = os.path.abspath(target)
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Parent directory does not exist: {parent}",
            )

        def _save_body() -> dict[str, Any]:
            model = adapter.currentModel
            part = _sw_type_info.flagged(model, "IPartDoc")
            raw_bodies = adapter._attempt(
                lambda: part.GetBodies2(_SW_SOLID_BODY, False), default=None
            )
            bodies = (
                list(raw_bodies)
                if isinstance(raw_bodies, (list, tuple))
                else ([raw_bodies] if raw_bodies else [])
            )
            if not bodies:
                raise Exception("The active part has no solid bodies")

            names: list[str] = []
            match = None
            for body in bodies:
                flagged = _sw_type_info.flagged(body, "IBody2")
                name = adapter._attempt(
                    lambda f=flagged: adapter._get_attr_or_call(f, "Name"),
                    default=None,
                )
                if name is not None:
                    names.append(str(name))
                    if str(name) == body_name:
                        match = flagged
            if match is None:
                raise Exception(
                    f"Body {body_name!r} not found. Solid bodies: "
                    + (", ".join(names) or "none")
                )

            manager = adapter._attempt(lambda: model.FeatureManager, default=None)
            if manager is None:
                raise Exception("Part has no FeatureManager")
            manager = _sw_type_info.flagged(manager, "IFeatureManager")

            if os.path.exists(target):
                os.remove(target)

            open_before = {d["title"] for d in _open_documents(adapter)}
            part_title = adapter._attempt(
                lambda: adapter._get_attr_or_call(model, "GetTitle"), default=None
            )
            feature = adapter._attempt(
                lambda: manager.CreateSaveBodyFeature(
                    _variant_array(pythoncom.VT_DISPATCH, [match]),
                    _variant_array(pythoncom.VT_BSTR, [target]),
                    "",
                    False,
                    True,
                ),
                default=None,
            )
            adapter._attempt(lambda: model.EditRebuild3(), default=None)
            closed = _close_new_unsaved_assemblies(
                adapter, open_before, str(part_title) if part_title else None
            )

            if not os.path.exists(target):
                raise Exception(
                    f"CreateSaveBodyFeature did not write a file to {target}; "
                    "the Save Bodies feature was rejected."
                )

            feat_name = (
                adapter._attempt(
                    lambda: adapter._get_attr_or_call(feature, "Name"),
                    default=None,
                )
                if feature is not None
                else None
            )
            return {
                "body": body_name,
                "file_path": target,
                "feature": str(feat_name) if feat_name else None,
                "solid_bodies": names,
                "closed_documents": closed,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("save_body_as_part", _save_body),
        )

    async def check_interference(
        self, params: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Run SolidWorks' interference detection on the active assembly.

        Uses ``IAssemblyDoc::InterferenceDetectionManager``
        (``IInterferenceDetectionMgr``), **not** the older
        ``ToolsCheckInterference2``. That call is declared ``Sub`` with two
        ``ByRef`` out-parameters, and on SW 2025 through pywin32 late binding
        it could not be made to report anything: ``pythoncom.Missing`` raises
        ``PyOleMissing can not be converted to a COM VARIANT``, a plain
        ``None`` or a typed array VARIANT raises ``Type mismatch``, passing a
        component array throws server-side, and a byref ``VT_VARIANT`` pair is
        accepted but leaves both out-parameters ``None`` for an assembly that
        demonstrably interferes. An inspection tool that always answers "no
        interference" is worse than one that refuses.

        ``GetInterferenceCount`` is an ordinary return value, so ``0`` is a
        real measurement rather than a swallowed failure, and each
        ``IInterference`` carries the overlap ``Volume``.

        Args:
            params (Any): Optional settings. ``coincident`` (bool, default
                ``False``) treats touching faces as interference;
                ``include_multibody`` (bool, default ``True``);
                ``ignore_hidden`` (bool, default ``False``). A ``components``
                list filters which interferences are reported. ``tolerance``
                is accepted and ignored - SolidWorks' interference detection
                has no tolerance setting - and the payload says so.

        Returns:
            AdapterResult[dict[str, Any]]: ``interference_found``,
            ``interference_count``, and per-interference component pairs with
            overlap volumes in mm^3. ``ERROR`` when there is no active model
            or the active document is not an assembly.

        Raises:
            Exception: Propagated through ``_handle_com_operation``.

        Example::

            await adapter.check_interference({"coincident": False})
        """
        adapter = self._adapter(self)
        options = _payload_dict(params)

        # Same reason as get_mass_properties: an assembly opened by an earlier
        # session is active but untracked in this one.
        self._sync_current_model_from_active()
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )

        doc_type = _doc_type(adapter)
        if doc_type != 2:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    "Interference detection requires an assembly document "
                    f"(active document type is {doc_type!r}, expected 2)"
                ),
            )

        coincident = bool(options.get("coincident", False))
        include_multibody = bool(options.get("include_multibody", True))
        ignore_hidden = bool(options.get("ignore_hidden", False))
        wanted = options.get("components") or []
        wanted_names = {str(name) for name in wanted} if wanted else set()

        def _check() -> dict[str, Any]:
            assembly = _sw_type_info.flagged(adapter.currentModel, "IAssemblyDoc")
            manager = adapter._attempt(
                lambda: assembly.InterferenceDetectionManager, default=None
            )
            if manager is None:
                raise Exception(
                    "InterferenceDetectionManager is unavailable on this "
                    "assembly, so no interference check was performed."
                )
            manager = _sw_type_info.flagged(manager, "IInterferenceDetectionMgr")

            for name, value in (
                ("TreatCoincidenceAsInterference", coincident),
                ("IncludeMultibodyPartInterferences", include_multibody),
                ("IgnoreHiddenBodies", ignore_hidden),
                ("MakeInterferingPartsTransparent", False),
            ):
                adapter._attempt(
                    lambda n=name, v=value: setattr(manager, n, v), default=None
                )

            try:
                # A real return value: 0 means SolidWorks found nothing, and a
                # COM failure raises instead of flattening into a false clean
                # result.
                count = int(manager.GetInterferenceCount() or 0)
                interferences = (
                    adapter._attempt(lambda: manager.GetInterferences(), default=None)
                    if count
                    else None
                )
                details = _interference_details(adapter, interferences)
            finally:
                # Leaves the assembly out of interference-display mode even
                # when the read above fails.
                adapter._attempt(lambda: manager.Done(), default=None)

            if wanted_names:
                details = [
                    item
                    for item in details
                    if wanted_names & set(item.get("components", []))
                ]

            return {
                "interference_found": bool(details) if wanted_names else count > 0,
                "interference_count": len(details) if wanted_names else count,
                "interferences": details,
                "coincident_treated_as_interference": coincident,
                "scope": sorted(wanted_names) if wanted_names else "whole assembly",
                # Said plainly rather than silently dropped: a caller passing a
                # tolerance would otherwise assume it was applied.
                "tolerance_applied": None,
            }

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("check_interference", _check),
        )
