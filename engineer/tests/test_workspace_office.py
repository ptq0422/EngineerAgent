import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from office_documents import PAGE_SIZE
from workspace_operations import WorkspaceOperation, workspace_operation
from workspace_search import office_matches


class WorkspaceOfficeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def read(self, name, offset=0):
        return workspace_operation(self.root, WorkspaceOperation(action="read", path=name, offset=offset))

    def test_word_preserves_document_order_and_cannot_be_overwritten(self):
        path = self.root / "说明.DOCX"
        doc = Document()
        doc.add_paragraph("材料 6061")
        doc.add_heading("安装要求", 1)
        row = doc.add_table(rows=1, cols=2).rows[0]
        row.cells[0].text, row.cells[1].text = "孔径", "12 mm"
        doc.add_paragraph("去毛刺")
        doc.save(path)
        original = path.read_bytes()
        result = self.read(path.name)
        self.assertEqual(result["content"].strip(), "[正文]\n材料 6061\n[安装要求]\n孔径 | 12 mm\n去毛刺")
        self.assertIsNone(result["next_offset"])
        self.assertNotIn("version", result)
        for name in (path.name, "新建.xlsx"):
            with self.assertRaisesRegex(ValueError, "仅支持读取"):
                workspace_operation(self.root, WorkspaceOperation(action="write", path=name, content="覆盖"))
        self.assertEqual(original, path.read_bytes())

    def test_excel_preserves_addresses_cached_and_uncached_formulas(self):
        book = Workbook()
        book.active.title = "规格"
        book.active["B4"], book.active["E4"], book.active["AA8"] = "孔径", 16, 0
        other = book.create_sheet("校核")
        other["C5"], other["D5"] = "=1+2", "=2*4"
        book.save(self.root / "source.xlsx")
        with ZipFile(self.root / "source.xlsx") as source, ZipFile(self.root / "规格.XLSX", "w") as output:
            for name in source.namelist():
                data = source.read(name)
                if name == "xl/worksheets/sheet2.xml":
                    data = data.replace(b"<v></v>", b"<v>3</v>", 1)
                output.writestr(name, data)
        result = self.read("规格.XLSX")
        self.assertIn("[规格]\nB4=孔径 | E4=16\nAA8=0", result["content"])
        self.assertIn("[校核]\nC5=3 | D5=公式（无缓存值）=2*4", result["content"])
        self.assertIsNone(result["next_offset"])

    def test_large_sheet_can_be_reassembled_without_missing_or_repeated_text(self):
        book = Workbook()
        book.active.title = "长表"
        text = "尺寸" * PAGE_SIZE
        book.active["A1"], book.active["B2"] = text, "末行"
        book.save(self.root / "long.xlsx")
        content = ""
        offset = 0
        while offset is not None:
            page = self.read("long.xlsx", offset)
            self.assertEqual("长表", page["section"])
            self.assertTrue(0 < len(page["content"]) <= PAGE_SIZE)
            content += page["content"]
            offset = page["next_offset"]
            self.assertIn(offset, (None, len(content)))
        self.assertEqual(f"[长表]\nA1={text}\nB2=末行\n", content)

    def test_malformed_oversized_and_out_of_scope_documents_are_rejected(self):
        (self.root / "bad.xlsx").write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "无法读取"):
            self.read("bad.xlsx")
        with patch("office_documents.OFFICE_FILE_LIMIT", 2), self.assertRaisesRegex(ValueError, "20 MB"):
            self.read("bad.xlsx")
        with self.assertRaisesRegex(ValueError, "相对路径"):
            self.read("../outside.docx")
        with ZipFile(self.root / "many.docx", "w") as archive:
            for number in range(4001):
                archive.writestr(str(number), b"")
        with patch("office_documents.Document") as parser, self.assertRaisesRegex(ValueError, "解压上限"):
            self.read("many.docx")
        parser.assert_not_called()

    def test_discovery_ignores_temporary_files_and_respects_selected_sources(self):
        for name in ("~$尺寸.xlsx", "尺寸.xlsx", "旧版.docx", "要求.docx"):
            (self.root / name).touch()
        self.assertEqual(["尺寸.xlsx"], office_matches(self.root, "从工作区的 Word 和 Excel 建模", [], set()))
        self.assertEqual(["要求.docx"], office_matches(self.root, "按要求.docx 建模", ["旧版.docx", "要求.docx"], set()))
        self.assertEqual([], office_matches(self.root, "用引用的资料建模", ["旧版.docx"], {"要求.docx"}))
        self.assertEqual([], office_matches(self.root, "按缺失.xlsx 建模", [], set()))
