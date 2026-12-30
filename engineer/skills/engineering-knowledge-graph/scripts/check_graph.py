"""Validate a portable engineering graph and filter exact specification rows."""
import argparse
import json
import math
import sys
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fields(obj, names):
    require(isinstance(obj, dict), "需要 JSON 对象")
    for key in names.split():
        value = obj.get(key)
        require(isinstance(value, str) and value.strip(), f"缺少有效字段 {key}")


def validate(data):
    require(isinstance(data, dict), "根应为对象")
    for key in ("nodes", "edges"):
        require(isinstance(data.get(key), list), f"{key} 应为数组")
    nodes = {}
    for node in data["nodes"]:
        fields(node, "id type name")
        key = node["id"]
        require(key not in nodes, f"重复节点 {key}")
        nodes[key] = node
        if node["type"] == "规格":
            for prop in ("selectors", "dimensions"):
                group = node.get(prop)
                require(isinstance(group, dict) and group, f"{key} 缺少 {prop}")
                for name, value in group.items():
                    valid = isinstance(value, str) and value.strip()
                    if prop == "selectors" and type(value) in (int, float):
                        valid = math.isfinite(value)
                    require(name.strip() and valid, f"{key} 无效字段 {name}")
    require(nodes, "图谱为空")
    linked = set()
    for edge in data["edges"]:
        fields(edge, "from relation to condition status")
        fields(edge.get("source"), "document version locator quote")
        require(edge["status"] in ("待审核", "已发布", "已驳回"), "未知审核状态")
        a, b = edge["from"], edge["to"]
        require(a in nodes and b in nodes, f"悬空引用 {a} -> {b}")
        linked.update((a, b))
        if edge["relation"] == "具有规格":
            require(nodes[a]["type"] == "零件" and nodes[b]["type"] == "规格",
                    "具有规格须从零件指向规格")
    require(not nodes.keys() - linked, f"孤立节点 {sorted(nodes.keys() - linked)}")
    return nodes


def lookup(nodes, edges, part, filters):
    matches = {}
    missing = set()
    for edge in edges:
        if edge["relation"] != "具有规格" or edge["status"] == "已驳回":
            continue
        parent, row = nodes[edge["from"]], nodes[edge["to"]]
        if part != parent["name"]:
            continue
        keys = row["selectors"]
        if any(k not in keys or str(keys[k]) != v for k, v in filters.items()):
            continue
        missing.update(keys.keys() - filters.keys())
        pair = (parent["id"], row["id"])
        item = matches.setdefault(pair, {"part": pair[0], "row": row, "evidence": []})
        item["evidence"].append(edge)
    status = ("无匹配" if not matches else "条件不全" if missing else
              "多行匹配" if len(matches) > 1 else "唯一匹配")
    return {"result": status, "missing": sorted(missing), "candidates": list(matches.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--part")
    parser.add_argument("--select", action="append", default=[])
    args = parser.parse_args()
    filters = {}
    for term in args.select:
        k, _, v = term.partition("=")
        require(args.part and k and v and k not in filters, "需指定零件及不重复的 列名=值")
        filters[k] = v
    data = json.loads(args.graph.read_text(encoding="utf-8-sig"))
    nodes = validate(data)
    edges = data["edges"]
    result = {"nodes": len(nodes), "edges": len(edges), "result": "结构有效"}
    if args.part:
        result = lookup(nodes, edges, args.part, filters)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, OverflowError) as exc:
        sys.exit(f"校验失败　{exc}")
