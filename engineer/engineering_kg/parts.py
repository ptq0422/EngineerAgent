"""Single pass, evidence-bound part requirements for small standards."""

import asyncio
import hashlib
import json
import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, ConfigDict

from .standards import codes, normalized
from . import spec_tables


class Fact(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=8)
    subject: str = Field(min_length=1, max_length=100)
    parameter: str = Field(min_length=1, max_length=100)
    category: str = "技术条件"
    group: str = Field(default="", max_length=60)
    condition: str = Field(default="", max_length=1200)
    expression: str = Field(min_length=1, max_length=1200)
    strength: Literal["要求", "禁止", "推荐", "许可"] = "要求"
    relation: Literal[
        "",
        "适配",
        "连接",
        "焊接",
        "包含",
        "具有特征",
        "采用材料",
        "采用工艺",
        "检验方法",
    ] = ""
    target: str = Field(default="", max_length=100)


PROMPT = spec_tables.PROMPT


def model_name():
    import agent_models  # noqa: F401 - load the configured agent environment

    return os.getenv("ENGINEER_PART_MODEL") or "qwen3.8-flash"


def invoke(rows, model, images=None):
    return request_json(rows, model, PROMPT, images)


def request_json(rows, model, prompt, images=None):
    from agent_models import PROFILES

    if model not in PROFILES:
        raise ValueError("零件模型未注册，请检查 ENGINEER_PART_MODEL")
    provider, url, key = PROFILES[model]
    if not os.getenv(key):
        raise ValueError(f"未配置 {key}，请配置轻量模型后重试")
    content = json.dumps(rows, ensure_ascii=False)
    options = dict(temperature=0, max_tokens=16000, response_format={"type": "json_object"})
    if images:
        from visual_qa import VisionModelConfig, ask_images

        if provider == "DashScope":
            options["extra_body"] = {"enable_thinking": False}
        config = VisionModelConfig(
            api_key=os.environ[key], base_url=url, model=model, instructions=prompt,
            chat_options=options, sdk_retries=0,
        )
        pages = "、".join(f"第{page}页" for page in images)
        question = f"图像依次对应{pages}，按原版面恢复表格。\n{content}"
        # Graph extraction runs in the part-graph worker pool.
        return json.loads(asyncio.run(ask_images(config, list(images.values()), question)))
    payload = dict(
        model=model,
        **options,
        messages=[
            dict(role="system", content=prompt),
            dict(role="user", content=content),
        ],
    )
    if provider == "DashScope":
        payload["enable_thinking"] = False
    r = httpx.post(
        url.rstrip("/") + "/chat/completions",
        json=payload,
        timeout=240,
        headers={"Authorization": "Bearer " + os.environ[key]},
    )
    if not r.is_success:
        raise ValueError(
            f"{model} 请求失败（HTTP {r.status_code}），请检查模型配置及额度"
        )
    choice = r.json()["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("模型输出未完成，没有保存部分图谱")
    return json.loads(choice["message"]["content"])


def inputs(db):
    rows = []
    skip = False
    for i, kind, raw in db.execute("SELECT id,kind,text FROM blocks ORDER BY id"):
        t = re.sub(r"\s+", "", raw).strip("#*")
        if kind == "warning" or re.match(r"^图\d+", t):
            continue
        if re.fullmatch(
            r"(?:ISO)?前言|目录|(?:\d+)?(?:规范性)?引用(?:标准|文件)|[\d.]*标记示例", t
        ):
            skip = True
            continue
        if (
            kind == "heading"
            or re.fullmatch(r"\d+(?:尺寸|技术条件.*|范围|要求|检验方法)", t)
            or re.match(r"^\d+(?:\.\d+)*\s+[^\d]", raw)
        ):
            skip = False
        if not skip:
            rows.append((i, raw))
    return rows


def extract_input(db, path, model):
    rows = inputs(db)
    sources = dict(db.execute("SELECT id,source FROM blocks"))
    kinds = dict(db.execute("SELECT id,kind FROM blocks"))
    page = {
        i: int(m[1]) if (m := re.search(r"第\s*(\d+)\s*页", sources[i])) else 0
        for i, _ in rows
    }
    anchors = [i for i, t in rows if kinds[i] == "table" or re.match(r"^表\s*\d+", t)]
    images = (
        spec_tables.table_images(path, sources, anchors)
        if model == "qwen3.8-flash"
        else {}
    )
    content = [(i, page[i], t) for i, t in rows]
    if sum(len(t) + 10 for _, t in rows) > 50000:
        raise ValueError("超过小文档抽取上限（约 5 万字符），请使用正文检索")
    return content, images


def numbers(text):
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def exclude_uncertain(doc):
    """Do not expose OCR diagnostics as publishable engineering requirements."""
    kept = []
    for clause in doc["clauses"]:
        if re.search(
            "数据异常|需核实|无法辨认|识别错误|疑似错列|无法确定",
            clause["rules"][0]["expression"],
        ):
            doc["rejected"] += 1
        else:
            kept.append(clause)
    doc["clauses"] = kept


def compact(t):
    return re.sub(r"\s+", "", t)


def build_graph(db, doc, model, path=None):
    rows, images = extract_input(db, path, model)
    evidence = {i: t for i, _, t in rows}
    corpus = compact("".join(evidence.values()))
    sources = dict(db.execute("SELECT id,source FROM blocks"))
    result = invoke(rows, model, images) if rows else {}
    subject = str(result.get("subject") or "").strip()
    code = next(codes(normalized(str(result.get("code", "")).replace("―", "-"))), "")
    if code and not doc.get("code"):
        doc["code"] = code
    attributes = result.get("attributes", {})
    tables = []
    missing = []
    facts = []
    rejected = 0
    captions = {
        i: compact(m[1])
        for i, text in evidence.items()
        if (m := re.match(r"^\s*(表\s*\d+)(?=\s|$)", text))
    }
    for raw in result.get("tables", []):
        try:
            table = spec_tables.normalize(raw, sources)
            i = table["anchor"]
            if i in captions and captions[i] != compact(table["id"]):
                raise ValueError()
            if i not in evidence or not subject or compact(subject) not in corpus:
                raise ValueError()
        except (ValueError, KeyError):
            rejected += 1
            missing.append(
                str(raw.get("id", "未编号表")) if isinstance(raw, dict) else "未编号表"
            )
            continue
        title = (table["id"] + " " + table["title"]).strip()
        table["uid"] = str(len(tables) + 1)
        tables.append(table)
        facts.append(
            dict(
                ids=[i],
                subject=subject,
                category=table["category"],
                parameter=title,
                expression=title,
                tableId=table["uid"],
            )
        )
    missing = sorted(
        set(missing) | (set(captions.values()) - {compact(t["id"]) for t in tables})
    )
    for t in tables:
        if t["kind"] == "acceptance":
            headers = " ".join(col[0] for col in t["columns"])
            for test in tables:
                if (
                    test["kind"] == "test"
                    and test["title"].removesuffix("条件")
                    and test["title"].removesuffix("条件") in headers
                    and t["id"] not in test["related"]
                ):
                    test["related"].append(t["id"])
    doc.update(
        scope=dict(
            subject=subject,
            attributes=attributes if isinstance(attributes, dict) else {},
        ),
        tables=tables,
        missingTables=missing,
    )
    accepted = {}
    for pos, obj in enumerate(facts + result.get("facts", [])):
        if not isinstance(obj, dict):
            rejected += 1
            continue
        obj = {"subject": subject, **obj}
        table_id = obj.pop("tableId", None) if pos < len(facts) else None
        try:
            f = Fact.model_validate(obj)
            original = "\n".join(evidence[i] for i in dict.fromkeys(f.ids))
        except (ValidationError, KeyError):
            rejected += 1
            continue

        targets = (
            [f.target]
            if compact(f.target) in compact(original)
            else re.split(r"[、，,；;/]", f.target)
        )
        if (
            compact(f.subject) not in corpus
            or f.subject in {"零件", "工件", "本标准", "紧固件类"}
            or bool(f.relation) != bool(f.target)
            or any(
                compact(v) not in compact(original) or not v.strip()
                for v in targets
                if f.target
            )
            or (
                not table_id
                and not numbers(f.expression + " " + f.condition) <= numbers(original)
            )
        ):
            rejected += 1
            continue
        i = next(
            (j for j in f.ids if re.match(r"^\d+(?:\.\d+)?\s*\|", evidence[j])),
            f.ids[0],
        )
        rule = f.model_dump(exclude={"ids"})
        rule["category"] = spec_tables.category(f.category)
        if table_id:
            rule["tableId"] = table_id
        if f.relation == "采用材料" and re.match(
            r"^(?:GB|JB|ISO|IEC|HG|DIN)\b", f.target, re.I
        ):
            rule.update(relation="", target="")
        key = hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()[:20]
        if key in accepted:
            continue
        accepted[key] = dict(
            block=i,
            end=i,
            source=sources[i],
            section="",
            original=original,
            text=evidence[i],
            title=False,
            refs=[],
            parent=None,
            evidence=[
                dict(block=j, source=sources[j], text=evidence[j])
                for j in dict.fromkeys(f.ids)
            ],
            rules=[dict(key=f"{i}.{key}", **rule)],
        )
    if (result.get("facts") or result.get("tables")) and not accepted:
        raise ValueError("候选要求均未通过来源校验，请核对原文后重试")
    return dict(
        doc,
        sourceBlocks=len(sources),
        model=model,
        clauses=list(accepted.values()),
        rejected=rejected,
        inputBlocks=len(rows),
    )
