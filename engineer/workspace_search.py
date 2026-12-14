"""Read-only inventory for the workspace bound to an agent request."""

import os
from pathlib import Path

from workspace_operations import visible_workspace_entry


def visible(path):
    try:
        return visible_workspace_entry(path, path.lstat()) and not path.is_symlink()
    except OSError:
        return False


def find_workspace_files(root, query="", extensions=(), offset=0):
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
