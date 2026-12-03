"""Structured inputs for CAD clarification, source inspection and edits."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints
from starlette.exceptions import HTTPException


Handle = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[0-9A-Fa-f]{1,16}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Coordinate = Annotated[float, Field(ge=-1e8, le=1e8)]


class CadQuestion(BaseModel):
    label: Label
    prompt: Label
    options: list[Label] = Field(default_factory=list, max_length=12)


class CadClarification(BaseModel):
    workflow: Literal["create", "modify", "undetermined"]
    questions: list[CadQuestion] = Field(min_length=1, max_length=8)


class CadSource(BaseModel):
    source: str = Field(min_length=1, max_length=1500, description="对话成果 UUID 或工作区 DWG 相对路径。")


class CadInspection(CadSource):
    handle: Handle | None = None
    layer: Label | None = None
    object_type: Label | None = Field(default=None, description="如 AcDbCircle、AcDbLine、AcDbText。")
    offset: int = Field(default=0, ge=0)


class CadEdit(BaseModel):
    handle: Handle


class RadiusEdit(CadEdit):
    operation: Literal["radius"]
    radius: float = Field(gt=0, le=1e8)

    def tool_call(self, actual):
        if actual["type"] != "AcDbCircle":
            raise HTTPException(422, f"实体 {self.handle} 不是圆，请重新核对目标。")
        return "circle_set_radius", {"radius": self.radius}, {"radius": self.radius}


class MoveEdit(CadEdit):
    operation: Literal["move"]
    delta: tuple[Coordinate, Coordinate, Coordinate] = Field(description="图纸单位下的 [dx, dy, dz]。")

    def tool_call(self, actual):
        for key in ("center", "start", "insertion_point"):
            if key in actual:
                expected = [value + delta for value, delta in zip(actual[key], self.delta)]
                return "entity_transform", {"operation": "move", "base": [0, 0, 0], "second": list(self.delta)}, {key: expected}
        raise HTTPException(422, f"实体 {self.handle} 缺少可校验的定位点，请选择其他修改方式。")


class StyleEdit(CadEdit):
    operation: Literal["color_index", "layer"]
    value: Annotated[int, Field(ge=1, le=255)] | Label

    def tool_call(self, actual):
        if self.operation == "color_index" and not isinstance(self.value, int):
            raise HTTPException(422, "颜色需要有效的 ACI 索引（1–255）。")
        if self.operation == "layer" and not isinstance(self.value, str):
            raise HTTPException(422, "请提供目标图层名。")
        return "entity_style", {"property_name": self.operation, "value": self.value}, {self.operation: self.value}


class TextEdit(CadEdit):
    operation: Literal["text"]
    text: str = Field(max_length=4000)

    def tool_call(self, actual):
        if "text" not in actual:
            raise HTTPException(422, f"实体 {self.handle} 没有可修改的文字。")
        return "text_update", {"content": self.text}, {"text": self.text}


Edit = Annotated[RadiusEdit | MoveEdit | StyleEdit | TextEdit, Field(discriminator="operation")]


def cad_source_path(source, artifact_ids, cad_directory: Path, workspace_path):
    try:
        artifact_id = UUID(source)
    except ValueError:
        artifact_id = None
    if artifact_id in artifact_ids and artifact_id is not None:
        path = cad_directory / f"{artifact_id}.dwg"
        if path.is_file() and not path.is_symlink():
            return path
    if workspace_path and source.lower().endswith(".dwg"):
        parts = source.split("/")
        if len(parts) <= 9 and all(part and not part.startswith(".") and not part.endswith((" ", "."))
                                  and not any(char in '<>:"\\|?*' or ord(char) < 32 for char in part) for part in parts):
            try:
                root = Path(workspace_path).resolve(strict=True)
                path = root.joinpath(*parts).resolve(strict=True)
                if path.is_relative_to(root) and path.is_file() and path.suffix.lower() == ".dwg":
                    return path
            except (OSError, ValueError, RuntimeError):
                pass
    raise HTTPException(422, "请指定当前对话中的 DWG 成果或工作区中的 DWG 相对路径。")
