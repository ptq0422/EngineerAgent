"""Persistence and Excel export for read-only CAD analysis reports."""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from starlette.exceptions import HTTPException


def json_value(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_value(item) for item in value]
    return str(value)


def report_summary(report):
    types = Counter(entity.get("type", "未识别") for entity in report["entities"])
    return {
        "reportId": report["reportId"],
        "source": report["source"],
        "sourceName": report["sourceName"],
        "sourceDigest": report["sourceDigest"],
        "createdAt": report["createdAt"],
        "unitCode": report["unitCode"],
        "unit": report["unit"],
        "layerCount": len(report["layers"]),
        "entityCount": report["entityCount"],
        "matchedCount": report["matchedCount"],
        "truncated": report["truncated"],
        "typeCounts": dict(types),
        "layerNames": [layer.get("name") for layer in report["layers"]],
    }


def save_report(root, owner, thread, report):
    report_id = str(uuid4())
    directory = Path(root) / "cad-analyses"
    directory.mkdir(parents=True, exist_ok=True)
    saved = {
        **json_value(report),
        "reportId": report_id,
        "owner": str(owner),
        "threadId": thread,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    target = directory / f"{report_id}.json"
    pending = target.with_suffix(".pending")
    pending.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    pending.replace(target)
    return report_summary(saved)


def load_report(root, owner, thread, report_id):
    try:
        report = json.loads((Path(root) / "cad-analyses" / f"{report_id}.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "找不到该图纸分析报告。") from exc
    if report.get("owner") != str(owner) or report.get("threadId") != thread:
        raise HTTPException(404, "找不到该图纸分析报告。")
    return report


def file_digest(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_report(root, owner, thread, source_digest, options):
    directory = Path(root) / "cad-analyses"
    for target in sorted(directory.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            report = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (report.get("owner") == str(owner) and report.get("threadId") == thread
                and report.get("source") == options.get("source")
                and report.get("sourceDigest") == source_digest
                and report.get("analysisOptions") == options):
            return {**report_summary(report), "reused": True}
    return None


def source_history(tasks, source):
    by_output = {
        task.get("result", {}).get("cadId"): task
        for task in tasks
        if task.get("result", {}).get("cadId")
    }
    chain = []
    visited = set()
    current = source
    while current and current not in visited:
        visited.add(current)
        task = by_output.get(current)
        if not task:
            break
        chain.append(task)
        current = task.get("plan", {}).get("source")
    return list(reversed(chain))


def _cell_value(cell, value):
    value = json_value(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        cell.value = value[:32767]
        cell.data_type = "s"
    else:
        cell.value = value
    cell.alignment = Alignment(vertical="top", wrap_text=isinstance(value, str) and len(value) > 100)


def _worksheet(workbook, title, headers, rows, widths=None):
    sheet = workbook.create_sheet(title)
    sheet.append(headers)
    for row in rows:
        sheet.append([None] * len(headers))
        for index, value in enumerate(row, 1):
            _cell_value(sheet.cell(sheet.max_row, index), value)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="365F5B")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[1].height = 30
    for index, header in enumerate(headers, 1):
        width = widths[index - 1] if widths else min(max(len(header) * 2 + 4, 14), 36)
        sheet.column_dimensions[get_column_letter(index)].width = width
    return sheet


def _modification_rows(report):
    rows = []
    for task in report.get("sourceHistory", []):
        plan = task.get("plan", {})
        common = [task.get("createdAt"), task.get("id"), task.get("status"),
                  plan.get("source"), plan.get("sourceDigest"), task.get("result", {}).get("savedPath")]
        for item in plan.get("rows", []):
            original = item.get("original", {})
            rows.append(common + [
                item.get("handle"), item.get("operation"), original.get("layer"),
                item.get("before"), item.get("after"),
            ])
        for name, arguments in plan.get("calls", []):
            rows.append(common + [None, f"新增 {name}", arguments.get("layer"), None, arguments])
        if not plan.get("rows") and not plan.get("calls"):
            rows.append(common + [None, "修改计划无明细", None, None, None])
    return rows


def _missing_entity_fields(entity):
    required = {
        "acdbcircle": ("center", "radius"),
        "acdbarc": ("center", "radius", "start", "end"),
        "acdbline": ("start", "end", "length"),
        "acdbpolyline": ("coordinates", "length"),
        "acdb2dpolyline": ("coordinates", "length"),
        "acdb3dpolyline": ("coordinates", "length"),
        "acdbtext": ("insertion_point", "text", "text_height"),
        "acdbmtext": ("insertion_point", "text", "text_height"),
        "acdbblockreference": ("insertion_point",),
    }
    fields = set(entity.get("missing_fields", [])) | set(entity.get("unavailable_fields", []))
    fields.update(key for key in required.get(entity.get("type", "").casefold(), ()) if entity.get(key) is None)
    if entity.get("type", "").lower().endswith("dimension") and entity.get("measurement") is None:
        fields.add("measurement")
    return sorted(fields)


def export_excel(report, destination):
    workbook = Workbook()
    overview = workbook.active
    overview.title = "图纸概览"
    overview.append(["字段", "内容"])
    values = [
        ("来源图纸", report["sourceName"]),
        ("来源标识", report["source"]),
        ("来源 SHA-256", report["sourceDigest"]),
        ("分析时间（UTC）", report["createdAt"]),
        ("单位", report["unit"]),
        ("INSUNITS", report["unitCode"]),
        ("活动图层", report.get("activeLayer")),
        ("图层数", len(report["layers"])),
        ("模型空间实体总数", report["matchedCount"]),
        ("已读取实体数", report["entityCount"]),
        ("是否达到读取上限", "是" if report["truncated"] else "否"),
        ("范围", "模型空间；实体清单由 AutoCAD ActiveX 读取"),
    ]
    for row in values:
        overview.append([None, None])
        _cell_value(overview.cell(overview.max_row, 1), row[0])
        _cell_value(overview.cell(overview.max_row, 2), row[1])
    overview.freeze_panes = "A2"
    overview.column_dimensions["A"].width = 28
    overview.column_dimensions["B"].width = 76
    for cell in overview[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="365F5B")

    layer_counts = Counter(entity.get("layer", "") for entity in report["entities"])
    _worksheet(workbook, "图层", ["图层", "颜色索引", "可见", "锁定", "冻结", "本次读取实体数"], [
        [layer.get("name"), layer.get("color_index"), layer.get("visible"), layer.get("locked"),
         layer.get("frozen"), layer_counts.get(layer.get("name", ""), 0)]
        for layer in report["layers"]
    ])

    entity_headers = ["句柄", "类型", "图层", "图块名", "位置", "中心", "起点", "终点", "半径", "直径",
                      "测量值", "长度", "面积", "体积", "文字", "标注覆盖文字", "标注样式", "包围框", "颜色索引", "线型",
                      "坐标", "图块属性", "缺失字段"]
    entity_rows = []
    for entity in report["entities"]:
        radius = entity.get("radius")
        entity_rows.append([
            entity.get("handle"), entity.get("type"), entity.get("layer"), entity.get("block_name"),
            entity.get("insertion_point"), entity.get("center"), entity.get("start"), entity.get("end"),
            radius, radius * 2 if isinstance(radius, (int, float)) else None,
            entity.get("measurement"), entity.get("length"), entity.get("area"), entity.get("volume"),
            entity.get("text"), entity.get("text_override"), entity.get("style_name"), entity.get("bounds"),
            entity.get("color_index"), entity.get("linetype"),
            entity.get("coordinates"), entity.get("block_attributes"), _missing_entity_fields(entity),
        ])
    _worksheet(workbook, "图元清单", entity_headers, entity_rows)

    history_headers = ["任务时间", "任务 ID", "状态", "来源", "来源 SHA-256", "成果路径", "句柄", "操作", "图层", "修改前", "修改后"]
    _worksheet(workbook, "修改记录", history_headers, _modification_rows(report))

    issues = []
    if report["truncated"]:
        issues.append(["实体数量", f"共匹配 {report['matchedCount']} 个实体，本次读取前 {report['entityCount']} 个，报告已截断。", "需要时提高上限或按图层分批分析"])
    for entity in report["entities"]:
        missing = _missing_entity_fields(entity)
        if missing:
            issues.append(["实体字段缺失", f"句柄 {entity.get('handle')}（{entity.get('type')}）未能读取：{', '.join(missing)}。",
                           "在 AutoCAD 中核对实体类型、代理对象或图纸读取权限"])
    if not issues:
        issues.append(["分析状态", "本次覆盖的字段未发现读取缺失。", "自动检查不判断设计内容是否符合用途或规范"])
    _worksheet(workbook, "问题与未识别", ["类别", "说明", "建议核对"], issues)

    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(target.stem + ".pending.xlsx")
    workbook.save(pending)
    pending.replace(target)
    return target
