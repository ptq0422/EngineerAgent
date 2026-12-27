"""Local fallback for standards with damaged font maps or scanned pages."""

import json
import os
from pathlib import Path
import re
import subprocess


def damaged(text, page):
    if not text.strip():
        return bool(page.images)
    return (
        "(cid:" in text
        or text.count("�") > 3
        or (
            len(text) > 90
            and len(re.findall("[一-龥]", text)) < len(text) * 0.04
            and len(re.findall(r"[!#$%&'()*?/]", text)) > len(text) * 0.07
        )
    )


def recognize(path, numbers):
    if not numbers or os.name != "nt":
        return {}
    exe = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        out = subprocess.run(
            [
                str(exe),
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(Path(__file__).with_name("read_pages.ps1")),
                str(path.resolve()),
                ",".join(map(str, numbers)),
            ],
            capture_output=True,
            timeout=25 + 10 * len(numbers),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        result = {}
        for line in out.stdout.decode("utf8").splitlines():
            item = json.loads(line)
            lines = []
            for raw in item["lines"]:
                raw = re.sub(r"(?<=\d)\s*[·.]\s*(?=\d)", ".", raw)
                raw = re.sub(r"(?<=[一-龥])\s+|\s+(?=[，。；、：])", "", raw)
                lines.append(raw)
            result[item["page"]] = "\n".join(lines).strip()
        return result
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def pages(pdf, path):
    for start in range(0, len(pdf.pages), 10):
        group = pdf.pages[start : start + 10]
        texts = {p.page_number: p.extract_text() or "" for p in group}
        bad = [
            p.page_number
            for p in group
            if path.parent.name in ("standards", "cad")
            and damaged(texts[p.page_number], p)
        ]
        recovered = recognize(path, bad)
        for page in group:
            n = page.page_number
            yield n, page, recovered.get(n, "") if n in bad else texts[n], n in bad
