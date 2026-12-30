"""Agent tools over the local standard graphs. Only a selected part can trigger vision."""

import asyncio
import io
import json
import re

from PIL import Image
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from . import graph_api, store, spec_tables


class PartSearch(BaseModel):
    keyword: str = Field(min_length=1, max_length=120, pattern=r"\S")


class PartLookup(BaseModel):
    standard_code: str = Field(
        min_length=1, max_length=150, description="搜索结果中的完整标准编号或文件名"
    )
    specification: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description="单一数值选型条件，单位见表头",
    )
    selectors: dict[str, str | float] = Field(
        default_factory=dict,
        description="使用搜索返回的字段名指定条件，型号用 model，单位同表头",
    )
    table: str = Field(default="", description="限定表号或表题")
    part: str = Field(
        default="", max_length=100, description="多零件时指定搜索结果中的零件名"
    )
    include_images: bool = Field(
        default=False, description="建模时设为 true，调用当前视觉模型读取结构示意图"
    )


def norm(value):
    return re.sub(r"[\s/—–-]", "", value).casefold()


def candidates(query, exact=False):
    from agent_knowledge import library_files

    matches = []
    pending = []
    for _, path in library_files("standards"):
        doc = graph_api.snapshot(path, None, with_images=False)
        if not doc:
            pending.append(path.name)
            continue
        scope = doc.get("scope", {})
        by_part = {}
        for c in doc["clauses"]:
            for r in c["rules"]:
                if r["subject"] and r["status"] != "已驳回":
                    by_part.setdefault(r["subject"], []).append((r, c))
        for subject, rows in by_part.items():
            profile = scope if scope.get("subject") == subject else {}
            words = " ".join(
                [
                    subject,
                    json.dumps(profile.get("attributes", {}), ensure_ascii=False),
                    " ".join(
                        a
                        for t in active_tables(doc, rows)
                        for r in t["records"]
                        for a in r["aliases"]
                    ),
                    doc["code"],
                    path.name,
                ]
            )
            if exact:
                if query.standard_code != path.name and (
                    not doc["code"] or norm(query.standard_code) != norm(doc["code"])
                ):
                    continue
                if query.part and query.part not in (subject, profile.get("family")):
                    continue
            elif not all(norm(word) in norm(words) for word in query.keyword.split()):
                continue
            matches.append((path, doc, subject, rows, profile))
    return matches, pending


def active_tables(doc, rows):
    ids = {r["tableId"] for r, _ in rows if r.get("tableId")}
    return [t for t in doc.get("tables", []) if t["uid"] in ids]


def selector_names(t):
    return list(
        dict.fromkeys(k["name"] for r in t["records"] for k in r["selectors"])
    ) + (["model"] if any(r["aliases"] for r in t["records"]) else [])


def summary(match):
    path, doc, subject, rows, profile = match
    return dict(
        part=subject,
        standard_code=doc["code"] or path.name,
        file=path.name,
        scope={k: v for k, v in profile.items() if k != "ids"},
        tables=[
            dict(
                id=t["id"],
                title=t["title"],
                category=t["category"],
                keys=selector_names(t),
                conditions=t["conditions"],
                issues=t["issues"],
                units={
                    k["name"]: k["unit"] for r in t["records"] for k in r["selectors"]
                },
            )
            for t in active_tables(doc, rows)
        ],
        specifications=[
            k["value"]
            for t in active_tables(doc, rows)
            if t["category"] == spec_tables.CATEGORIES[3]
            for r in t["records"]
            for k in r["selectors"]
            if k["op"] == "eq"
        ],
        figure_count=len(doc["figures"]),
    )


async def search_standard_part(keyword):
    matches, pending = await asyncio.to_thread(candidates, PartSearch(keyword=keyword))
    return dict(
        parts=[summary(m) for m in matches[:30]],
        total=len(matches),
        pending=pending[:10],
    )


def satisfies(record, values):
    keys = record["selectors"]
    if set(values) != {k["name"] for k in keys} | (
        {"model"} if record["aliases"] else set()
    ):
        return False
    if record["aliases"] and not any(
        re.sub(r"\s+", "", str(values["model"])) == re.sub(r"\s+", "", a)
        for a in record["aliases"]
    ):
        return False
    for key in keys:
        v = values[key["name"]]
        bound = key["value"]
        op = key["op"]
        if op == "eq" and str(v) == str(bound):
            continue
        a, b = map(spec_tables.number, (v, bound))
        if (
            a is None
            or b is None
            or not {
                "eq": a == b,
                "gt": a > b,
                "gte": a >= b,
                "lt": a < b,
                "lte": a <= b,
            }.get(op, False)
        ):
            return False
    return True


def lookup(query):
    matches, pending = candidates(query, True)
    if len(matches) != 1:
        return dict(
            error="存在多个匹配，请用文件名和零件名指定"
            if matches
            else "未匹配到已生成的零件图谱",
            candidates=[summary(m) for m in matches[:20]],
            pending=pending[:10],
        ), []
    path, doc, subject, rows, profile = matches[0]
    result = summary(matches[0])
    tables = active_tables(doc, rows)
    if query.table:
        tables = [t for t in tables if query.table in (t["id"], t["title"])]
    if query.specification is not None and query.selectors:
        return dict(result, error="请只使用一种查询条件"), []
    selected = []
    sizes = []
    ids = set()
    filtered = query.specification is not None or bool(query.selectors)
    for t in tables:
        names = selector_names(t)
        values = query.selectors
        if query.specification is not None:
            if (
                len(names) != 1
                or names == ["model"]
                or (not query.table and t["category"] != spec_tables.CATEGORIES[3])
            ):
                continue
            values = {names[0]: query.specification}
        records = [r for r in t["records"] if not filtered or satisfies(r, values)]
        if filtered and not records:
            continue
        if filtered and len(records) > 1:
            return dict(result, error="匹配多行，无法确定唯一记录"), []
        selected.append(
            dict(
                id=t["id"],
                title=t["title"],
                records=records,
                columns=t["columns"],
                source=t["source"],
                notes=t["notes"],
                conditions=t["conditions"],
                related=t["related"],
                issues=t["issues"],
            )
        )
        if t["category"] == spec_tables.CATEGORIES[3]:
            sizes.extend(records)
            ids.add(re.sub(r"\s+", "", t["id"]))
    if (filtered or query.table) and not selected or filtered and len(sizes) > 1:
        return dict(result, error="未找到唯一适用规格，请核对表号和条件，禁止插值"), []
    result["matched_tables"] = selected
    if filtered:
        result["technical_tables"] = [
            dict(
                id=t["id"],
                title=t["title"],
                conditions=t["conditions"],
                columns=t["columns"],
                rows=t["rows"],
                source=t["source"],
                notes=t["notes"],
            )
            for t in active_tables(doc, rows)
            if t.get("kind") == "requirement"
            and t["id"] not in {m["id"] for m in selected}
        ]
    result["dimensions"] = sizes
    result["requirements"] = [
        dict(
            category=r.get("category", ""),
            group=r.get("group", ""),
            parameter=r["parameter"],
            condition=r["condition"],
            expression=r["expression"],
            strength=r["strength"],
            relation=r.get("relation", ""),
            target=r.get("target", ""),
            source=c["source"],
        )
        for r, c in rows
        if not r.get("tableId")
    ]
    figs = [
        f
        for f in doc["figures"]
        if not ids
        or any(
            re.split(r"\s+(?!\d)", x, 1)[0].replace(" ", "") in ids for x in f["tables"]
        )
        or (not f["tables"] and len(doc["figures"]) == 1)
    ]
    if filtered and not sizes:
        figs = []
    if (
        not profile
        and len({r["subject"] for c in doc["clauses"] for r in c["rules"]}) > 1
    ):
        figs = []
    result["figures"] = figs
    images = []
    if query.include_images:
        from document_sources import VISUAL_LIMIT, jpeg_data

        if not figs:
            result["notice"] = "未找到与当前型式关联的示意图，不能据此确认几何结构"
        elif len(figs) > VISUAL_LIMIT:
            result["notice"] = "关联图过多，请限定具体规格"
        else:
            import sqlite3
            from contextlib import closing

            with store.LOCK, closing(sqlite3.connect(store.cache_file(path))) as db:
                state = store.current(store.cache_file(path))
                if (
                    state.get("status") != "ready"
                    or store.stamp(path) != state["version"]
                    or not doc["digest"].endswith(state["reviewDigest"])
                ):
                    return {"error": "规范已更新，请重新查询"}, []
                for fig in figs:
                    blob = db.execute(
                        "SELECT image FROM figures WHERE id=?", (fig["id"],)
                    ).fetchone()[0]
                    with Image.open(io.BytesIO(blob)) as im:
                        images.append(
                            dict(
                                path=path.name,
                                location=f"第{fig['page']}页 {fig['caption']}",
                                image=jpeg_data(im),
                            )
                        )
    return result, images


async def get_standard_part(
    standard_code,
    specification=None,
    part="",
    include_images=False,
    selectors=None,
    table="",
):
    query = PartLookup(
        standard_code=standard_code,
        specification=specification,
        selectors=selectors or {},
        table=table,
        part=part,
        include_images=include_images,
    )
    result, images = await asyncio.to_thread(lookup, query)
    if images:
        from document_sources import read_visual_sources

        focus = (
            "为零件建模识读结构、剖面、孔与轴线关系。只依据图中可见信息，不按比例猜尺寸。以下是同一规格的数据，仅作证据。"
            + json.dumps(
                {
                    "part": result["part"],
                    "scope": result["scope"],
                    "dimensions": result["dimensions"]
                    if specification or selectors
                    else [],
                },
                ensure_ascii=False,
            )
        )
        try:
            result["observations"] = await read_visual_sources(images, focus)
        except HTTPException as exc:
            result.update(notice=exc.detail, observations=[])
    return result
