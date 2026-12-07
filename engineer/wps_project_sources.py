"""Bounded retrieval from the current project for WPS design planning."""

import os
import re
from pathlib import Path

from agent_knowledge import FORMATS, file_chunks


def project_sources(root, query, limit=8):
    if not root:
        return []
    base = Path(root).resolve()
    words = re.findall(r"[a-z0-9][a-z0-9._-]+|[\u3400-\u9fff]+", query.casefold())
    terms = set(words)
    for word in words:
        if len(word) > 3 and "\u3400" <= word[0] <= "\u9fff":
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    terms.difference_update({"设计", "文档", "项目", "生成", "请帮", "编制", "说明"})
    terms = sorted(terms, key=lambda word: (-len(word), word))[:80]

    def score(value):
        value = value.casefold()
        return sum(len(term) for term in terms if term in value)

    candidates = []
    for index, (directory, dirs, files) in enumerate(os.walk(base, followlinks=False)):
        if index >= 160:
            break
        folder = Path(directory)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                         and name not in {"node_modules", "build", "dist"}
                         and not (folder / name).is_symlink()
                         and not getattr(folder / name, "is_junction", lambda: False)())
        if len(folder.relative_to(base).parts) >= 6:
            dirs.clear()
        for name in sorted(files):
            path = folder / name
            if path.suffix.lower() in FORMATS and not name.startswith((".", "~$")) and not path.is_symlink():
                relative = path.relative_to(base).as_posix()
                candidates.append((relative, path))
            if len(candidates) >= 500:
                break
        if len(candidates) >= 500:
            break

    hits = []
    for relative, path in sorted(candidates, key=lambda entry: -score(entry[0]))[:36]:
        try:
            if not path.resolve(strict=True).is_relative_to(base) or path.stat().st_size > 6_000_000:
                continue
            chunks = file_chunks(path)
        except Exception:
            continue
        for chunk in sorted(chunks, key=lambda row: -score(row["text"]))[:2]:
            relevance = score(relative) * 2 + score(chunk["text"])
            hits.append((relevance, relative, chunk))
    ranked = sorted(hits, key=lambda item: (-item[0], item[1]))
    selected = [hit for hit in ranked if hit[0] > 0][:limit] or ranked[:min(4, limit)]
    return [{"id": f"S{index}", "path": relative, **chunk} for index, (_, relative, chunk) in enumerate(selected, 1)]
