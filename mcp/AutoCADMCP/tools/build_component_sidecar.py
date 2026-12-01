"""扫描图块库 DWG，生成或补全 .components.json 元数据骨架。

用法（需要 AutoCAD 正在运行）：
    python tools/build_component_sidecar.py --library "<DesignCenter 目录>/Pipe Fittings.dwg"
    python tools/build_component_sidecar.py --library <目录> --recursive

每个块会得到：名称、分类、以及按包围盒推导的两个端点锚点（end_a / end_b）。
已存在的字段不会被覆盖，只补缺失项；端口坐标是块基点局部坐标，供 component_insert 换算成世界坐标。
"""
import argparse
import json
import pythoncom
from pathlib import Path

from win32com.client import Dispatch

PROG_ID = "AutoCAD.Application.25.1"
def application():
    return Dispatch(pythoncom.GetActiveObject(PROG_ID).QueryInterface(pythoncom.IID_IDispatch))


def bounds(block):
    low = [1e18, 1e18, 1e18]
    high = [-1e18, -1e18, -1e18]
    found = False
    for entity in block:
        try:
            lo, hi = entity.GetBoundingBox()
        except Exception:
            continue
        found = True
        low = [min(a, b) for a, b in zip(low, lo)]
        high = [max(a, b) for a, b in zip(high, hi)]
    return (low, high) if found else (None, None)


def scan(app, path):
    db = app.GetInterfaceObject("ObjectDBX.AxDbDocument.25")
    db.Open(str(path))
    rows = {}
    for block in db.Blocks:
        name = str(block.Name)
        if name.startswith("*") or block.IsLayout or block.IsXRef or not block.Count:
            continue
        low, high = bounds(block)
        row = {"name": name}
        if low is not None:
            center_y = round((low[1] + high[1]) / 2, 4)
            row["ports"] = {
                "end_a": [round(low[0], 4), center_y],
                "end_b": [round(high[0], 4), center_y],
            }
            row["size"] = [round(high[i] - low[i], 4) for i in range(3)]
        rows[name] = row
    return rows


def merge(target, rows):
    existing = {}
    if target.is_file():
        existing = json.loads(target.read_text(encoding="utf-8-sig"))
    added = updated = 0
    for name, row in rows.items():
        if name not in existing:
            existing[name] = row
            added += 1
            continue
        changed = False
        for key, value in row.items():
            if not existing[name].get(key):
                existing[name][key] = value
                changed = True
        updated += 1 if changed else 0
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return added, updated


def main():
    parser = argparse.ArgumentParser(description="生成图块库元数据骨架。")
    parser.add_argument("--library", required=True, help="DWG 文件或目录的绝对路径。")
    parser.add_argument("--recursive", action="store_true", help="目录模式下递归扫描。")
    args = parser.parse_args()

    root = Path(args.library)
    files = sorted(root.rglob("*.dwg") if root.is_dir() and args.recursive else
                   root.glob("*.dwg") if root.is_dir() else [root])
    if not files:
        parser.exit(1, "未找到 DWG 文件。\n")
    app = application()
    for path in files:
        try:
            rows = scan(app, path)
        except Exception as error:
            print(f"跳过 {path.name}：{error}")
            continue
        if not rows:
            print(f"跳过 {path.name}：没有命名块。")
            continue
        target = path.with_suffix(".components.json")
        added, updated = merge(target, rows)
        print(f"{path.name}: 共 {len(rows)} 个块，新增 {added}，补全 {updated} -> {target.name}")


if __name__ == "__main__":
    main()
