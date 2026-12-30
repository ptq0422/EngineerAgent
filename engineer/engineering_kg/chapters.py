"""A chapter is the direct content of one heading; its descendants retain their own IDs."""

def index_chapters(db):
    db.executescript("""
        DROP TABLE IF EXISTS chapters;
        CREATE TABLE chapters(start INTEGER PRIMARY KEY, stop INTEGER, parent INTEGER,
        title TEXT, path TEXT, source TEXT);
    """)
    paths = {}
    start = 0

    def flush(end):
        if start:
            db.execute(
                "INSERT INTO chapters VALUES(?,?,?,?,?,?)",
                (
                    start,
                    end,
                    parent,
                    title,
                    path,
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
            source = label
        last = i
    flush(last + 1)
    return len(paths)


def chapter_text(db, start):
    return "\n".join(
        r[0]
        for r in db.execute(
            """SELECT b.text FROM chapters c JOIN blocks b
        ON b.id>=c.start AND b.id<c.stop WHERE c.start=? AND kind!='warning' ORDER BY b.id""",
            (start,),
        )
    )
