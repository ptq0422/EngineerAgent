"""Read graph snapshots and journal human decisions against exact revisions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from . import parts
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, Field, ConfigDict
from starlette.exceptions import HTTPException

from . import store
from .standards import annotate, conflicts, bound, interval, condition_bound


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    digest: str
    key: str
    revision: int
    status: Literal["待审核", "已发布", "已驳回"]
    subject: str = Field(max_length=100)
    parameter: str = Field(max_length=100)
    condition: str = Field(max_length=1200)
    expression: str = Field(min_length=1, max_length=1200)
    strength: Literal["要求", "禁止", "推荐", "许可"]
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


class GraphRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    library: bool = False
    retry: bool = False
    review: Review | None = None


def save_review(db, doc, edit):
    old = next(
        (r for c in doc["clauses"] for r in c["rules"] if r["key"] == edit.key), None
    )
    if edit.digest != doc["digest"] or not old or edit.revision != old["revision"]:
        raise HTTPException(409, "文档或规则已更新，请刷新图谱后重试")
    fields = ("subject", "parameter", "condition", "expression", "strength")
    if bool(edit.relation) != bool(edit.target):
        raise HTTPException(422, "请同时填写关系与关联实体")
    if edit.status == "已发布":
        if not edit.subject:
            raise HTTPException(422, "请先补充适用对象并保存修订")
        if (
            any(
                getattr(edit, k) != old.get(k, "")
                for k in (*fields, "target", "relation")
            )
            or old["status"] != "待审核"
        ):
            raise HTTPException(422, "请先保存修订，再审核发布")
        when = condition_bound(edit.condition)
        if (
            when
            and len(when[0]) == 2
            and (
                float(when[1]) > float(when[2])
                or float(when[1]) == float(when[2])
                and when[0] != "≥≤"
            )
        ):
            raise HTTPException(422, "适用条件为空区间")
        for text in (edit.condition, edit.expression):
            b = bound(text)
            if b and interval(b)[0] > interval(b)[2]:
                raise HTTPException(422, "上下限颠倒，无法发布")
    data = edit.model_dump(exclude={"key", "digest"})
    data["revision"] += 1
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO reviews (digest,rule,data,created) VALUES (?,?,?,?)",
        (edit.digest, edit.key, json.dumps(data, ensure_ascii=False), now),
    )
    db.commit()


POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="part-graph")
JOBS = {}


def generate(path, state, doc, model, cache_key):
    target = store.cache_file(path)
    try:
        with closing(sqlite3.connect(target)) as db:
            graph = parts.build_graph(db, doc, model, path)
        result = json.dumps(graph, ensure_ascii=False)
    except Exception as exc:
        if type(exc) is ValueError:
            return str(exc)
        return f"零件知识抽取失败（{type(exc).__name__}），请检查模型和网络后重试"
    with store.LOCK:
        if (
            not path.exists()
            or store.stamp(path) != state["version"]
            or store.current(target) != state
        ):
            return "文件已更新，请刷新"
        with closing(sqlite3.connect(target)) as db:
            db.execute(
                "INSERT OR REPLACE INTO part_graph VALUES(?,?)", (cache_key, result)
            )
            db.commit()
    return ""


def snapshot(path, edit, *, start=False, retry=False, with_images=True):
    with store.LOCK:
        state, job = store.schedule(path)
        if start and state["status"] == "failed":
            raise HTTPException(422, state.get("error", "请重新解析文档"))
        if job or state["status"] != "ready":
            if edit:
                raise HTTPException(409, "资料正在重新解析或不可用，请刷新后重试")
            return None
        with closing(sqlite3.connect(store.cache_file(path))) as db:
            doc = json.loads(
                db.execute("SELECT data FROM standard WHERE id=1").fetchone()[0]
            )
            doc["digest"] = state["reviewDigest"]
            model = parts.model_name()
            if model != "rules":
                cache_key = f"parts-v3:{model}:{doc['digest']}"
                db.execute(
                    "CREATE TABLE IF NOT EXISTS part_graph (key TEXT PRIMARY KEY,data TEXT)"
                )
                row = db.execute(
                    "SELECT data FROM part_graph WHERE key=?", (cache_key,)
                ).fetchone()
                task = (store.cache_file(path), cache_key)
                if not row:
                    if edit:
                        raise HTTPException(409, "图谱已更新，请刷新")
                    if start:
                        future = JOBS.get(task)
                        if future and future.done():
                            if not retry:
                                raise HTTPException(
                                    502, future.result() or "图谱已变化，请重试"
                                )
                            JOBS.pop(task)
                        if task not in JOBS:
                            JOBS[task] = POOL.submit(
                                generate, path, state, doc, model, cache_key
                            )
                    return None
                JOBS.pop(task, None)
                doc = json.loads(row[0])
                parts.exclude_uncertain(doc)
                doc["digest"] = cache_key
            doc["replaces"] = [code for code in doc["replaces"] if "-" in code]
            history = []
            latest = {}
            for digest, key, data, created in db.execute(
                "SELECT digest,rule,data,created FROM reviews ORDER BY id"
            ):
                if digest != doc["digest"]:
                    doc["previous"] = True
                    continue
                latest[key] = json.loads(data)
                history.append(dict(key=key, created=created, **latest[key]))
            annotate(doc, latest)
            if edit:
                if store.stamp(path) != state["version"]:
                    raise HTTPException(409, "文件已变化，请重新打开")
                save_review(db, doc, edit)
                return snapshot(path, None)
            from .figures import attach

            attach(db, doc, with_images)
            doc["history"] = history[-100:][::-1]
            return doc


def query_graph(body):
    from agent_knowledge import library_files

    files = {p.name: p for _, p in library_files("standards")}
    if body.name not in files:
        raise HTTPException(404, "规范文档不存在")
    docs = []
    pending = []
    for name, path in files.items():
        doc = snapshot(
            path,
            body.review if name == body.name else None,
            start=name == body.name,
            with_images=body.library or name == body.name,
            retry=body.retry,
        )
        if doc:
            docs.append(doc)
        else:
            pending.append(name)
    conflicts(docs)
    catalog = [dict(name=d["name"], code=d["code"], digest=d["digest"]) for d in docs]
    for doc in docs:
        code = doc["code"]
        doc["superseded"] = [d["name"] for d in docs if code and code in d["replaces"]]
        doc["versions"] = [
            d["name"]
            for d in docs
            if code and d is not doc and d["code"].split("-")[0] == code.split("-")[0]
        ]
    return dict(
        documents=[d for d in docs if body.library or d["name"] == body.name],
        catalog=catalog,
        pending=pending,
    )


async def graph_request(body: GraphRequest):
    return await asyncio.to_thread(query_graph, body)
