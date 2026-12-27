"""A chapter is the direct content of one heading; its descendants retain their own IDs."""

import json
import re

from .standards import OBJECT, REQUIRE

PART = re.compile(
    r"圆柱销|圆锥销|弹性销|平垫圈|弹簧垫圈|滚动轴承|滚珠丝杠|丝杠螺母|丝杠|螺母|同步带轮|同步带|带轮|主轴箱|主轴|轴套|键槽|平键|端盖|轴承内圈|轴承外圈|深沟球轴承|"
    r"齿轮箱|减速器|电动机|电机|滑块|滑台|底架|工作台|导轨|立柱|底座|螺钉|垫圈|销轴|齿条|链轮|机架|夹具|铣床|"
    + OBJECT.pattern
)


def index_chapters(db):
    db.executescript("""
        DROP TABLE IF EXISTS chapters;
        CREATE TABLE chapters(start INTEGER PRIMARY KEY, stop INTEGER, parent INTEGER,
        title TEXT, path TEXT, subjects TEXT, source TEXT);
    """)
    paths = {}
    start = 0

    def flush(end):
        if start:
            db.execute(
                "INSERT INTO chapters VALUES(?,?,?,?,?,?,?)",
                (
                    start,
                    end,
                    parent,
                    title,
                    path,
                    json.dumps(sorted(names), ensure_ascii=False),
                    source,
                ),
            )

    last = 0
    for i, p, kind, label, text in db.execute(
        "SELECT id,parent,kind,source,text FROM blocks ORDER BY id"
    ):
        if not start or kind == "heading":
            flush(i)
            start = i
            parent = p
            title = (
                text
                if kind == "heading"
                else (
                    "前言与概览"
                    if db.execute(
                        "SELECT 1 FROM blocks WHERE kind='heading' LIMIT 1"
                    ).fetchone()
                    else "正文"
                )
            )
            path = paths[p] + " / " + title if p in paths else title
            paths[start] = path
            names = set(PART.findall("".join(path.split())))
            source = label
        if kind != "warning":
            names.update(PART.findall("".join(text.split())))
        last = i
    flush(last + 1)
    return len(paths)


def outline(db, term=""):
    sections = []
    matches = set()
    # A product in the PDF cover heading applies to the document as a whole.
    cover = None
    for (title,) in db.execute(
        "SELECT title FROM chapters WHERE start<=10 AND source LIKE '第 1 页%' ORDER BY start"
    ):
        if found := PART.match("".join(title.split())):
            cover = found[0]
            break
    if term:
        for (start,) in db.execute(
            """SELECT start FROM chapters c WHERE instr(path,?) OR EXISTS
                (SELECT 1 FROM blocks b WHERE b.id>=c.start AND b.id<c.stop AND instr(b.text,?))""",
            (term, term),
        ):
            matches.add(start)
    for r in db.execute("SELECT * FROM chapters ORDER BY start"):
        entry = dict(r)
        entry["subjects"] = json.loads(entry["subjects"])
        entry["inherited"] = []
        if cover and cover not in entry["subjects"]:
            entry["subjects"].append(cover)
            entry["inherited"].append(cover)
        if entry["start"] in matches and term not in entry["subjects"]:
            entry["subjects"].append(term)
        sections.append(entry)
    for section in sections:
        section["requirements"] = []
    # Group evidence by its source heading, including requirements where the
    # object is established by the heading rather than repeated in every sentence.
    pos = 0
    for idx, kind, text in db.execute(
        "SELECT id,kind,text FROM blocks WHERE kind IN ('text','heading','formula') ORDER BY id"
    ):
        while idx >= sections[pos]["stop"]:
            pos += 1
        section = sections[pos]
        if not REQUIRE.search(text) and kind != "formula":
            continue
        explicit = set(PART.findall("".join(text.split())))
        if term and term in text:
            explicit.add(term)
        category = next(
            (
                cat
                for cat, pattern in (
                    ("材料与工艺", "材料|硬度|热处理|加工|表面处理"),
                    ("检验", "检验|检测|试验|验收|测量"),
                    ("装配", "装配|安装|间隙|同轴|连接|配合|定位"),
                    ("尺寸与参数", "直径|长度|尺寸|公差|mm|厚度|转速|半径|宽度|[≥≤]"),
                )
                if re.search(pattern, text)
            ),
            "其他要求",
        )
        section["requirements"].append(
            {
                "block": idx,
                "category": category,
                "explicit": sorted(explicit),
                "excerpt": text[:220],
            }
        )
    return sections


def chapter_text(db, start):
    return "\n".join(
        r[0]
        for r in db.execute(
            """SELECT b.text FROM chapters c JOIN blocks b
        ON b.id>=c.start AND b.id<c.stop WHERE c.start=? AND kind!='warning' ORDER BY b.id""",
            (start,),
        )
    )
