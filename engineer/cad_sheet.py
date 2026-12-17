"""Resolve drawing metadata into sheet text or registered template fields."""

from typing import Annotated

from pydantic import BaseModel, Field

from cad_plan_contract import PlanAnnotation


class DrawingSheet(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    drawing_number: str | None = Field(default=None, max_length=100)
    notes: list[Annotated[str, Field(max_length=1000)]] = Field(default_factory=list, max_length=16)


_FIELD_ALIASES = {
    "title": {"title", "drawing_title", "drawing_name", "图名", "名称"},
    "drawing_number": {"drawing_number", "drawing_no", "图号"},
    "unit": {"unit", "units", "单位"},
}


def infer_template_profile(binding):
    """Read only the pinned copy, using the same DWG decoder as final verification."""
    import json
    import subprocess
    from pathlib import Path
    try:
        result = subprocess.run(["node", str(Path(__file__).with_name("read-dwg-geometry.mjs")),
                                 binding["snapshot"], "--sheet"], timeout=25, capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        profile = json.loads(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法可靠识别模板内框和标题栏，请登记 model_area 或选择其他模板。") from exc
    return {**profile, "dwg_sha256": binding["digest"], "inferred": True}


def registered_title_keys(profile):
    block = profile.get("title_block") or {}
    if not isinstance(block, dict):
        return []
    return sorted({key for section in ("fields", "text_slots")
                   if isinstance(mapping := block.get(section), dict) for key in mapping})


def sheet_field_targets(profile):
    keys = registered_title_keys(profile)
    block = profile.get("title_block") or {}
    explicit = block.get("sheet_fields", {}) if isinstance(block, dict) else {}
    if not isinstance(explicit, dict) or any(role not in _FIELD_ALIASES or key not in keys
                                           for role, key in explicit.items()):
        raise ValueError("模板 sheet_fields 需要将标题、图号或单位对应到已登记的标题栏字段。")
    targets = {role: [explicit[role]] if role in explicit else [key for key in keys if key.strip().casefold() in aliases]
               for role, aliases in _FIELD_ALIASES.items()}
    assigned = [key for matches in targets.values() for key in matches]
    if len(assigned) != len(set(assigned)):
        raise ValueError("同一个模板标题栏字段只能对应一种整图信息。")
    return targets


def add_sheet_annotations(plan, sheet, profile, fallback_title=None):
    if sheet is None:
        return plan, {}
    operations = [*plan.operations, *plan.annotations]
    omitted = plan.presentation.get("omit_annotations") or []
    metadata = {"title": sheet.title or fallback_title or plan.output_title,
                "drawing_number": sheet.drawing_number, "unit": plan.unit}
    fields, text = {}, []
    existing_title = any(op.kind.casefold() == "title_block" for op in operations)
    if "title_block" not in omitted and existing_title and (sheet.title or sheet.drawing_number):
        raise ValueError("整张图的图名和图号请统一通过 sheet 提交。")
    if "title_block" not in omitted and not existing_title:
        targets = sheet_field_targets(profile or {})
        labels = {"title": None, "drawing_number": "图号", "unit": "单位"}
        for name, value in metadata.items():
            if not value:
                continue
            matches = targets[name]
            if matches:
                fields.update({key: value for key in matches})
            elif name != "unit" or metadata["title"] or metadata["drawing_number"]:
                label = labels[name]
                text.append(("title_block", f"{label} {value}" if label else value))
    if "technical_notes" not in omitted:
        existing_notes = {str(op.parameters.get("content", "")).strip() for op in operations
                          if op.kind.casefold() == "technical_note"}
        for note in map(str.strip, sheet.notes):
            if note and note not in existing_notes:
                text.append(("technical_note", note))
                existing_notes.add(note)
    if not text:
        return plan, fields
    known = {item.id for item in [*plan.views, *plan.features, *operations]}
    known.update(output for op in operations for output in op.outputs)
    annotations = list(plan.annotations)
    number = 0
    for kind, content in text:
        number += 1
        while f"sheet_annotation_{number}" in known:
            number += 1
        annotations.append(PlanAnnotation(id=f"sheet_annotation_{number}", kind=kind, parameters={
            "content": content, "insertion_point": [0, -8 * (len(annotations) + 1)], "height": 3.5,
        }))
    return plan.model_copy(update={"annotations": annotations}), fields
