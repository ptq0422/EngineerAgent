import json
import sys
from pathlib import Path

import pytest
from docx import Document
from openpyxl import Workbook
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_knowledge
from engineering_kg import store
from engineering_kg.document import blocks
from engineering_kg.ontology import Assembly


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(agent_knowledge, "ROOT", tmp_path)
    path = tmp_path / "design"
    path.mkdir()
    return path


def test_background_pagination_retry_and_cleanup(folder):
    path = folder / "manual.md"
    path.write_text("# 轴系\n## 支撑\n" + "正文\n" * 200 + "F = 3\n", "utf8")
    body = store.Request(kind="design", name=path.name, view="formula")
    store.request_data(store.Request(kind="design"))
    store.JOBS[store.cache_file(path)].result(timeout=10)
    info = store.request_data(body)
    (item,) = info["items"]
    assert item["parent"] == 2 and item["source"] == "行 203"
    assert (
        store.details(path, store.Request(kind="design", offset=200))["items"][-1]
        == item
    )
    assert store.schedule(path)[1] is None
    path.write_bytes(b"\xff")
    assert store.schedule(path)[1].result()["status"] == "failed"
    assert store.request_data(body)["status"] == "failed"
    assert store.schedule(path, retry=True)[1].result()["status"] == "failed"
    path.write_text("恢复", "utf8")
    assert store.schedule(path)[1].result()["status"] == "ready"
    path.unlink()
    with pytest.raises(HTTPException):
        store.request_data(body)
    store.request_data(store.Request(kind="design"))
    assert not store.cache_file(path).exists()


def test_office_structure_and_cells(folder):
    path = folder / "spec.docx"
    doc = Document()
    doc.add_heading("装配", 1)
    doc.add_heading("接口", 2)
    doc.add_table(1, 2).cell(0, 1).text = "内圈"
    doc.save(path)
    rows = list(blocks(path))
    assert rows[1][1] == 1 and rows[2][1] == 2
    assert json.loads(rows[2][-1]) == ["", "内圈"]
    book = Workbook()
    book.active["B2"] = "=3*5"
    book.save(folder / "sheet.xlsx")
    rows = list(blocks(folder / "sheet.xlsx"))
    assert rows[-1][3:6] == ("formula", "Sheet!B2", "=3*5")
    assert json.loads(rows[1][-1]) == ["", "=3*5"]


def test_assembly_roundtrip_and_invalid_bindings(folder):
    path = folder / "bom.json"
    path.write_bytes(
        (Path(__file__).parents[1] / "docs/assembly-example.json").read_bytes()
    )
    data = json.loads(path.read_text("utf8"))
    model = Assembly.model_validate(data)
    assert model.occurrences[-1].definition == model.occurrences[-2].definition
    assert list(blocks(path))[-1][4] == "/interfaces/1"
    for group, index, key, bad in [
        ("occurrences", 1, "parent", "support"),
        ("occurrences", 3, "parent", "shaft"),
        ("occurrences", 4, "id", "left"),
        ("interfaces", 0, "a", {"occurrence": "left", "feature": "unknown"}),
    ]:
        revised = model.model_dump()
        revised[group][index][key] = bad
        with pytest.raises(ValueError):
            Assembly.model_validate(revised)


def test_csv_chinese_headings_and_library_boundary(folder):
    path = folder / "table.csv"
    path.write_text('A,B,C\n"1,2",,3', "utf8")
    assert json.loads(list(blocks(path))[1][-1]) == ["1,2", "", "3"]
    path = folder / "test.txt"
    path.write_text("第十二章 轴承\n12.3 配合\n12.3.1 装配\n图 1 轴承", "utf8")
    assert [b[1] for b in blocks(path)] == [None, 1, 2, 3]
    for kind, name in [("standards", path.name), ("design", "../design/test.txt")]:
        with pytest.raises(HTTPException):
            store.request_data(store.Request(kind=kind, name=name))


def test_pdf_page_source(folder):
    from PIL import Image

    # Image-only PDFs must never be reported as successfully read.
    path = folder / "scanned.pdf"
    Image.new("RGB", (50, 50), "white").save(path)
    (warning,) = blocks(path)
    assert warning[3:5] == ("warning", "第 1 页")
    assert store.schedule(path)[1].result()["status"] == "failed"


def test_chapter_paths_and_object_evidence(folder):
    path = folder / "spec.md"
    path.write_text(
        "# 结构\n## 轴承\n内孔应为25mm。\n|材料|规格|\n# 装配\n轴承不得倾斜。\n专用垫块应定位。",
        "utf8",
    )
    info = store.schedule(path)[1].result()
    assert info["chapters"] == 3
    tree = store.request_data(
        store.Request(kind="design", name=path.name, tree=True, term="专用垫块")
    )
    structure, bearing, assembly = tree["sections"]
    assert (
        bearing["parent"] == structure["start"]
        and bearing["path"] == "# 结构 / ## 轴承"
    )
    assert [s["start"] for s in tree["sections"] if "轴承" in s["subjects"]] == [2, 5]
    assert "专用垫块" in assembly["subjects"]
    assert bearing["requirements"][0]["block"] == 3
    assert assembly["requirements"][0]["explicit"] == ["轴承"]
    chapter = store.request_data(
        store.Request(kind="design", name=path.name, chapter=2)
    )
    assert chapter["items"][-1]["cells"] == ["材料", "规格"]
    assert [b["id"] for b in chapter["items"]] == [2, 3, 4]


def test_mineru_merged_headers_and_math():
    from engineering_kg.mineru_adapter import table_rows, translate

    table = "<table><tr><td rowspan=2>型号</td><td colspan=2>长度</td></tr><tr><td>长</td><td>短</td></tr></table>"
    assert list(table_rows(table)) == [["型号", "长度", "长度"], ["型号", "长", "短"]]
    entry = {"type": "equation", "content": "F = ma", "page": 7, "position": 3}
    assert next(translate(entry, True))[:3] == ("第 7 页 · 块 3", "formula", "F = ma")
    entry.update(type="paragraph_title", content="**一、轴承**", level=2)
    assert next(translate(entry, False))[2:4] == ("一、轴承", 1)


def test_mineru_failed_import_uses_native(folder, monkeypatch):
    from engineering_kg import mineru_adapter

    monkeypatch.setattr(mineru_adapter, "PYTHON", folder / "absent.exe")
    doc = Document()
    doc.add_heading("零件", 1)
    doc.save(folder / "test.docx")
    info = store.schedule(folder / "test.docx")[1].result()
    assert (
        info["status"] == "ready" and info["engine"] == "原生解析" and info["fallback"]
    )
