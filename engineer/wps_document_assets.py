"""Materialize selected WPS inputs beside the task copy, never accept model paths."""
from pathlib import Path
import re
import shutil

from PIL import Image
from engineering_tasks import digest
from wps_docx_structure import Layout


def prepare_assets(body, tasks, evidence, info, directory):
    images, references, warnings = {}, [], []
    known = {s["evidence"]["taskId"]: s["evidence"] for s in evidence if s["id"].endswith(".1")}
    files = []
    documents = [info["reference"]] if info.get("reference") else []
    for task in tasks:
        folder, result = task["plan"].get("outputFolder"), task.get("result") or {}
        if not folder:
            continue
        root = Path(folder).resolve()
        for value in dict.fromkeys([result.get("savedPath"), *(result.get("files") or [])]):
            if not value:
                continue
            path = Path(value)
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            if task["kind"] == "wps" and path.suffix.lower() == ".docx":
                documents.append(path)
            elif path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                matches = [a for a in known[task["id"]]["artifacts"] if a["file"] == path.name]
                if len(matches) == 1 and matches[0].get("digest") and matches[0]["state"] != "版本冲突":
                    files.append((path, matches[0]["digest"], task["id"]))
    for ref in dict.fromkeys([*body.visual_paths, *info.get("imageRefs", [])]):
        for folder in dict.fromkeys([body.workspace_path, body.project_path]):
            if not folder:
                continue
            root = Path(folder).resolve()
            path = root / ref
            if (path.suffix.lower() in {".png", ".jpg", ".jpeg"} and path.is_file()
                    and not path.is_symlink() and path.resolve().is_relative_to(root)):
                files.append((path, digest(path), "本次引用"))
                break
    if len(files) > 32:
        warnings.append("图件超过 32 项，仅列出前 32 项。")
    for path, checksum, origin in files[:32]:
        if checksum in {x["digest"] for x in images.values()}:
            continue
        key = f"I{len(images)+1}"
        target = directory / (key + path.suffix.lower())
        try:
            if path.stat().st_size > 12000000:
                raise ValueError
            shutil.copyfile(path, target)
            if digest(target) != checksum:
                raise ValueError
            with Image.open(target) as img:
                if img.format not in {"PNG", "JPEG"} or img.width * img.height > 40000000:
                    raise ValueError
                img.verify()
        except (OSError, ValueError, Image.DecompressionBombError):
            warnings.append(f"{path.name} 图片不可用或版本变化。")
            continue
        images[key] = {"file": target.name, "name": path.name, "digest": checksum, "source": origin}
    chapter = re.search(r"参考.{0,25}?(第[一二三四五六七八九十\d]+章)", info["request"])
    for i, doc in enumerate(dict.fromkeys(documents), 1):
        checksum = digest(doc)
        layout = Layout(doc)
        if digest(doc) != checksum:
            raise ValueError("参考文档在读取期间发生变化。")
        for j, page in enumerate(layout.pages(), 1):
            text = "\n".join(b.get("text", "") for b in page if not chapter or
                             any(chapter[1] in h for h in b.get("headings", [])))
            if text.strip():
                references.append({"id": f"B{i}.{j}", "path": doc.name, "section": f"历史参考 {j}",
                                   "text": text, "digest": checksum})
    if chapter and documents and not references:
        warnings.append(f"参考文档未定位到{chapter[1]}。")
    return images, references, warnings

