"""Resolve one writable copy, keeping template, revision and reference roles distinct."""
from functools import lru_cache
import os
from pathlib import Path
import re
from uuid import UUID
from zipfile import BadZipFile

from lxml.etree import XMLSyntaxError
from docx.opc.exceptions import PackageNotFoundError
from starlette.exceptions import HTTPException

from engineering_tasks import digest
from workflow_intent import conversation_only, template_delivery
from wps_docx_structure import Layout
from wps_engineering_context import library_template, title


def revision_request(text):
    return bool(re.search(r"修改|修订|更新|改成|改为|替换|重写|重新编写|只改|补充|更正|换成|其他.{0,5}不变", text)
                and re.search(r"文档|报告|说明书|底稿|第.{1,6}[章表节]|表格|DOCX|Word|WPS", text, re.I))


def wants_template(text, selected, action):
    if conversation_only(text) or re.search(r"(?:不使用|不用|无需|不要|不套用).{0,6}模板|空白文档", text):
        return False
    if revision_request(text) and not re.search(r"(?:修改|更新|修订).{0,10}(?:模型|图纸).{0,8}(?:生成|编制)", text):
        return True
    if not template_delivery(text) and action not in ("wps_report", "wps_document", "wps_template"):
        return False
    return bool(selected or re.search(r"模板|模版|设计说明书|设计文档|验收报告|验收记录|验收文档|复验报告|验收大纲", text))


def category(text):
    if re.search("验收|复验|检验记录", text):
        return "验收"
    if re.search("设计说明|设计文档|设计方案", text):
        return "设计"
    return ""


@lru_cache(maxsize=96)
def profile(path, checksum):
    layout = Layout(path)
    headings = " ".join(row[2] for row in layout.toc)
    labels = " ".join(b.get("text", "")[:60] for b in layout.blocks
                      if ".R1C" in b["id"] or b["kind"] == "字段")
    return headings[:5000], labels[:3000], " ".join(b.get("text", "") for b in layout.blocks[:6])[:500]


def terms(text):
    words = re.findall(r"[a-z0-9-]{2,}|[\u3400-\u9fff]+", text.lower())
    return {part for w in words for part in ([w] if w.isascii() else [w[i:i+2] for i in range(len(w)-1)])
            if part not in {"模板", "一份", "生成", "编制", "文档", "报告", "根据", "使用"}}


def choose(root, text, explicit=None, bound=None):
    folder = Path(os.environ.get("WPS_TEMPLATE_ROOT") or root / "templates")
    candidates = {}
    for item in folder.iterdir() if folder.is_dir() else ():
        try:
            uid = UUID(item.name)
            path, name = library_template(root, uid)
            checksum = digest(path)
            headings, labels, first = profile(path, checksum)
        except (OSError, HTTPException, ValueError, KeyError, BadZipFile, XMLSyntaxError, PackageNotFoundError):
            continue
        kind = category(name) or category(first) or category(headings)
        wanted = category(text)
        named = str(uid) in text or str(uid)[:8] in text or f"「{name}」" in text or f"《{name}》" in text or (
            "模板" in name and name in text)
        priority = 3 if uid == explicit else 2 if named else 1 if uid == bound else 0
        query = terms(text)
        score = (10 if kind and kind == wanted else 0) + sum(
            len(terms(value) & query) * weight for value, weight in ((name, 4), (headings, 2), (labels, 1)))
        candidates[uid] = (priority, score, name, path, checksum, kind)
    if explicit and explicit not in candidates or not explicit and bound and bound not in candidates and not any(
            row[0] == 2 for row in candidates.values()):
        raise HTTPException(404, "指定模板不可用，请重新选择 WPS 模板。")
    if explicit and any(v[0] == 2 and v[2] != candidates[explicit][2] and v[4] != candidates[explicit][4] for v in candidates.values()):
        raise HTTPException(409, "消息点名的模板和本次引用不同，请保留一个。")
    ranked, seen = [], set()
    for uid, row in sorted(candidates.items(), key=lambda item: item[1][:2], reverse=True):
        priority, score, name, path, checksum, kind = row
        if checksum in seen or (not priority and kind and category(text) and kind != category(text)):
            continue
        seen.add(checksum)
        ranked.append((uid, row))
    if not ranked:
        raise HTTPException(404, "没有匹配的模板，请上传或选择 WPS 模板，也可以明确要求不用模板。")
    uid, (priority, score, name, path, checksum, kind) = ranked[0]
    if priority == 1 and kind and category(text) and kind != category(text):
        raise HTTPException(409, f"对话模板「{name}」与本次文档类型不符，请更换或本次忽略默认模板。")
    if (not priority and score < 4) or (len(ranked) > 1 and ranked[1][1][0] == priority
                                       and (priority or score - ranked[1][1][1] < 3)):
        choices = "、".join(f"「{row[2]}」({str(key)[:8]})" for key, row in ranked[:3])
        raise HTTPException(409, "请在 WPS 文档引用中选择模板后重发请求，候选为 " + choices)
    return path, name, {"id": str(uid), "digest": checksum, "reason": [
        "按文档类型、标题、章节和表头匹配", "对话默认模板", "消息点名", "本次引用"][priority]}


def saved_document(body, tasks, requested, text):
    docs = [t for t in tasks if t["thread"] == body.thread_id and t["owner"] == str(body.user_id)
            and t["kind"] == "wps" and t["status"] == "completed"]
    if requested:
        docs = [t for t in docs if t["id"] == str(requested)]
    else:
        named = [t for t in docs if title(t) in text]
        docs = named or (docs[:1] if re.search("刚才|上次|上一份|最近|上一版", text) else docs)
    if len(docs) != 1:
        raise HTTPException(409, "请在 WPS 文档引用中指定唯一的修改底稿。")
    task = docs[0]
    path = Path((task.get("result") or {}).get("savedPath") or "")
    folder = task["plan"].get("outputFolder")
    if (not folder or not path.is_file() or path.is_symlink() or path.suffix.lower() != ".docx"
            or not path.resolve().is_relative_to(Path(folder).resolve())):
        raise HTTPException(404, "所选历史文档已移动或不可用，请重新引用工作区中的 DOCX。")
    return path.resolve()


def resolve(root, body, tasks, request, match):
    ctx = body.wps_context
    explicit, bound, base = (ctx.templateId, ctx.threadTemplateId, ctx.baseId) if ctx else (None, None, None)
    revise = bool(base or revision_request(request))
    reformat = bool(re.search("换模板|重新排版|套用新模板|按新模板|更换模板", request))
    if revise and explicit and not reformat:
        raise HTTPException(409, "局部修改将沿用底稿版式，请移除本次模板引用或明确要求换模板。")
    if revise and base and match:
        raise HTTPException(409, "同时选择了历史底稿和工作区 DOCX，请明确唯一的修改对象。")
    if revise:
        source = match[0] if match and not base else saved_document(body, tasks, base, request)
        if not reformat:
            return source, source.name, {"mode": "revise", "reason": "保留原底稿版式", "digest": digest(source)}
    historical = bool(re.search("参考|仿照|沿用.{0,10}(?:章节|内容)", request))
    if historical and not match and not revise and re.search("上次|上一份|上一版|刚才", request):
        source = saved_document(body, tasks, None, request)
        match = (source, source.parent, None)
    if match and not explicit and not revise and not (historical and bound):
        return match[0], match[0].name, {"mode": "compose", "reason": "引用 DOCX", "digest": digest(match[0])}
    path, name, info = choose(root, request, explicit, bound)
    if revise or match:
        info["reference"] = source if revise else match[0]
    return path, name, {**info, "mode": "compose"}

