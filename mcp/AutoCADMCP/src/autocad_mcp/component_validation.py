"""离线检查组件库目录和组件元数据。"""

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path


_STRING_FIELDS = {
    "name", "spec", "category", "unit", "standard", "material",
    "part_number", "description",
}
_SIDECAR_SUFFIX = ".components.json"


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    path: str
    message: str

    def as_dict(self):
        return {"severity": self.severity, "code": self.code,
                "path": self.path, "message": self.message}


def _sidecar_dwg(path):
    name = path.name
    if not name.endswith(_SIDECAR_SUFFIX):
        return path.with_suffix(".dwg")
    return path.with_name(name[:-len(_SIDECAR_SUFFIX)] + ".dwg")


def _number_list(value, lengths, label):
    if not isinstance(value, list) or len(value) not in lengths:
        return f"{label}必须是长度为 {sorted(lengths)} 的数字数组。"
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not isfinite(item)
           for item in value):
        return f"{label}必须只包含有限数字。"
    return None


def _validate_row(block_name, row, path):
    issues = []
    location = f"{path}#{block_name}"
    if not isinstance(row, dict):
        return [Issue("error", "row_type", location, "组件配置必须是对象。")]

    for field in _STRING_FIELDS:
        if field in row and not isinstance(row[field], str):
            issues.append(Issue("error", "field_type", location,
                                f"字段 {field} 必须是字符串。"))

    aliases = row.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(item, str) for item in aliases):
        issues.append(Issue("error", "aliases_type", location, "aliases 必须是字符串数组。"))

    ports = row.get("ports", {})
    if not isinstance(ports, dict):
        issues.append(Issue("error", "ports_type", location, "ports 必须是名称到坐标的对象。"))
    else:
        for port_name, point in ports.items():
            if not isinstance(port_name, str) or not port_name.strip():
                issues.append(Issue("error", "port_name", location, "接口名称不能为空。"))
                continue
            message = _number_list(point, (2, 3), f"接口 {port_name} 坐标")
            if message:
                issues.append(Issue("error", "port_point", location, message))

    for field in ("size", "base_point"):
        if field in row:
            message = _number_list(row[field], (2, 3), field)
            if message:
                issues.append(Issue("error", "field_shape", location, message))
    return issues


def load_sidecar(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return None, [Issue("error", "json_read", str(path), f"无法读取 JSON：{error}")]
    if not isinstance(data, dict):
        return None, [Issue("error", "root_type", str(path), "元数据根节点必须是块名到配置的对象。")]

    issues = []
    for block_name, row in data.items():
        if not isinstance(block_name, str) or not block_name.strip():
            issues.append(Issue("error", "block_name", str(path), "块名不能为空。"))
            continue
        issues.extend(_validate_row(block_name, row, str(path)))
    return data, issues


def library_files(root, pattern, recursive=True):
    entries = root.rglob(pattern) if recursive else root.glob(pattern)
    return sorted(path for path in entries if path.is_file() and path.resolve() == path)


def validate_library(root, *, recursive=True, claimed=None):
    """检查组件库，返回 MCP 和命令行共用的字典报告。"""
    root = Path(root).expanduser()
    issues = []
    if not root.is_absolute():
        issues.append(Issue("error", "root_absolute", str(root), "组件库路径必须是绝对路径。"))
        return _report(root, [], issues)
    elif not root.is_dir():
        issues.append(Issue("error", "root_missing", str(root), "组件库目录不存在。"))
        return _report(root, [], issues)

    root = root.resolve()
    dwgs = library_files(root, "*.dwg", recursive)
    sidecars = library_files(root, "*.components.json", recursive)
    if claimed is not None:
        previous = set(claimed)
        claimed.update(dwgs)
        claimed.update(sidecars)
        dwgs = [path for path in dwgs if path not in previous]
        sidecars = [path for path in sidecars if path not in previous]
    dwg_set = set(dwgs)
    sidecar_set = set(sidecars)
    rows_by_block = defaultdict(list)
    component_count = 0
    missing_optional = Counter()

    for dwg in dwgs:
        if dwg.with_suffix(".components.json") not in sidecar_set:
            issues.append(Issue("warning", "missing_sidecar", str(dwg),
                                "DWG 没有同名组件元数据，仍可索引块名，但缺少补充说明。"))

    for sidecar in sidecars:
        if _sidecar_dwg(sidecar) not in dwg_set:
            issues.append(Issue("warning", "orphan_sidecar", str(sidecar),
                                "组件元数据没有找到同名 DWG。"))
        data, row_issues = load_sidecar(sidecar)
        issues.extend(row_issues)
        if data is None:
            continue
        for block_name, row in data.items():
            if not isinstance(row, dict):
                continue
            component_count += 1
            rows_by_block[block_name.casefold()].append((sidecar, block_name))
            for field in ("name", "spec", "unit", "ports", "size"):
                if field not in row or row[field] in (None, "", [], {}):
                    missing_optional[field] += 1

    for locations in rows_by_block.values():
        if len(locations) > 1:
            files = "、".join(str(path) for path, _ in locations)
            names = "、".join(name for _, name in locations)
            issues.append(Issue("warning", "duplicate_block_name", files,
                                f"块名 {names} 在多个元数据文件中重复，插入时可能产生同名块冲突。"))

    labels = {
        "name": "显示名",
        "spec": "规格",
        "unit": "JSON 中声明的单位",
        "ports": "接口坐标",
        "size": "尺寸",
    }
    for field, count in missing_optional.items():
        if count:
            message = f"{count} 个组件缺少可选字段 {labels[field]}。"
            if field == "unit":
                message += "插入时仍会读取 DWG 块单位；若 DWG 未定义单位则不做换算。"
            issues.append(Issue("warning", "missing_field", str(root), message))
    return _report(root, dwgs, issues, len(sidecars), component_count)


def _report(root, dwgs, issues, sidecar_count=0, component_count=0):
    errors = [issue.as_dict() for issue in issues if issue.severity == "error"]
    warnings = [issue.as_dict() for issue in issues if issue.severity == "warning"]
    return {"root": str(root.resolve()), "dwg_count": len(dwgs),
            "sidecar_count": sidecar_count, "component_count": component_count,
            "errors": errors, "warnings": warnings, "valid": not errors}
