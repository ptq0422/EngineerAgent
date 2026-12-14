"""Hide auxiliary display objects on a drawing without suppressing features."""
from loguru import logger

from .. import sw_type_info as sw

# Document-level swUserPreferenceToggle_e values from the SolidWorks type library.
_AUXILIARY_DISPLAY = {
    "axes": 4,
    "planes": 5,
    "origins": 6,
    "temporary_axes": 7,
    "coordinate_systems": 13,
    "route_points": 19,
    "curves": 195,
    "sketches": 196,
    "reference_points": 219,
    "datum_coordinate_systems": 618,
    "sketch_planes": 664,
}


def prepare_drawing_output(adapter, model):
    """Apply drawing-only display preferences before saving or exporting."""
    if adapter._get_attr_or_call(model, "GetType") != 3:
        return
    sw.flag_methods(model, "IModelDoc2")
    ext = sw.flagged(model.Extension, "IModelDocExtension")
    model.ClearSelection2(True)
    changed, unconfirmed = [], []
    for name, option in _AUXILIARY_DISPLAY.items():
        before = adapter._attempt(lambda: ext.GetUserPreferenceToggle(option, 0))
        if before is False:
            continue
        adapter._attempt(lambda: ext.SetUserPreferenceToggle(option, 0, False))
        hidden = adapter._attempt(lambda: ext.GetUserPreferenceToggle(option, 0)) is False
        if hidden:
            changed.append(name)
        else:
            unconfirmed.append(name)
    if changed:
        adapter._attempt(lambda: model.GraphicsRedraw2())
    # Avoid Hide All Types, which also hides meaningful annotations.
    logger.info("Drawing output visibility: hidden={}, unconfirmed={}", changed, unconfirmed)
