"""One local Python invocation per file. No API server or remote document upload."""

import json
import sys
from pathlib import Path


def parse_file(source, target):
    import mineru

    result = mineru.parse(Path(source).resolve(), tier="basic")
    with Path(target).open("w", encoding="utf8") as out:
        for page in result.structured_content()["pages"]:
            for position, block in enumerate(page.get("blocks", []), 1):
                entry = {key: block.get(key) for key in ("type", "content", "level")}
                for key in ("captions", "footnotes"):
                    entry[key] = [
                        v["content"] for v in block.get(key, []) if v.get("content")
                    ]
                if block.get("type") in ("image", "figure"):
                    entry.update(
                        image_source=block.get("image_source"), bbox=block.get("bbox")
                    )
                entry.update(page=page["page_idx"] + 1, position=position)
                print(json.dumps(entry, ensure_ascii=False), file=out)


if __name__ == "__main__":
    parse_file(*sys.argv[1:])
