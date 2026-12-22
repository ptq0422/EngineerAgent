"""Default lineweights for blank drawings and Unicode text for new labels."""

# AutoCAD stores physical lineweight in hundredths of a millimetre.
DEFAULT_LINEWEIGHTS = {
    "0": 35,
    "OUTLINE": 35,
    "VISIBLE": 35,
    "SECTION": 35,
    "WALL": 50,
    "DOOR": 25,
    "WINDOW": 25,
    "COMPONENTS": 25,
    "DETAIL": 18,
    "DIM": 18,
    "HIDDEN": 18,
    "CENTER": 13,
    "HATCH": 13,
}


def drawing_layer_lineweights(calls):
    layers = {str(arguments.get("layer") or "0").upper() for _, arguments in calls}
    return {layer: width for layer, width in DEFAULT_LINEWEIGHTS.items() if layer in layers}


def with_default_text_style(calls):
    return [
        (name, {**arguments, "style": "ENGINEER_CN"})
        if name == "text_create" and not arguments.get("style")
        and isinstance(content := arguments.get("content"), str) and not content.isascii()
        else (name, arguments)
        for name, arguments in calls
    ]
