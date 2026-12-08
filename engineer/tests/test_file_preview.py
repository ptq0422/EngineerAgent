
"""Preview regressions for mixed Word content and workbook sheet selection."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from openpyxl import Workbook
from PIL import Image
from starlette.exceptions import HTTPException

from file_preview import office_preview, pdf_preview


class FilePreviewTests(unittest.TestCase):
    def test_word_blocks_stay_in_document_order(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "preview.docx"
            document = Document()
            document.add_heading("Part specification", level=1)
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "Bore"
            table.cell(0, 1).text = "30 mm"
            document.add_paragraph("Inspect after machining")
            document.save(source)
            preview = office_preview(source, "docx", 0)
            blocks = preview["blocks"]
            self.assertEqual(["paragraph", "table", "paragraph"], [block["type"] for block in blocks])
            self.assertEqual("Heading 1", blocks[0]["style"])
            self.assertEqual([["Bore", "30 mm"]], blocks[1]["rows"])

    def test_excel_reads_selected_sheet_and_limits_large_grids(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "preview.xlsx"
            workbook = Workbook()
            workbook.active.title = "Summary"
            detail = workbook.create_sheet("Dimensions")
            detail.append(["Bore", 30])
            detail.cell(row=201, column=41, value=99)
            workbook.save(source)
            preview = office_preview(source, "xlsx", 1)
            self.assertEqual(["Summary", "Dimensions"], preview["sheets"])
            self.assertEqual(["Bore", "30"], preview["rows"][0][:2])
            self.assertEqual(40, preview["columns"])
            self.assertTrue(preview["truncated"])
            with self.assertRaises(HTTPException) as missing:
                office_preview(source, "xlsx", 2)
            self.assertEqual(404, missing.exception.status_code)

    def test_pdf_renders_requested_page_without_native_viewer(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "preview.pdf"
            first = Image.new("RGB", (120, 180), "white")
            second = Image.new("RGB", (120, 180), "navy")
            first.save(source, save_all=True, append_images=[second])
            preview = pdf_preview(source, 1)
            self.assertEqual((1, 2), (preview["page"], preview["pages"]))
            self.assertTrue(preview["image"].startswith("/9j/"))
            with self.assertRaises(HTTPException) as missing:
                pdf_preview(source, 2)
            self.assertEqual(404, missing.exception.status_code)

    def test_invalid_archive_returns_preview_error(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "broken.docx"
            source.write_bytes(b"not a document")
            with self.assertRaises(HTTPException) as broken:
                office_preview(source, "docx", 0)
            self.assertEqual(422, broken.exception.status_code)
