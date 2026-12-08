
"""Read-only office and SolidWorks previews for the local workbench."""
import asyncio
import base64
import io
import logging
import shutil
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image, UnidentifiedImageError
from pypdfium2 import PdfDocument, PdfiumError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from agent_knowledge import validate_office_archive

logger = logging.getLogger(__name__)
LIMITS = {"docx": 20_000_000, "xlsx": 20_000_000, "pdf": 50_000_000, "sldprt": 50_000_000}
WORKSHEET_ROWS = 200
WORKSHEET_COLUMNS = 40
PDFIUM_LOCK = Lock()  # PDFium cannot run simultaneously across threads.


def word_preview(path):
    document = Document(path)
    blocks = []
    image_bytes = 0
    remaining_text = 300_000
    for index, block in enumerate(document.iter_inner_content()):
        if index >= 500 or len(blocks) >= 500 or remaining_text <= 0:
            return {"blocks": blocks, "truncated": True}
        if isinstance(block, Table):
            rows = []
            for row in islice(block.rows, 100):
                if remaining_text <= 0:
                    break
                values = []
                for cell in islice(row.cells, 30):
                    text = cell.text[:min(2000, remaining_text)]
                    remaining_text -= len(text)
                    values.append(text)
                rows.append(values)
            blocks.append({"type": "table", "rows": rows, "truncated": remaining_text <= 0
                           or len(block.rows) > 100 or len(block.columns) > 30})
            continue
        style = block.style.name if block.style else ""
        if block.text:
            text = block.text[:min(8000, remaining_text)]
            remaining_text -= len(text)
            blocks.append({"type": "paragraph", "style": style, "text": text})
        for ref in block._p.xpath(".//a:blip"):
            relation = block.part.rels.get(ref.get(qn("r:embed")))
            if not relation or relation.is_external or not relation.reltype.endswith("/image"):
                continue
            if image_bytes >= 2_000_000 or len(blocks) >= 500:
                break
            part = relation.target_part
            try:
                with Image.open(io.BytesIO(part.blob), formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
                    if image.width * image.height > 20_000_000:
                        continue
                    image.thumbnail((1200, 1200))
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="JPEG", quality=84)
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                continue
            data = output.getvalue()
            if image_bytes + len(data) <= 2_000_000:
                image_bytes += len(data)
                blocks.append({"type": "image", "data": base64.b64encode(data).decode("ascii")})
    return {"blocks": blocks, "truncated": False}


def excel_preview(path, index):
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        worksheets = workbook.worksheets
        if not 0 <= index < len(worksheets):
            raise HTTPException(404, "找不到该工作表。")
        sheet = worksheets[index]
        columns = min(sheet.max_column or WORKSHEET_COLUMNS, WORKSHEET_COLUMNS)
        rows = [[str(value)[:500] if value is not None else "" for value in row] for row in
                sheet.iter_rows(max_row=min(sheet.max_row or WORKSHEET_ROWS, WORKSHEET_ROWS),
                                max_col=columns, values_only=True)]
        while rows and not any(rows[-1]):
            rows.pop()
        return {"sheets": [item.title for item in worksheets], "sheet": index, "columns": columns,
                "rows": rows, "truncated": (sheet.max_row or 0) > WORKSHEET_ROWS
                or (sheet.max_column or 0) > WORKSHEET_COLUMNS}
    finally:
        workbook.close()


def pdf_preview(path, index):
    try:
        with PDFIUM_LOCK, PdfDocument(path) as document:
            pages = len(document)
            if not 0 <= index < pages:
                raise HTTPException(404, "找不到该 PDF 页。")
            page = document[index]
            width, height = page.get_size()
            if min(width, height) <= 0 or max(width, height) / min(width, height) > 500:
                raise HTTPException(422, "PDF 页面尺寸无法预览。")
            bitmap = page.render(scale=min(2, 1800 / max(width, height)))
            output = io.BytesIO()
            bitmap.to_pil().convert("RGB").save(output, format="JPEG", quality=92)
            return {"page": index, "pages": pages, "image": base64.b64encode(output.getvalue()).decode("ascii")}
    except PdfiumError as exc:
        raise HTTPException(422, "无法预览此 PDF。文件可能已损坏或加密。") from exc


def office_preview(path, kind, sheet):
    try:
        validate_office_archive(path)
        return word_preview(path) if kind == "docx" else excel_preview(path, sheet)
    except (BadZipFile, InvalidFileException, KeyError, OSError, PackageNotFoundError, ValueError, XMLSyntaxError) as exc:
        raise HTTPException(422, "无法预览此 Office 文件。文件可能已损坏、加密或超出解压上限。") from exc


async def solidworks_mesh(path, service, tool):
    with TemporaryDirectory(prefix="engineer-preview-", ignore_cleanup_errors=True) as directory:
        preview = Path(directory) / f"preview-{uuid4().hex}.sldprt"
        mesh = preview.with_suffix(".stl")
        await asyncio.to_thread(shutil.copyfile, path, preview)
        async with service("solidworks") as client:
            async def call(name, **params):
                result = await tool(client, name, **({"input_data": params} if params else {}))
                if result.get("status") == "error" or result.get("success") is False or result.get("error"):
                    raise HTTPException(502, f"SolidWorks {name}：{result.get('message') or result.get('error') or '预览操作失败'}")
                return result

            async def active():
                docs = (await call("list_open_documents"))["documents"]
                return next((doc for doc in docs if doc.get("is_active")), {})

            def is_temporary(document):
                return bool(document.get("path") and Path(document["path"]) == preview)

            previous = await active()
            try:
                await call("open_model", file_path=str(preview))
                if not is_temporary(await active()):
                    raise HTTPException(409, "SolidWorks 活动文档已切换，请重试预览。")
                await call("export_stl", file_path=str(mesh))
            finally:
                try:
                    if is_temporary(await active()):
                        await call("close_model", save=False)
                        if title := previous.get("path") or previous.get("title"):
                            await call("activate_document", title_or_path=title)
                except HTTPException:
                    logger.warning("Could not restore prior SolidWorks document after preview", exc_info=True)
        if not mesh.exists() or mesh.stat().st_size <= 84:
            raise HTTPException(422, "此零件没有可导出的实体网格。")
        if mesh.stat().st_size > LIMITS["sldprt"]:
            raise HTTPException(413, "零件网格超过 50 MB 预览上限。")
        return await asyncio.to_thread(mesh.read_bytes)


async def render_preview(path, service, tool, index=0):
    kind = path.suffix.lower().removeprefix(".")
    if kind not in LIMITS:
        raise HTTPException(415, "此文件类型没有转换预览。")
    if not path.is_file():
        raise HTTPException(404, "找不到预览文件。")
    if path.stat().st_size > LIMITS[kind]:
        raise HTTPException(413, f"文件超过 {LIMITS[kind] // 1_000_000} MB 预览上限。")
    if kind == "sldprt":
        return Response(await solidworks_mesh(path, service, tool), media_type="model/stl")
    if kind == "pdf":
        return JSONResponse(await asyncio.to_thread(pdf_preview, path, index))
    return JSONResponse(await asyncio.to_thread(office_preview, path, kind, index))


async def uploaded_preview(request, service, tool):
    kind = request.query_params.get("kind")
    if kind not in LIMITS:
        raise HTTPException(415, "此文件类型没有转换预览。")
    try:
        index = int(request.query_params.get("index", "0"))
    except ValueError as exc:
        raise HTTPException(422, "预览页或工作表序号无效。") from exc
    with TemporaryDirectory(prefix="engineer-source-") as directory:
        file = Path(directory) / f"source.{kind}"
        size = 0
        with file.open("wb") as stream:
            async for chunk in request.stream():
                size += len(chunk)
                if size > LIMITS[kind]:
                    raise HTTPException(413, f"文件超过 {LIMITS[kind] // 1_000_000} MB 预览上限。")
                stream.write(chunk)
        return await render_preview(file, service, tool, index)
