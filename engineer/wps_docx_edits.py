"""Compile model suggestions to concrete, source-bound edits. No paths in tool input."""
from copy import deepcopy
import json
import re
from typing import Literal

from docx.oxml.ns import qn
from docx.shared import Emu
from docx.table import _Row
from pydantic import BaseModel, ConfigDict, Field

from engineering_parameters import bind_text
from engineering_tasks import digest
from wps_docx_structure import fingerprint


class ReadPage(BaseModel):
    page: int = Field(default=1, ge=1)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["text", "rows", "image", "section", "acceptance"] = "text"
    target: str = Field(default="", max_length=110, description="read_template 的段落、单元格或表格 ID")
    old_text: str = Field(default="", max_length=6000)
    new_text: str = Field(default="", max_length=12000)
    section: str = Field(default="", max_length=160, description="章节或图片题注")
    source_ids: list[str] = Field(default_factory=list, max_length=120)
    row: int = Field(default=2, ge=1, description="拟替换的样例行，从 1 开始")
    count: int = Field(default=1, ge=1, le=500, description="连续样例行数")
    rows: list[list[str]] = Field(default_factory=list, max_length=500)
    columns: list[str] = Field(default_factory=list, description="acceptance 列顺序，可用序号、项目、要求、读取值、单位、判定、来源")
    image_id: str = Field(default="", max_length=30)
    replace_all: Literal[False] = False


class Edits(BaseModel):
    output_title: str | None = Field(default=None, max_length=120)
    replacements: list[Edit] = Field(min_length=1, max_length=250)


def allowed_targets(layout, request, mode):
    if mode != "revise":
        return set(layout.nodes)
    numbers = "一二三四五六七八九十"
    def number(value):
        if value.isdigit():
            return int(value)
        if "十" in value:
            tens, units = value.split("十", 1)
            return (numbers.index(tens)+1 if tens else 1)*10 + (numbers.index(units)+1 if units else 0)
        return numbers.index(value)+1

    tables = re.findall(r"(?:第\s*([一二三四五六七八九十\d]+)\s*(?:张|个)?表|表\s*(\d+)(?![\d.-]))", request)
    if tables:
        keys = {f"T{number(a or b)}" for a, b in tables}
        return {k for k in layout.nodes if k.split(".")[0] in keys}
    chapter = re.search(r"第\s*([一二三四五六七八九十\d]+)\s*章", request)
    if chapter:
        n = number(chapter[1])
        titles = [t for _, level, t in layout.toc if level == 1]
        named = [t for t in titles if re.match(r"第\s*([一二三四五六七八九十\d]+)\s*章", t)
                 and number(re.match(r"第\s*([一二三四五六七八九十\d]+)", t)[1]) == n]
        if not named and 1 <= n <= len(titles) and not any(t.startswith("第") for t in titles):
            named = [titles[n-1]]
        if len(named) != 1:
            raise ValueError("无法唯一定位指定章，请核对章节标题。")
        return {b["id"] for b in layout.blocks if b["headings"][:1] == named}
    return set(layout.nodes)


def acceptance_rows(sources, columns):
    rows = []
    if not columns:
        raise ValueError("请按模板表头指定验收列。")
    for source in sources:
        if "evidence" not in source:
            raise ValueError("验收表只能引用工程检查记录。")
        for line in source["text"].splitlines():
            if not line.startswith("["):
                continue
            kind, locator, item = json.loads(line)
            if kind not in ("数字验收", "模型校核项") or not isinstance(item, dict):
                continue
            passed = item.get("passed")
            verdict = "通过" if passed is True else "未通过" if passed is False else "待确认"
            fields = {"序号": len(rows)+1, "项目": item.get("parameter") or item.get("name") or item.get("target") or item.get("step"),
                      "要求": item.get("specification", item.get("expected")), "读取值": item.get("actual"),
                      "单位": item.get("unit", ""), "判定": verdict, "来源": source["id"] + " " + locator}
            if set(columns) - fields.keys():
                raise ValueError("不支持的验收列，请按工具说明指定列名。")
            rows.append([str(fields[c]) if fields[c] is not None else "待确认" for c in columns])
    if not rows or len(rows) > 500:
        raise ValueError("没有可用的逐项验收记录，或超过单表 500 行。")
    return rows


def bind_record(text, data, parameters):
    records = {r["id"]: r for r in data}

    def field(match):
        key, number, name = match.groups()
        if key not in records or int(number) < 1:
            raise ValueError("工程字段必须引用已选证据页和有效行号。")
        try:
            line = records[key]["text"].splitlines()[int(number)-1]
            kind, _, row = json.loads(line)
            if not isinstance(row, dict) or kind.startswith("旧文档"):
                raise ValueError
            value = row[name]
        except (IndexError, KeyError, ValueError) as exc:
            raise ValueError(f"{key} 第 {number} 行缺少 {name}。") from exc
        if name == "passed":
            return "通过" if value is True else "未通过" if value is False else "待确认"
        if isinstance(value, (dict, list)):
            raise ValueError("请绑定单个数值或文本字段。")
        return str(value) if value is not None else "待确认"

    result = re.sub(r"\[\[(E\d+\.\d+)#(\d+)\.(\w+)\]\]", field, text)
    if "[[E" in result:
        raise ValueError("工程字段格式不正确。")
    return bind_text(result, parameters)


def compile_edits(layout, submissions, request, mode, sources, available, images, parameters):
    allowed = allowed_targets(layout, request, mode)
    edits, used = [], set()
    for entry in submissions:
        e = entry.model_dump()
        key, op = entry.target, entry.op
        if not key and entry.old_text:
            matches = [b["id"] for b in layout.blocks if b["id"] in allowed and entry.old_text in b.get("text", "")]
            if len(matches) == 1:
                key = matches[0]
        if key not in allowed:
            raise ValueError(f"无法定位或超出修改范围「{key}」，请提供准确的区块 ID。")
        parent = key.split(".R")[0]
        if key in used or parent in used or any(k.startswith(key + ".R") for k in used):
            raise ValueError(f"{key} 与已有操作重叠。")
        used.add(key)
        b = layout.index[key]
        if b.get("locked") or (b["kind"] == "表格") != (op in ("rows", "acceptance")):
            raise ValueError(f"{key} 是受保护区域或区块类型不匹配。")
        ids = list(dict.fromkeys(entry.source_ids))
        if not available.issuperset(ids):
            raise ValueError("请先读取所有引用的项目资料和证据页。")
        data = [sources[k] for k in ids]
        e.update(target=key, digest=b["digest"], source_ids=ids, style=b["style"])
        e["new_text"] = bind_record(entry.new_text, data, parameters)
        if op in ("rows", "acceptance"):
            if op == "acceptance":
                e["rows"] = acceptance_rows(data, entry.columns)
            else:
                e["rows"] = [[bind_record(cell, data, parameters) for cell in row] for row in entry.rows]
            if not e["rows"] or any(len(row) != b["columns"] for row in e["rows"]):
                raise ValueError(f"{key} 的每行需要 {b['columns']} 列。")
            if entry.row + entry.count - 1 > b["rows"]:
                raise ValueError("替换行超出表格。")
            for row in layout.nodes[key].rows[entry.row-1:entry.row-1+entry.count]:
                if row._tr.xpath(".//w:vMerge|.//w:gridSpan[@w:val!='1']|.//w:drawing|.//w:tbl|.//w:fldChar|.//w:sdt|.//w:object"):
                    raise ValueError("样例行含合并单元格、图形或控件，请按单元格填写。")
        elif op == "image":
            if b.get("text", "").strip() and not b["images"]:
                raise ValueError("请选择空段或已有图片位置，不要覆盖正文。")
            if entry.section and not re.fullmatch(r"P\d+", key):
                raise ValueError("表格和页眉中的图片请单独填写题注。")
            if entry.image_id not in images or b["images"] > 1:
                raise ValueError("请选择唯一可用的图片及目标位置。")
        elif op == "section":
            if not entry.section or not entry.new_text or not re.fullmatch(r"P\d+", key):
                raise ValueError("章节需要标题、正文和正文区插入位置。")
        else:
            if b["images"] or (entry.old_text and b["text"].count(entry.old_text) != 1):
                raise ValueError(f"{key} 含图片或原文不唯一。")
            if (entry.old_text or b["text"]) == e["new_text"]:
                raise ValueError("内容未发生变化。")
        edits.append(e)
    return edits


def replace_span(p, old, new):
    before = p.text
    if "".join(run.text for run in p.runs) != before:
        raise ValueError("复杂域或超链接不能安全替换。")
    if not before:
        (p.runs[0] if p.runs else p.add_run()).text = new
        return
    start = before.index(old) if old else 0
    end = start + len(old or before)
    pos = 0
    for run in p.runs:
        left, right = pos, pos + len(run.text)
        pos = right
        if right <= start or left >= end or not run.text:
            continue
        run.text = run.text[:max(0, start-left)] + (new if left <= start < right else "") + run.text[max(0, end-left):]


def _after(doc, p, text, style):
    new = doc.add_paragraph(text, style=style)
    p._p.addnext(new._p)
    return new


def apply(layout, edits, images, directory):
    doc = layout.doc
    for e in edits:
        key, op = e["target"], e["op"]
        node = layout.nodes[key]
        if fingerprint(node._element) != e["digest"]:
            raise ValueError(f"{key} 的内容或样式已变化，请重新规划。")
        if op == "text":
            replace_span(node, e["old_text"], e["new_text"])
        elif op in ("rows", "acceptance"):
            old = list(node.rows)[e["row"]-1:e["row"]-1+e["count"]]
            for values in e["rows"]:
                clone = deepcopy(old[0]._tr)
                old[0]._tr.addprevious(clone)
                for cell, value in zip(_Row(clone, node).cells, values, strict=True):
                    replace_span(cell.paragraphs[0], "", value)
                    for extra in cell.paragraphs[1:]:
                        extra.clear()
            for row in old:
                node._tbl.remove(row._tr)
        elif op == "section":
            style = node.style if layout.index[key]["level"] else "Heading 1"
            heading = _after(doc, node, e["section"], style)
            normal = next((p.style for p in doc.paragraphs if p.text and p.style.name in ("Normal", "正文")), "Normal")
            _after(doc, heading, e["new_text"], normal)
        elif op == "image":
            asset = images[e["image_id"]]
            path = directory / asset["file"]
            if not path.resolve().is_relative_to(directory.resolve()) or digest(path) != asset["digest"]:
                raise ValueError("图片摘要不匹配，已停止写入。")
            blips = node._p.xpath(".//a:blip")
            if blips:
                rid, image = node.part.get_or_add_image(str(path))
                extents = node._p.xpath(".//wp:extent")
                if len(extents) == 1:
                    frame = extents[0]
                    scale = min(int(frame.get("cx")) / image.width, int(frame.get("cy")) / image.height)
                    for extent in [frame, *node._p.xpath(".//a:xfrm/a:ext")]:
                        extent.set("cx", str(round(image.width * scale)))
                        extent.set("cy", str(round(image.height * scale)))
                previous = blips[0].get(qn("r:embed"))
                blips[0].set(qn("r:embed"), rid)
                if previous and previous != rid and not any(
                        x.get(qn("r:embed")) == previous for x in node.part.element.xpath(".//a:blip")):
                    node.part.drop_rel(previous)
            else:
                section = doc.sections[layout.index[key]["section"]-1]
                width = (section.page_width or 7560000) - (section.left_margin or 1080000) - (section.right_margin or 1080000)
                if ".R" in key:
                    width = min(width, (node._parent.width or width) - 120000)
                shape = node.add_run().add_picture(str(path))
                scale = min(1, width / shape.width, 7200000 / shape.height)
                shape.width, shape.height = Emu(shape.width * scale), Emu(shape.height * scale)
            if e["section"]:
                style = next((p.style for p in doc.paragraphs if p.style.name in ("Caption", "题注")), "Normal")
                _after(doc, node, e["section"], style)

