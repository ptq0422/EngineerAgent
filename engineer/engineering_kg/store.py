"""One local SQLite cache per library file. Jobs serialize expensive parsers."""

import asyncio
import hashlib
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException

from .document import blocks

CACHE = Path(__file__).resolve().parents[1] / ".data" / "document-ir"
POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="document-ir")
LOCK = RLock()
JOBS = {}
SCHEMA = 3
PAGE = 40


class Request(BaseModel):
    kind: Literal["standards", "design"]
    name: str = ""
    retry: bool = False
    tree: bool = False
    term: str = Field(default="", max_length=100)
    chapter: int = Field(default=0, ge=0)
    offset: int = Field(default=0, ge=0)
    view: Literal["all", "heading", "formula", "table", "bom", "warning", "caption"] = (
        "all"
    )


def directory(folder):
    return CACHE / hashlib.sha256(str(folder).encode()).hexdigest()


def cache_file(path):
    key = hashlib.sha256(str(path).encode()).hexdigest()
    return directory(path.parent) / f"{key}.sqlite"


def stamp(path):
    stat = path.stat()
    return [
        SCHEMA,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        2 if path.parent.name in ("standards", "cad") else 0,
    ]


def save(db, state):
    db.execute("INSERT OR REPLACE INTO info VALUES (1, ?)", (json.dumps(state),))
    db.commit()


def build(path, target, version):
    with closing(sqlite3.connect(target)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS info (id INTEGER PRIMARY KEY, value TEXT);
            DELETE FROM info;
            DROP TABLE IF EXISTS blocks;
            CREATE TABLE blocks (id INTEGER PRIMARY KEY, parent INTEGER, depth INTEGER,
                kind TEXT, source TEXT, text TEXT, cells TEXT);
            CREATE INDEX by_kind ON blocks(kind,id);
        """)
        state = dict(status="running", version=version, count=0, counts={})
        save(db, state)
        try:
            with path.open("rb") as stream:
                state["digest"] = hashlib.file_digest(stream, "sha256").hexdigest()
            from .chapters import index_chapters

            state["engine"] = "原生解析"
            fingerprint = hashlib.sha256()
            for item in blocks(path, state):
                fingerprint.update(json.dumps(item, ensure_ascii=False).encode())
                db.execute("INSERT INTO blocks VALUES (?,?,?,?,?,?,?)", item)
                n, _, _, kind, *_ = item
                state["count"] = n
                counts = state["counts"]
                counts[kind] = counts.get(kind, 0) + 1
                if n % 128 == 0:
                    save(db, state)
            if state["count"] <= state["counts"].get("warning", 0):
                raise ValueError("没有可提取的文字，请检查是否为扫描件或空文件")
            state["chapters"] = index_chapters(db)
            state["reviewDigest"] = hashlib.sha256(
                (
                    state["digest"]
                    + str(SCHEMA)
                    + state["engine"]
                    + fingerprint.hexdigest()
                ).encode()
            ).hexdigest()
            if stamp(path) != version:
                raise ValueError("文件已更改，请重新解析")
            if path.parent.name in ("standards", "cad"):
                from .standards import extract

                graph = extract(db, path.name)
                state["rules"] = sum(len(c["rules"]) for c in graph["clauses"])
                db.execute(
                    "CREATE TABLE IF NOT EXISTS standard (id INTEGER PRIMARY KEY, data TEXT)"
                )
                db.execute(
                    "INSERT OR REPLACE INTO standard VALUES (1, ?)",
                    (json.dumps(graph, ensure_ascii=False),),
                )
                db.execute("""CREATE TABLE IF NOT EXISTS reviews (
                    id INTEGER PRIMARY KEY, digest TEXT, rule TEXT, data TEXT, created TEXT)""")
            state["status"] = "ready"
        except Exception as exc:
            logging.warning("Document parser stopped (%s)", type(exc).__name__)
            message = "无法解析，请检查文件格式、编码或文件是否损坏"
            if isinstance(exc, ValidationError):
                issue = exc.errors()[0]
                message = (
                    "装配数据无效 "
                    + ".".join(map(str, issue["loc"]))
                    + " "
                    + issue["msg"][:160]
                )
            elif type(exc) is ValueError and str(exc).startswith(
                ("没有可提取", "文件已更改", "Office 文件")
            ):
                message = str(exc)
            state.update(status="failed", error=message)
        state["finished"] = datetime.now(timezone.utc).isoformat()
        save(db, state)
        return state


def current(target):
    if not target.exists():
        return {}
    with closing(sqlite3.connect(target)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='info'").fetchone():
            return {}
        info = db.execute("SELECT value FROM info").fetchone()
        return json.loads(info[0]) if info else {}


def discard_deleted(path, target):
    with LOCK:
        if not path.is_file() and target.exists():
            target.unlink(missing_ok=True)


def schedule(path, retry=False):
    target = cache_file(path)
    version = stamp(path)
    with LOCK:
        job = JOBS.get(target)
        if job and not job.done():
            info = current(target) if job.running() else {}
            if info.get("version") == version and info.get("status") == "running":
                return info, job
            return {"status": "queued"}, job
        JOBS.pop(target, None)
        if job and job.exception() and not retry:
            return {
                "status": "failed",
                "error": "本地解析缓存写入失败，请检查磁盘后重试",
            }, job
        try:
            info = current(target)
        except sqlite3.DatabaseError:
            if not retry:
                return {"status": "failed", "error": "解析缓存损坏，请重新解析"}, None
            target.unlink(missing_ok=True)
            info = {}
        if (
            not retry
            and info.get("version") == version
            and info["status"] in ("failed", "ready")
        ):
            return info, None
        target.parent.mkdir(parents=True, exist_ok=True)
        job = JOBS[target] = POOL.submit(build, path, target, version)
        job.add_done_callback(lambda _: discard_deleted(path, target))
        return {"status": "queued"}, job


def details(path, body):
    with LOCK:
        state, _ = schedule(path, body.retry)
        if state["status"] != "ready":
            return state
        with closing(sqlite3.connect(cache_file(path))) as db:
            db.row_factory = sqlite3.Row
            if body.tree:
                from .chapters import outline

                sections = outline(db, body.term.strip())
                if path.parent.name in ("standards", "cad"):
                    latest = {}
                    for key, decision in db.execute(
                        "SELECT rule,data FROM reviews WHERE digest=? ORDER BY id",
                        (state["reviewDigest"],),
                    ):
                        latest[key] = json.loads(decision)
                    for section in sections:
                        for key, decision in latest.items():
                            idx = int(key.split(".")[0])
                            subject = decision["subject"]
                            if (
                                section["start"] <= idx < section["stop"]
                                and subject
                                and decision["status"] != "已驳回"
                                and subject not in section["subjects"]
                            ):
                                section["subjects"].append(subject)
                return {**state, "sections": sections}
            if body.chapter:
                span = db.execute(
                    "SELECT stop FROM chapters WHERE start=?", (body.chapter,)
                ).fetchone()
                if not span:
                    raise HTTPException(404, "章节不存在，请刷新资料")
                items = [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM blocks WHERE id>=? AND id<? ORDER BY id",
                        (body.chapter, span[0]),
                    )
                ]
                for r in items:
                    if r["cells"]:
                        r["cells"] = json.loads(r["cells"])
                return {**state, "items": items}
            where = "" if body.view == "all" else " WHERE kind=?"
            params = [] if not where else [body.view]
            state["total"] = (
                state["count"] if not where else state["counts"].get(body.view, 0)
            )
            rows = db.execute(
                "SELECT * FROM blocks" + where + " ORDER BY id LIMIT ? OFFSET ?",
                [*params, PAGE, body.offset],
            )
            state["items"] = [dict(r) for r in rows]
            for r in state["items"]:
                if r["cells"]:
                    r["cells"] = json.loads(r["cells"])
            state["pageSize"] = PAGE
            return state


def request_data(body):
    from agent_knowledge import LIBRARY_FOLDERS, ROOT, library_files

    files = {p.name: p for _, p in library_files(body.kind)}
    if body.name:
        if body.name not in files:
            raise HTTPException(404, "资料不存在或超出解析范围")
        return details(files[body.name], body)
    live = {cache_file(p) for p in files.values()}
    with LOCK:
        for folder in LIBRARY_FOLDERS[body.kind]:
            for target in directory(ROOT / folder).glob("*.sqlite"):
                if len(target.stem) != 64 or target.stem.strip("0123456789abcdef"):
                    continue
                if target not in live and (target not in JOBS or JOBS[target].done()):
                    JOBS.pop(target, None)
                    target.unlink(missing_ok=True)
    return {"documents": {name: schedule(path)[0] for name, path in files.items()}}


async def document_request(body: Request):
    return await asyncio.to_thread(request_data, body)
