
"""Read-only office and SolidWorks previews for the local workbench."""
import asyncio
import base64
import io
import json
import logging
import shutil
import subprocess
from contextlib import asynccontextmanager, nullcontext
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import quote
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

from office_documents import validate_office_archive
from sw_preview_session import PREVIEWS

logger = logging.getLogger(__name__)
SOLIDWORKS_DOCUMENTS = {"sldprt", "sldasm", "slddrw"}
SOLIDWORKS_REFERENCED_DOCUMENTS = {"sldasm", "slddrw"}
STEP_FORMATS = {"step", "stp"}
LIMITS = {"docx": 20_000_000, "xlsx": 20_000_000, "pdf": 50_000_000,
          **dict.fromkeys(SOLIDWORKS_DOCUMENTS | STEP_FORMATS, 50_000_000)}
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


@asynccontextmanager
async def solidworks_document(path, service, tool, *, client=None):
    """Make `path` the active SolidWorks document, then restore what was active.

    Yields ``(call, opened, directory)``: a tool wrapper that raises on a failed
    COM call, the document actually opened (a temporary copy for parts and
    drawings' sources, the original for referenced documents) and a scratch
    directory that lives until the block exits.
    """
    kind = path.suffix.lower().removeprefix(".")
    with TemporaryDirectory(prefix="engineer-preview-", ignore_cleanup_errors=True) as directory:
        in_place = kind in SOLIDWORKS_REFERENCED_DOCUMENTS
        opened = path.resolve() if in_place else Path(directory) / f"preview-{uuid4().hex}{path.suffix}"
        managed = client is not None
        async with (nullcontext(client) if managed else service("solidworks")) as client:
            async def call(name, **params):
                result = await tool(client, name, **({"input_data": params} if params else {}))
                if result.get("status") == "error" or result.get("success") is False or result.get("error"):
                    raise HTTPException(502, f"SolidWorks {name}：{result.get('message') or result.get('error') or '操作失败'}")
                return result

            def is_opened(document):
                return bool(document.get("path") and Path(document["path"]) == opened)

            async def documents():
                return (await call("list_open_documents"))["documents"]

            def active(docs):
                selected = [doc for doc in docs if doc.get("is_active")]
                return selected[0] if len(selected) == 1 else {}

            before = await documents()
            if not in_place:
                if managed and any(Path(doc.get("path") or "") == path.resolve() for doc in before):
                    opened = path.resolve()
                else:
                    await asyncio.to_thread(shutil.copyfile, path, opened)
            previous = active(before)
            initial = {}
            already_open = any(is_opened(doc) for doc in before)
            try:
                if not already_open:
                    await call("open_model", file_path=str(opened))
                elif not is_opened(previous):
                    await call("activate_document", title_or_path=str(opened))
                initial = active(await documents())
                if not is_opened(initial):
                    raise HTTPException(409, "SolidWorks 活动文档已切换，请重试。")
                yield call, opened, Path(directory)
            finally:
                try:
                    remaining = await documents()
                    final = active(remaining)
                    new_edits = any(
                        doc.get("dirty") and not any(old.get("path") == doc.get("path") and old.get("dirty")
                                                     for old in before)
                        for doc in remaining
                    )
                    if managed and not already_open and (
                        new_edits or final.get("dirty") is not False or final.get("stamp") is None
                        or final["stamp"] != initial.get("stamp")
                        or final.get("configuration") != initial.get("configuration")
                    ):
                        logger.info("Leaving changed preview document open")
                    elif is_opened(final):
                        if not already_open:
                            await call("close_model", save=False)
                        if not is_opened(previous):
                            if title := previous.get("path") or previous.get("title"):
                                current = active(await documents()) if not already_open else {}
                                if (current.get("path") or current.get("title")) != title:
                                    await call("activate_document", title_or_path=title)
                except HTTPException:
                    logger.warning("Could not restore prior SolidWorks document", exc_info=True)


def glb_has_geometry(path):
    """Whether a GLB carries mesh data a viewer can actually read.

    SolidWorks' glTF exporter writes named nodes with empty meshes and a
    zero-length buffer when the document has no tessellation yet. It can also
    declare accessors whose buffer views run past the binary chunk, which makes
    three.js throw "Invalid typed array length". Both cases must fall back to
    STL, so every accessor's byte range is checked against the chunk, not just
    counted.
    """
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        return False
    declared = int.from_bytes(data[8:12], "little")
    json_length = int.from_bytes(data[12:16], "little")
    if data[16:20] != b"JSON" or 20 + json_length > min(declared, len(data)):
        return False
    try:
        scene = json.loads(data[20:20 + json_length].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not scene.get("accessors") or not any(mesh.get("primitives") for mesh in scene.get("meshes", [])):
        return False
    binary = 0
    offset = 20 + json_length
    while offset + 8 <= min(declared, len(data)):
        length = int.from_bytes(data[offset:offset + 4], "little")
        if data[offset + 4:offset + 8] == b"BIN\0":
            binary = length
        offset += 8 + length
    views = scene.get("bufferViews") or []
    for accessor in scene["accessors"]:
        index = accessor.get("bufferView")
        if not isinstance(index, int) or not 0 <= index < len(views):
            return False
        view = views[index]
        start, size = view.get("byteOffset", 0), view.get("byteLength")
        if not isinstance(size, int) or size <= 0 or start + size > binary:
            return False
    return True


def mesh_with_inventory(data, instances):
    """Bundle the picking index without a second request or a large response header."""
    length = int.from_bytes(data[12:16], "little")
    model = json.loads(data[20:20 + length])
    scene = model["scenes"][model.get("scene", 0)]
    scene.setdefault("extras", {})["swInstances"] = [
        {key: row[key] for key in ("name", "configuration", "fixed", "suppressed") if key in row}
        for row in instances
    ]
    chunk = json.dumps(model, ensure_ascii=False, separators=(",", ":")).encode()
    chunk += b" " * (-len(chunk) % 4)
    total = len(data) + len(chunk) - length
    return b"".join((data[:8], total.to_bytes(4, "little"), len(chunk).to_bytes(4, "little"),
                     b"JSON", chunk, data[20 + length:]))


async def solidworks_preview(path, service, tool, kind, index):
    async def export(call, directory):
        drawing = kind == "slddrw"
        if drawing:
            converted = directory / "preview.pdf"
            await call("export_pdf", file_path=str(converted))
        else:
            # STL first: it resolves lightweight components and builds the
            # tessellation the glTF exporter needs, and it is also the fallback.
            converted = directory / f"{uuid4().hex}.stl"
            await call("export_stl", file_path=str(converted))
            mesh = "stl"
            glb = converted.with_suffix(".glb")
            try:
                await call("export_glb", file_path=str(glb))
                if await asyncio.to_thread(glb_has_geometry, glb):
                    mesh, converted = "glb", glb
                else:
                    logger.warning("GLB preview export carried no geometry, keeping STL")
            except (HTTPException, OSError):
                logger.warning("GLB preview export failed, keeping STL", exc_info=True)
        if not converted.is_file() or converted.stat().st_size <= 84:
            raise HTTPException(422, "没有可预览的工程图页面。" if drawing else
                                "没有可导出的实体网格。请检查模型及引用零件是否可用。")
        if converted.stat().st_size > LIMITS[kind]:
            raise HTTPException(413, "转换后的预览超过 50 MB 上限。")
        if drawing:
            return JSONResponse(await asyncio.to_thread(pdf_preview, converted, index))
        data = await asyncio.to_thread(converted.read_bytes)
        refs = []
        if kind == "sldasm" and mesh == "glb":
            try:
                rows = (await call("list_components"))["instances"]
                refs = [row.get("file_path") for row in rows]
                packed = await asyncio.to_thread(mesh_with_inventory, data, rows)
                if len(packed) <= LIMITS[kind]:
                    data = packed
            except (HTTPException, KeyError, TypeError, IndexError, ValueError):
                logger.warning("Component index unavailable, keeping original GLB", exc_info=True)
        return Response(data, media_type="model/gltf-binary" if mesh == "glb" else "model/stl",
                        headers={"X-SW-Mesh": mesh, "X-SW-Source": quote(str(path.resolve()))}), refs

    if kind == "slddrw":
        async with solidworks_document(path, service, tool) as (call, _, directory):
            return await export(call, directory)
    return await PREVIEWS.read(path, service, tool, None, export)


async def step_preview(path):
    with TemporaryDirectory(prefix="engineer-step-preview-") as directory:
        output = Path(directory) / "preview.stl"
        try:
            process = await asyncio.create_subprocess_exec(
                "node", str(Path(__file__).with_name("read-step-preview.mjs")), str(path), str(output),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise HTTPException(503, "无法启动 STEP 预览转换器。") from exc
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if process.returncode is None:
                process.kill()
            await process.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise HTTPException(504, "STEP 三维预览转换超时。") from exc
        if process.returncode == 3:
            raise HTTPException(413, "STEP 预览网格超过 50 MB 上限。")
        if process.returncode or not output.is_file():
            logger.warning("STEP mesh conversion failed: %s", stderr.decode(errors="replace").strip()[:1000])
            raise HTTPException(422, "此 STEP 文件无法生成三维预览。")
        return Response(await asyncio.to_thread(output.read_bytes), media_type="model/stl")


async def render_preview(path, service, tool, index=0):
    kind = path.suffix.lower().removeprefix(".")
    if kind not in LIMITS:
        raise HTTPException(415, "此文件类型没有转换预览。")
    if not path.is_file():
        raise HTTPException(404, "找不到预览文件。")
    if path.stat().st_size > LIMITS[kind]:
        raise HTTPException(413, f"文件超过 {LIMITS[kind] // 1_000_000} MB 预览上限。")
    if kind in STEP_FORMATS:
        return await step_preview(path)
    if kind in SOLIDWORKS_DOCUMENTS:
        return await solidworks_preview(path, service, tool, kind, index)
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
    if kind in SOLIDWORKS_DOCUMENTS:
        payload = await request.json()
        source = payload.get("path") if isinstance(payload, dict) else None
        path = Path(source) if isinstance(source, str) else Path()
        if not path.is_absolute() or path.suffix.casefold() != f".{kind}":
            raise HTTPException(422, "请从工作区选择 SolidWorks 零件、装配体或工程图。")
        return await render_preview(path, service, tool, index)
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
