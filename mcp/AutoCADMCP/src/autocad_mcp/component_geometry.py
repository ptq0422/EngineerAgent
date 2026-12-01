"""读取 AutoCAD 块几何并审计组件元数据。"""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from . import activex as cad
from .component_validation import _load_sidecar
from .components import _DEFAULT_ROOT, _db, _unit_name
from .protocol import CadError, mcp


@dataclass(frozen=True)
class GeometryIssue:
    severity: str
    code: str
    block_name: str
    message: str

    def as_dict(self):
        return {"severity": self.severity, "code": self.code,
                "block_name": self.block_name, "message": self.message}


def _point(values):
    point = [round(float(value), 6) for value in values]
    return point if len(point) == 3 and all(isfinite(value) for value in point) else None


def _bounds(block):
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    entities = 0
    failures = 0
    for entity in block:
        try:
            first, second = entity.GetBoundingBox()
            first = _point(first)
            second = _point(second)
            if first is None or second is None:
                failures += 1
                continue
            low = [min(left, first_value, second_value)
                   for left, first_value, second_value in zip(low, first, second)]
            high = [max(right, first_value, second_value)
                    for right, first_value, second_value in zip(high, first, second)]
            entities += 1
        except Exception:
            failures += 1
    if not entities:
        return None, None, entities, failures
    return ([round(value, 6) for value in low],
            [round(value, 6) for value in high], entities, failures)


def _size(low, high):
    return [round(max(0.0, high[index] - low[index]), 6) for index in range(3)]


def _close_enough(actual, expected):
    tolerance = max(0.01, max(abs(actual), abs(expected), 1.0) * 0.005)
    return abs(actual - expected) <= tolerance


def _audit_block(block_name, block, metadata):
    issues = []
    low, high, entities, failures = _bounds(block)
    if low is None:
        issues.append(GeometryIssue("error", "no_geometry", block_name,
                                    "块没有可读取包围盒的实体。"))
        return None, issues
    if failures:
        issues.append(GeometryIssue("warning", "unreadable_entity", block_name,
                                    f"{failures} 个实体无法读取包围盒，尺寸可能不完整。"))
    actual_size = _size(low, high)
    row = metadata if isinstance(metadata, dict) else {}
    declared_size = row.get("size")
    if isinstance(declared_size, list) and len(declared_size) in (2, 3):
        expected_size = [float(value) for value in declared_size]
        expected_size += [0.0] * (3 - len(expected_size))
        for axis, (actual, expected) in enumerate(zip(actual_size, expected_size)):
            if not _close_enough(actual, expected):
                issues.append(GeometryIssue(
                    "warning", "size_mismatch", block_name,
                    f"第 {axis} 轴尺寸元数据为 {expected:g}，实际包围盒为 {actual:g}。"
                ))
    ports = row.get("ports", {})
    if isinstance(ports, dict):
        for port_name, point in ports.items():
            if not isinstance(point, list) or len(point) not in (2, 3):
                continue
            values = [float(value) for value in point] + [0.0]
            outside = [
                values[index] < low[index] - max(0.01, actual_size[index] * 0.01)
                or values[index] > high[index] + max(0.01, actual_size[index] * 0.01)
                for index in range(3)
            ]
            if any(outside):
                issues.append(GeometryIssue(
                    "warning", "port_outside_bounds", block_name,
                    f"接口 {port_name} 坐标 {point} 在实际包围盒外。"
                ))
    if any(value <= 0 for value in actual_size[:2]):
        issues.append(GeometryIssue("warning", "zero_size", block_name,
                                    f"实际二维尺寸为 {actual_size}，可能是点、文字或空几何。"))
    return {"size": actual_size, "min": low, "max": high, "entity_count": entities,
            "entity_failures": failures}, issues


def audit_file(app, path):
    """审计一个 DWG，返回块级结果和问题。"""
    path = Path(path).resolve()
    sidecar = path.with_suffix(".components.json")
    metadata, issues = _load_sidecar(sidecar) if sidecar.is_file() else ({}, [])
    report_issues = [issue.as_dict() for issue in issues]
    source = _db(app, path)
    blocks = []
    try:
        for block in source.Blocks:
            name = str(block.Name)
            if name.startswith("*") or block.IsLayout or block.IsXRef or not block.Count:
                continue
            geometry, block_issues = _audit_block(name, block, metadata.get(name, {}))
            blocks.append({"block_name": name, "unit_code": int(block.Units),
                           "unit": _unit_name(int(block.Units)),
                           "origin": [round(float(value), 6) for value in block.Origin],
                           "geometry": geometry,
                           "issues": [issue.as_dict() for issue in block_issues]})
    finally:
        try:
            source.Close()
        except Exception:
            pass
    return {"source": str(path), "blocks": blocks, "issues": report_issues}


def audit_library(app, paths):
    reports = []
    for path in paths:
        try:
            reports.append(audit_file(app, path))
        except Exception as error:
            reports.append({"source": str(Path(path).resolve()), "blocks": [],
                            "issues": [{"severity": "error", "code": "dwg_read",
                                         "message": str(error)}]})
    issue_list = [issue for report in reports for issue in report["issues"]]
    for report in reports:
        issue_list.extend(issue for block in report["blocks"] for issue in block["issues"])
    return {"files": reports,
            "summary": {"file_count": len(reports),
                        "block_count": sum(len(report["blocks"]) for report in reports),
                        "issue_count": len(issue_list),
                        "errors": sum(issue["severity"] == "error" for issue in issue_list),
                        "warnings": sum(issue["severity"] == "warning" for issue in issue_list)}}


@mcp.tool()
@cad.on_sta(retry_busy=True)
def component_geometry_audit(library: str | None = None, include_clean: bool = False) -> dict:
    """读取 DWG 块几何，检查元数据尺寸和接口是否与实际包围盒一致。

    这是只读审计，不会修改 DWG 或 JSON。默认只返回有问题的块，
    include_clean=true 时返回全部块的几何摘要。需要 AutoCAD 运行以通过 ObjectDBX 读取 DWG。
    """
    root = Path(library).expanduser() if library else _DEFAULT_ROOT
    if not root.is_absolute() or not root.exists():
        raise CadError("组件库路径必须是存在的绝对目录或 DWG 文件。")
    if root.is_file():
        if root.suffix.casefold() != ".dwg":
            raise CadError("单文件审计路径必须是 DWG 文件。")
        paths = [root.resolve()]
    else:
        paths = sorted(path for path in root.resolve().rglob("*.dwg") if path.is_file())
    report = audit_library(cad.application(), paths)
    if not include_clean:
        for file_report in report["files"]:
            file_report["blocks"] = [block for block in file_report["blocks"] if block["issues"]]
    return report
