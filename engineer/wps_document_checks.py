"""Fail closed for corrupted edits. Surface unverifiable content as draft warnings."""
from hashlib import sha256
import json
import re

from docx.oxml.ns import qn
import pdfplumber

from wps_docx_structure import Layout, fingerprint

PLACEHOLDER = re.compile(r"\{\{[^{}\n]{1,100}\}\}|\$\{[^}]{1,80}\}|待填(?:写)?|示例项目|XXX项目", re.I)
FIELD = re.compile(r"(?:项目名称|项目编号|客户名称|委托单位|合同编号|编制日期|实测值|签字|签章|审批人)\s*[：:]\s*([^\s，。_]+)")
NUMBER = re.compile(r"(?<![A-Za-z\d.])[-+]?\d+(?:\.\d+)?(?=\s*(?:[mM][mM]|kg|N·m|MPa|μm|kW|°|%|毫米|千克|件|个|rpm))")


def validate_claims(edits, sources, request, parameters):
    warnings = []
    all_evidence = [r for r in sources.values() if "evidence" in r]
    unsafe = any(r["evidence"].get("outdated") or r["evidence"].get("status") == "failed" or
                 any(a["state"] == "版本冲突" for a in r["evidence"].get("artifacts", []))
                 for r in all_evidence)
    for edit in edits:
        records = [sources[key] for key in edit["source_ids"]]
        trusted = [r["text"] for r in records if not r["id"].startswith("B") and
                   r.get("evidence", {}).get("kind") != "wps"]
        text = "\n".join([edit["new_text"], *[" ".join(row) for row in edit["rows"]]])
        if PLACEHOLDER.search(text):
            raise ValueError("新内容含未解析占位符，请填写真实数据或标注待确认。")
        if edit["op"] == "acceptance":
            if unsafe:
                warnings.append("存在版本异常或失败任务，验收行只代表当时记录，不作为当前合格结论。")
            continue
        basis = "\n".join([request, json.dumps(parameters.get("rows", []), ensure_ascii=False), *trusted])
        for number in NUMBER.findall(text):
            if not re.search(r"(?<![\d.])" + re.escape(number) + r"(?![\d.])", basis):
                raise ValueError(f"{edit['target']} 的数值 {number} 缺少对应来源。")
        if re.search(r"(?<![未不])(?:合格|通过验收|全部通过|验收通过|^通过$)", text):
            if unsafe:
                raise ValueError("来源过期、失败或版本冲突，请先核对再写通过结论。")
            if "全部" in text and any(re.search(r'"passed": (false|null)|"verdict": "fail', r["text"]) for r in all_evidence):
                raise ValueError("其他证据页含失败或未检查项，不能判为全部通过。")
            if not trusted or any(re.search(r'"passed": (false|null)|"verdict": "fail|未通过|不合格', t) for t in trusted):
                raise ValueError("缺少通过依据或存在未通过项，不能出具合格结论。")
            if re.search("实物|出厂|现场", text) and all("evidence" in r for r in records):
                raise ValueError("数字模型证据不能用于实物验收。")
            warnings.append("请对照原始证据复核文字结论。")
    return warnings


def inspect_plan(layout, edits, mode, request, evidence):
    warnings = list(layout.warnings)
    targets = {e["target"] for e in edits}
    modified = set(targets)
    for e in edits:
        if e["op"] in ("rows", "acceptance"):
            for b in layout.blocks:
                m = re.match(re.escape(e["target"]) + r"\.R(\d+)C", b["id"])
                if m and e["row"] <= int(m[1]) < e["row"] + e["count"]:
                    modified.add(b["id"])
    if mode == "compose":
        for b in layout.blocks:
            if b["id"] in modified:
                continue
            text = b.get("text", "")
            if re.search(r"(?:签章|签字|审批人|实测值)\s*[：:]\s*[^_\s{]", text) and "待确认" not in text:
                raise ValueError(f"{b['id']} 存在旧签署或实测记录，请清空后再生成。")
            if re.search(r"(?:全部通过|验收通过|验收合格|判定[：:]合格)", text):
                raise ValueError(f"{b['id']} 仍保留旧项目结论，请按本次证据改写。")
            if FIELD.search(text) or PLACEHOLDER.search(text):
                warnings.append(f"{b['id']} 仍含模板项目字段，请核对。")
            if b.get("images") and re.search("签字|签章|盖章", text + " ".join(b.get("headings", []))):
                raise ValueError("模板仍含签章图片，请先移除旧签章。")
            if b.get("images"):
                warnings.append(f"{b['id']} 沿用模板图片，请核对图件及签章。")
    else:
        warnings.append("仅修改指定区域，关联章节、编号和结论需复核。")
    if re.search("插图|三视图|轴测图|插入.{0,10}图", request) and not any(e["op"] == "image" for e in edits):
        warnings.append("所需图件未插入，请补充或核对已有视图。")
    for row in evidence:
        ev = row["evidence"]
        if ev.get("outdated") or ev.get("status") == "failed":
            warnings.append(f"{row['path']} 的任务失败或参数版本过期。")
        for art in ev.get("artifacts", []):
            if art["state"] != "版本一致":
                warnings.append(f"{art['file']} · {art['state']}")
    return list(dict.fromkeys(warnings)), modified


def verify_untouched(layout, modified):
    for b in layout.blocks:
        key = b["id"]
        if key in modified or b["kind"] == "表格" and any(s.startswith(key + ".R") for s in modified):
            continue
        if fingerprint(layout.nodes[key]._element) != b["digest"]:
            raise ValueError(f"{key} 非目标区域发生变化，停止交付。")


def manifest(layout):
    result = []
    for b in layout.blocks:
        node = layout.nodes[b["id"]]
        pictures = []
        if b.get("images"):
            for blip in node._p.xpath(".//a:blip"):
                rid = blip.get(qn("r:embed"))
                if not rid or rid not in node.part.related_parts:
                    raise ValueError(f"{b['id']} 图片关系无效。")
                pictures.append(sha256(node.part.related_parts[rid].blob).hexdigest())
        if b["kind"] == "表格":
            result.append(("table", len(node.rows), len(node.columns), node.style.name if node.style else ""))
        else:
            result.append((node.text, node.style.name if node.style else "", pictures))
    return result


def check_saved(path, expected, warnings):
    actual = Layout(path)
    if manifest(actual) != expected:
        raise ValueError("重新打开文档后正文、样式、图片或表格与写入计划不一致。")
    numbers = {"图": [], "表": []}
    for block in actual.blocks:
        text = block.get("text", "")
        if PLACEHOLDER.search(text) or "待确认" in text:
            warnings.append(f"{block['id']} 含未完成字段。")
        match = re.match(r"^([图表])\s*(\d+)(?![\d.\-])\s+", text)
        if match:
            numbers[match[1]].append(int(match[2]))
    for key, seq in numbers.items():
        if any(a + 1 != b for a, b in zip(seq, seq[1:])):
            warnings.append(f"{key}编号不连续，请核对。")
    return dict(blocks=len(actual.blocks), tables=len(actual.doc.tables),
                images=sum(b.get("images", 0) for b in actual.blocks), headings=len(actual.toc))


def inspect_preview(path, warnings):
    if not path.is_file():
        warnings.append("未生成 PDF，版面未验证。")
        return 0
    try:
        with pdfplumber.open(path) as pdf:
            if not pdf.pages:
                raise ValueError("empty PDF")
            for i, page in enumerate(pdf.pages[:100], 1):
                if not page.chars and not page.images:
                    warnings.append(f"预览第 {i} 页可能为空白。")
                if any(obj["x0"] < -2 or obj["x1"] > page.width + 2 or obj["top"] < -2 or
                       obj["bottom"] > page.height + 2 for obj in [*page.chars, *page.images]):
                    warnings.append(f"预览第 {i} 页可能超出页边界。")
            if len(pdf.pages) > 100:
                warnings.append("版面检查只覆盖前 100 页。")
            return len(pdf.pages)
    except Exception:
        warnings.append("PDF 无法解析，版面未验证。")
        return 0

