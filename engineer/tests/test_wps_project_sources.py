import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_workflows import validate_docx
from wps_project_sources import project_sources


class ProjectSourceTests(unittest.TestCase):
    def test_retrieves_project_notes_and_word_tables(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "支架要求.md").write_text("支架板厚 12 mm", encoding="utf-8")
            document = Document()
            document.add_table(rows=1, cols=1).cell(0, 0).text = "支架检验 24 小时盐雾"
            document.save(root / "支架检验.docx")
            (root / ".private.md").write_text("支架", encoding="utf-8")
            sources = project_sources(root, "支架板厚与支架检验")
            self.assertEqual({row["path"] for row in sources}, {"支架要求.md", "支架检验.docx"})
            self.assertTrue(any("24 小时盐雾" in row["text"] for row in sources))

    def test_validates_written_multiline_content(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "output.docx"
            document = Document()
            document.add_paragraph("设计依据\n板厚 12 mm")
            document.add_paragraph("资料来源：支架要求.md")
            document.save(target)
            original_hash = hashlib.sha256(b"original template").digest()
            validate_docx(target, original_hash, ["设计依据\n板厚 12 mm\n资料来源：支架要求.md"])
            with self.assertRaises(HTTPException):
                validate_docx(target, original_hash, ["板厚 9 mm"])
