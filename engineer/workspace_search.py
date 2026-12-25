"""Read-only inventory for the workspace bound to an agent request."""

import os
import re
from pathlib import Path

from office_documents import OFFICE_SUFFIXES
from workspace_operations import visible_workspace_entry


def visible(path):
    try:
        return visible_workspace_entry(path, path.lstat()) and not path.is_symlink()
    except OSError:
        return False


def find_workspace_files(root, query="", extensions=(), offset=0, *, mentioned_in=None):
    base = Path(root).resolve()
    if not base.is_dir():
        return {"error": "当前工作区文件夹不存在或不可用。"}
    allowed = {item.casefold().lstrip(".") for item in extensions}
    terms = query.casefold().replace("\\", "/").split()
    matches = []
    scanned = 0
    limited = False

    def mark_incomplete(_error):
        nonlocal limited
        limited = True

    for directory, dirs, files in os.walk(base, followlinks=False, onerror=mark_incomplete):
        folder = Path(directory)
        dirs[:] = sorted(name for name in dirs if visible(folder / name)
                         and not getattr(folder / name, "is_junction", lambda: False)())
        if len(folder.relative_to(base).parts) >= 8 and dirs:
            limited = True
            dirs.clear()
        scanned += 1 + len(files)
        if scanned > 8000:
            limited = True
            break
        for name in files:
            if mentioned_in is not None and name.casefold() not in mentioned_in:
                continue
            path = folder / name
            if not visible(path):
                continue
            extension = path.suffix.lower().lstrip(".")
            relative = path.relative_to(base).as_posix()
            if (not allowed or extension in allowed) and all(term in relative.casefold() for term in terms):
                matches.append({"path": relative, "extension": extension})
    matches.sort(key=lambda item: item["path"].casefold())
    end = offset + 30
    return {"files": matches[offset:end], "matched": len(matches), "limited": limited,
            "next_offset": end if end < len(matches) else None}


def office_matches(root, query, filenames, provided):
    """Prefer named inputs, including when the workbench supplied no filename hits."""
    query = query.replace("\\", "/").casefold()
    candidates = [path for path in filenames if isinstance(path, str)
                  and Path(path).suffix.lower() in OFFICE_SUFFIXES and path not in provided]
    # A request for “工作区里的 Word 和 Excel” need not match any filename.
    formats = [ext for ext, pattern in ((".docx", r"docx|word|规格书|说明书|参数文档"),
                                       (".xlsx", r"xlsx|excel|参数表|尺寸表|参数文档"))
               if re.search(pattern, query)]
    supplied = {Path(path).suffix.lower() for path in provided}
    missing = set(formats) - supplied - {Path(path).suffix.lower() for path in candidates}
    if root and missing:
        result = find_workspace_files(root, extensions=missing)
        if not result.get("limited") and not result.get("next_offset"):
            candidates.extend(row["path"] for row in result.get("files", ()))
    matches = []
    for suffix in formats or sorted(OFFICE_SUFFIXES):
        paths = [path for path in candidates if path.lower().endswith(suffix)]
        exact = [path for path in paths if path.casefold() in query]
        named = [path for path in paths if Path(path).name.casefold() in query]
        if exact or named:
            matches.extend(exact or named)
        elif suffix not in supplied and suffix not in query and (suffix not in missing or len(paths) == 1):
            matches.extend(paths)
    return matches[:8]
