"""把 components/别名表.json 里的别名写进各组件的 .components.json。

别名是数据，不是代码：改这张表就能调整检索命中，不用改服务代码。
表里没有的组件保持原样，已有别名不会被删除，重复的会去重。

用法：
    python tools/apply_aliases.py
    python tools/apply_aliases.py --dry-run
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "components"
TABLE = ROOT / "别名表.json"


def main():
    parser = argparse.ArgumentParser(description="把别名表写进组件元数据。")
    parser.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    parser.add_argument("--table", default=str(TABLE), help="别名表路径")
    args = parser.parse_args()

    table_path = Path(args.table)
    if not table_path.is_file():
        parser.exit(1, f"别名表不存在：{table_path}\n")
    table = json.loads(table_path.read_text(encoding="utf-8"))
    blocks = table.get("blocks", {})
    categories = table.get("categories", {})

    touched = added = missing = 0
    for meta_path in sorted(ROOT.rglob("*.components.json")):
        if meta_path == table_path:
            continue
        category = meta_path.parent.name
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        changed = False
        for block_name, row in data.items():
            wanted = list(blocks.get(block_name, [])) + list(categories.get(category, []))
            if not wanted:
                continue
            current = row.get("aliases") or []
            merged = current + [value for value in wanted if value not in current]
            if len(merged) != len(current):
                row["aliases"] = merged
                added += len(merged) - len(current)
                changed = True
        if changed:
            touched += 1
            if not args.dry_run:
                meta_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name in blocks:
        if not any(name in json.loads(p.read_text(encoding="utf-8"))
                   for p in ROOT.rglob("*.components.json") if p != table_path):
            missing += 1
            print(f"别名表里的块名在库中不存在：{name}")

    verb = "将写入" if args.dry_run else "已写入"
    print(f"{verb} {added} 条别名，涉及 {touched} 个文件；表中有 {missing} 个块名未匹配到。")


if __name__ == "__main__":
    main()
