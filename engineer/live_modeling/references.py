"""Reuse the project's multimodal reader without passing raw image data into tool calls."""
import asyncio
import base64
import io
from uuid import UUID

from PIL import Image
from pydantic import BaseModel, Field, model_validator
from starlette.exceptions import HTTPException

from document_sources import VISUAL_LIMIT, jpeg_data, load_visuals, read_visual_sources


class ReferenceDocument(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(default="", max_length=48_000)
    attachment_id: UUID | None = Field(default=None, alias="attachmentId")

    @model_validator(mode="after")
    def readable(self):
        if not self.content.strip() and not self.attachment_id:
            raise ValueError("文档没有可读取的内容")
        return self


async def read_documents(documents, data_dir, owner, query):
    """Keep attachment ids out of the model and preserve text, page and cell provenance."""
    texts, observations, notices = [], [], []
    for doc in documents:
        if not doc.content.strip() and doc.name.lower().endswith(".xlsx"):
            raise ValueError(f"{doc.name} 没有可读取的单元格数据")
        if doc.content.strip():
            texts.append(dict(name=doc.name, content=doc.content))
        if not doc.attachment_id or doc.name.lower().endswith(".xlsx"):
            continue
        images, warnings = await asyncio.to_thread(load_visuals, data_dir, owner, [doc.attachment_id])
        if warnings:
            notices.append(f"{doc.name} 仅识读前 {VISUAL_LIMIT} 页或张图，正文单独提取")
        if not images and not doc.content.strip():
            raise ValueError(f"{doc.name} 没有可读的正文或图片")
        if images:
            try:
                rows = await read_visual_sources(images, query, cad_drawing=True)
            except HTTPException:
                if not doc.content.strip():
                    raise
                rows = []
            if not any(row["status"] == "observed" for row in rows):
                if not doc.content.strip():
                    raise ValueError(f"{doc.name} 未识别出可靠内容，请提供清晰的页面或文字参数")
                notices.append(f"{doc.name} 未识别出可靠图示，仅使用正文")
            observations.extend(rows)
    return texts, observations, notices


class ReferenceImage(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    data: str = Field(min_length=1, max_length=3_500_000)


def decode(image):
    try:
        raw = base64.b64decode(image.data, validate=True)
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as source:
            return dict(path=image.name, location="参考图", image=jpeg_data(source))
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("参考图无效或过大，请使用 PNG、JPEG 或 WebP 图片") from exc


async def observe(images, text):
    prepared = await asyncio.to_thread(lambda: [decode(image) for image in images])
    rows = await read_visual_sources(prepared, text, cad_drawing=True)
    if not rows or not any(row["status"] == "observed" for row in rows):
        raise ValueError("没有识别到可靠的图像信息，请换一张清晰的参考图")
    return rows
