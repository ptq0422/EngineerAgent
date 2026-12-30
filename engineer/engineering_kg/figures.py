"""Keep MinerU image crops local. Associate by document layout, without vision inference."""

import base64
import binascii
import io
import json
import re

from PIL import Image


def capture(entry, figures):
    url = entry["image_source"]
    if (
        not isinstance(url, str)
        or not url.startswith("data:image/")
        or ";base64," not in url
    ):
        return
    try:
        data = base64.b64decode(url.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(data), formats=("WEBP", "PNG", "JPEG")) as image:
            if image.width * image.height > 25_000_000:
                return
            mime = Image.MIME[image.format]
            image.verify()
    except (
        ValueError,
        KeyError,
        OSError,
        binascii.Error,
        Image.DecompressionBombError,
    ):
        return
    caption = " ".join(entry.get("captions", [])).strip()
    page = entry["page"]
    position = entry["position"]
    figures.append(
        (
            dict(
                id=f"p{page}-b{position}",
                page=page,
                position=position,
                caption=caption or f"第 {page} 页插图 {position}",
                bbox=entry.get("bbox"),
                mime=mime,
            ),
            data,
        )
    )


def save_figures(db, figures):
    db.execute("DROP TABLE IF EXISTS figures")
    db.execute("CREATE TABLE figures (id TEXT PRIMARY KEY, metadata TEXT, image BLOB)")
    if not figures:
        return
    headings = []
    tables = []
    for i, kind, source, text in db.execute(
        "SELECT id,kind,source,text FROM blocks ORDER BY id"
    ):
        m = re.search(r"(?:第 (\d+) 页 · )?块 (\d+)", source)
        if not m:
            continue
        pos = (int(m[1] or 1), int(m[2]))
        if kind == "heading":
            headings.append((pos, text))
        if kind == "caption" and re.match(r"表\s*\d", text):
            tables.append((pos, text))
    candidates = []
    for meta, data in figures:
        pos = (meta["page"], meta["position"])
        title = next((label for at, label in reversed(headings) if at <= pos), "")
        dimensional = bool(re.search("尺寸|型式|结构|形状", title))
        if not dimensional and not re.match(r"图\s*\d", meta["caption"]):
            continue
        meta["section"] = title
        candidates.append((pos, meta, data))
    for idx, (pos, meta, data) in enumerate(candidates):
        stop = next(
            (
                at
                for at, title in headings
                if at > pos and not re.search("尺寸|型式|结构|形状", title)
            ),
            None,
        )
        following = candidates[idx + 1][0] if idx + 1 < len(candidates) else None
        meta["tables"] = [
            text
            for at, text in tables
            if pos < at
            and (not stop or at < stop)
            and (not following or at < following)
            and "尺寸" in text
        ]
        db.execute(
            "INSERT INTO figures VALUES (?,?,?)",
            (meta["id"], json.dumps(meta, ensure_ascii=False), data),
        )


def attach(db, doc, with_images):
    figures = []
    sql = (
        "SELECT metadata,image FROM figures"
        if with_images
        else "SELECT metadata,NULL FROM figures"
    )
    for metadata, data in db.execute(sql + " ORDER BY rowid"):
        meta = json.loads(metadata)
        if not meta["tables"] and not re.search(
            "尺寸|型式|结构|形状", meta["section"] + meta["caption"]
        ):
            continue
        if data:
            meta["image"] = (
                "data:" + meta["mime"] + ";base64," + base64.b64encode(data).decode()
            )
        figures.append(meta)
    doc["figures"] = figures
