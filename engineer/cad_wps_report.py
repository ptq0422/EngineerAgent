"""Produce a reviewable WPS Writer task from a specific saved CAD revision."""
import asyncio
from datetime import datetime
import math
from pathlib import Path
import re

from starlette.exceptions import HTTPException

from cad_revision_checks import revision_summary
from cad_coverage import read_saved_geometry
from cad_plan_audit import verify_dwg
from engineering_tasks import digest
from wps_document_workflow import DocumentPlan, plan_new_document


def requests_cad_record(text):
    return bool(re.search(r"当前\s*(?:的)?\s*(?:DWG|图纸|图面|图档)|这张图", text, re.I)
                and re.search(r"(?:验收|复核|核验|校核|检验)(?:报告|记录|文档)|尺寸核对表", text)
                and not re.search(r"(?:不要|不用|无需|不必)(?:读取|使用|参考)?当前|(?:新建|绘制|画一张|修改|重画)当前", text))


def verify_report_source(source):
    for name in ("path", "published"):
        if not source.get(name):
            continue
        _check_file(Path(source[name]), source["sha256"])


def _check_file(path, expected):
    if path.is_symlink() or not path.is_file() or digest(path) != expected:
        raise HTTPException(409, "来源 DWG 已移动或变化，请重新复核后生成文档。")


async def plan_cad_record(body, task, path, parameters, root):
    plan, result = task["plan"], task["result"]
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not result.get("verified"):
        raise HTTPException(409, "当前 DWG 缺少可复核的保存记录。")
    source = {"path": str(path), "sha256": await asyncio.to_thread(digest, path), "taskId": task["id"]}
    if result.get("savedPath") and Path(result["savedPath"]) != path:
        source["published"] = result["savedPath"]
        await asyncio.to_thread(verify_report_source, source)
    status, detail = await verify_dwg({**task, "result": {**result, "savedPath": str(path)}})
    if status == "unavailable":
        raise HTTPException(422, f"当前 DWG 无法复核。{detail}")
    handles = dict(result.get("geometryHandles", []))
    try:
        saved = await read_saved_geometry(path, set(handles.values()))
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        raise HTTPException(422, "无法读回 DWG 实测尺寸，请检查来源图纸。") from exc
    await asyncio.to_thread(verify_report_source, source)
    unit = plan["planV2"]["unit"]
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    source["checkedAt"] = stamp
    source["status"] = status
    heading = "已登记的几何关系通过复核" if status == "passed" else "存在未通过的几何检查"
    title = plan.get("outputTitle") if path.stem == result.get("cadId") else path.stem
    title = " ".join((title or path.stem).split())
    synopsis = [f"图纸《{title}》于 {stamp} 复核。", detail[:1500].rstrip("。") + "。"]
    features = plan["planV2"].get("features", [])
    findings, used, metadata = [], set(), []
    for feature in features:
        if feature["kind"].casefold() not in {"door_opening", "window_opening"}:
            continue
        key = feature["id"]
        label = feature.get("properties", {}).get("name") or key
        sill = feature.get("properties", {}).get("sill_height")
        if type(sill) in (float, int):
            metadata.append(f"{label}窗台高 {sill:g} {unit}")
        dimension = key + ".width"
        handle = handles.get(dimension)
        width = saved.get(handle, {}).get("measurement")
        if width is None:
            continue
        used.add(dimension)
        line = f"{label}洞宽 {width:.6g} {unit}（#{handle}）。"
        if feature["kind"].casefold() == "door_opening":
            leaves = [saved.get(handles.get(key + suffix), {}) for suffix in (".leaf", ".leaf_2")]
            lengths = [math.dist(item["start"], item["end"]) for item in leaves if "start" in item and "end" in item]
            if len(lengths) == 2 and math.isclose(*lengths, abs_tol=1e-6):
                line += f"两扇门扇各宽 {lengths[0]:.6g} {unit}。"
            elif lengths:
                line += "门扇实测长度为 " + "、".join(f"{v:.6g}" for v in lengths) + f" {unit}。"
        findings.append(line)
    dims = []
    total = 0
    for axis, label in (("x", "水平"), ("y", "竖直"), ("aligned", "对齐"), ("diametric", "直径")):
        values = [f"{saved[h]['measurement']:.6g}（#{h}）" for key, h in handles.items()
                  if key not in used and saved.get(h, {}).get("axis") == axis and "measurement" in saved[h]]
        total += len(values)
        for index in range(0, len(values), 4):
            dims.append(f"{label}尺寸（{unit}）为 " + "、".join(values[index:index+4]) + "。")
    sections = [{"heading": heading, "paragraphs": synopsis}]
    if parent := plan.get("revisionBase"):
        source["parentTaskId"] = parent.get("taskId")
        source["parentSha256"] = parent.get("sha256")
        if source["parentSha256"]:
            synopsis.append(f"本版图纸由 SHA-256 前 16 位为 {source['parentSha256'][:16]} 的上一版修订而来。")
    if comparison := result.get("revisionComparison"):
        synopsis.append("保存时的修订复核。" + revision_summary(comparison))
    if revision := plan.get("excelRevision"):
        changes = revision["changes"]
        lines = [f"{revision['path']}，表格 SHA-256 前 16 位为 {revision['sha256'][:16]}。"]
        for row in changes[:12]:
            if row.get("datum"):
                left, right = row["marginsAfter"]
                if row.get("added"):
                    lines.append(f"{row['datum']}，孔数由 {len(row['members'])-len(row['added'])} 增至 "
                                 f"{len(row['members'])}，孔距 {row['after']:g} {row['unit']}，"
                                 f"左右孔心边距分别为 {left:g} 和 {right:g} {row['unit']}。")
                    continue
                lines.append(f"{row['cell']} 的{row['label']}由 {row['before']:g} 调整为 {row['after']:g} "
                             f"{row['unit']}，{row['datum']}，左右孔心边距分别为 {left:g} 和 {right:g} {row['unit']}。")
                continue
            lines.append(f"{row['cell']} 的{row['label']}由 {row['before']:g} 调整为 {row['after']:g} "
                         f"{row['unit']}，直接绑定 {len(row['members'])} 个图元。")
        if len(changes) > 12:
            lines.append(f"共 {len(changes)} 项变更，完整明细请查阅任务单。")
        sections.append({"heading": "本版表格参数变更", "paragraphs": lines})
    if findings:
        sections.append({"heading": "门窗洞口实测", "paragraphs": findings[:15]})
    if dims:
        sections.append({"heading": "其他标注实测" if findings else "图纸标注实测", "paragraphs": dims[:12]})
    review = ["请对照原始要求检查用途、文字说明、图面可读性和未标注的设计条件。自动复核只覆盖已登记的几何关系。"]
    if metadata:
        review.insert(0, "计划中注明" + "、".join(metadata[:8]) + "。高度需结合立面或现场核对。")
    if len(findings) > 15 or len(dims) > 12 or len(metadata) > 8:
        review.append(f"本记录节选部分数据。共识别 {len(findings)} 项洞口和 {total} 项其余尺寸，请查阅原图核对完整数据。")
    if status != "passed":
        review.insert(0, "请先核对未通过的项目。下列文件标识用于定位本次复核版本。")
    review.append(f"图纸 SHA-256 前 16 位为 {source['sha256'][:16]}。")
    sections.append({"heading": "人工复核范围", "paragraphs": review})
    document = DocumentPlan(output_title=f"{title[:65]}验收记录", sections=sections)
    payload = await plan_new_document(body, document, parameters, root=root)
    return {**payload, "cadReportSource": source}
