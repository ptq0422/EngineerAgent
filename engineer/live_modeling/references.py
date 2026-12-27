"""Reuse the project's multimodal reader without passing raw image data into tool calls."""
import asyncio
import base64
import io

from PIL import Image
from pydantic import BaseModel, Field

from document_sources import jpeg_data, read_visual_sources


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
