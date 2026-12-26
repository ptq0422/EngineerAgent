"""DOCX coordinates are valid only for the frozen source digest."""
from hashlib import sha256
import re

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from lxml import etree

from office_documents import validate_office_archive


def fingerprint(element):
    return sha256(etree.tostring(element, method="c14n")).hexdigest()


def heading_level(p):
    style = p.style
    name = style.name if style else ""
    m = re.search(r"(?:Heading|标题)\s*([1-9])", name, re.I)
    if m:
        return int(m[1])
    for element in [p._p, style.element if style else None]:
        if element is not None:
            outline = element.xpath("./w:pPr/w:outlineLvl/@w:val")
            if outline and int(outline[0]) < 9:
                return int(outline[0]) + 1
    m = re.match(r"^第[一二三四五六七八九十\d]+[章节]", p.text)
    return 1 if m else 0


def classify(text, level, pictures, style):
    if pictures:
        return "图片"
    if level:
        return "标题"
    if "{{" in text or re.search(r"待填|_{3,}|项目名称|项目编号|客户名称", text):
        return "字段"
    if re.match(r"^[图表]\s*\d", text) or style in ("Caption", "题注"):
        return "题注"
    return "正文" if text.strip() else "空段"


class Layout:
    def __init__(self, path):
        if hasattr(path, "iter_inner_content"):
            self.doc = path
        else:
            validate_office_archive(path)
            self.doc = Document(path)
        self.nodes, self.blocks, self.toc = {}, [], []
        self.warnings = []
        self.section = 1
        self.headings = []
        self._walk(self.doc, "")
        seen = set()
        for i, section in enumerate(self.doc.sections, 1):
            self.section, self.headings = i, []
            for name in ("header", "footer", "first_page_header", "first_page_footer",
                         "even_page_header", "even_page_footer"):
                part = getattr(section, name)
                if not part.is_linked_to_previous and part.part.partname not in seen:
                    seen.add(part.part.partname)
                    self._walk(part, f"S{i}.{name}.")
        if len(self.blocks) > 15000:
            raise ValueError("模板超过 15000 个区块，请分册处理。")
        self.index = {b["id"]: b for b in self.blocks}

    def _add(self, key, node, **info):
        self.nodes[key] = node
        self.blocks.append(dict(id=key, section=self.section, headings=[h[1] for h in self.headings],
                                digest=fingerprint(node._element), **info))

    def _paragraph(self, key, p, body=False):
        level = heading_level(p) if body else 0
        style = p.style.name if p.style else ""
        pictures = len(p._p.xpath(".//a:blip"))
        if level:
            self.headings = [h for h in self.headings if h[0] < level] + [(level, p.text[:100])]
            self.toc.append((key, level, p.text[:120]))
        locked = bool(p._p.xpath(".//w:fldChar|.//w:fldSimple|.//w:hyperlink|.//w:object|.//w:pict|"
                                 ".//w:sdt|.//w:ins|.//w:del|.//w:txbxContent|.//w:sectPr"))
        self._add(key, p, kind=classify(p.text, level, pictures, style), text=p.text,
                  style=style, level=level, images=pictures, locked=locked,
                  numbered=bool(p._p.xpath("./w:pPr/w:numPr")))
        if body and p._p.xpath("./w:pPr/w:sectPr"):
            self.section += 1

    def _walk(self, container, prefix):
        pi = ti = 0
        root = container._element.body if not prefix else container._element
        if root.xpath(".//w:sdt|.//w:object|.//w:txbxContent|.//w:altChunk"):
            self.warnings.append(f"{prefix or '正文'}含控件、嵌入对象或文本框，须人工核对。")
        for node in container.iter_inner_content():
            if isinstance(node, Paragraph):
                pi += 1
                self._paragraph(f"{prefix}P{pi}", node, not prefix)
            elif isinstance(node, Table):
                ti += 1
                key = f"{prefix}T{ti}"
                self._add(key, node, kind="表格", rows=len(node.rows), columns=len(node.columns),
                          style=node.style.name if node.style else "")
                for r, row in enumerate(node.rows, 1):
                    col = row.grid_cols_before + 1
                    for tc in row._tr.tc_lst:
                        cell = _Cell(tc, node)
                        for n, p in enumerate(cell.paragraphs, 1):
                            cell_key = f"{key}.R{r}C{col}" + (f".P{n}" if n > 1 else "")
                            self._paragraph(cell_key, p)
                            self.blocks[-1].update(span=tc.grid_span, vertical=tc.vMerge)
                            if tc.vMerge == "continue" or cell.tables:
                                self.blocks[-1]["locked"] = True
                        col += tc.grid_span

    def pages(self):
        pages, page, size = [], [], 0
        for b in self.blocks:
            item = {k: v for k, v in b.items() if k != "digest" and v}
            cost = len(str(item))
            if page and size + cost > 6500:
                pages.append(page)
                page, size = [], 0
            page.append(item)
            size += cost
        if page:
            pages.append(page)
        return pages or [[]]

