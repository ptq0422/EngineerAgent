"""Select a usable SolidWorks process without saving or discarding other documents."""

import logging
from pathlib import PureWindowsPath

from starlette.exceptions import HTTPException

from solidworks_background import NoEligibleWorker

logger = logging.getLogger(__name__)


class DirtyMotionSource(HTTPException):
    """Only raised before the first write or trial movement on a working copy."""


async def on_motion_worker(pool, title, operation, *, preferred=None):
    """Release each contaminated process before waiting for another available slot."""
    tried = set()
    last = None
    while True:
        try:
            async with pool.lease(title, exclude=tried, preferred=preferred) as worker:
                try:
                    return await operation(worker)
                except DirtyMotionSource as exc:
                    tried.add(worker)
                    last = exc.detail
                    logger.warning("%s · 前台实例 %s · %s", title, worker, last)
        except NoEligibleWorker:
            raise HTTPException(409, f"{last} 已尝试 {len(tried)} 个前台实例，未找到可用的磁盘版本。"
                                "请保留未保存的修改，增加可用前台实例或自行确认保存后重试。") from None


def check_motion_instances(rows, *, source=True):
    """Validate metadata needed to identify and drive components. No geometric inspection."""
    if not isinstance(rows, list) or not 2 <= len(rows) <= 160:
        raise HTTPException(422, "总装需要包含 2–160 个可读取的零件实例。")
    names = set()
    dirty = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise HTTPException(422, f"第 {index} 个实例的组件信息无法读取。")
        name = row.get("name")
        ref = row.get("file_path")
        filename = PureWindowsPath(ref).name if isinstance(ref, str) else ""
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(422, f"第 {index} 个实例（{filename or '未知零件'}）缺少实例名。")
        if name.casefold() in names:
            raise HTTPException(422, f"实例名「{name}」重复，无法唯一定位运动组件。")
        names.add(name.casefold())
        label = f"「{name}」" + (f"（{filename}）" if filename else "")
        if row.get("suppressed") is True:
            raise HTTPException(422, f"实例{label}在当前配置中已被抑制，请解除抑制或选择其他配置。")
        if row.get("suppressed") is not False:
            raise HTTPException(422, f"无法读取实例{label}的抑制状态，请在 SolidWorks 中解析该实例。")
        if not isinstance(row.get("configuration"), str) or not row["configuration"].strip():
            raise HTTPException(422, f"实例{label}缺少引用配置，请检查该零件的配置。")
        if not filename:
            raise HTTPException(422, f"实例{label}缺少已保存的零件路径。")
        if PureWindowsPath(filename).suffix.casefold() != ".sldprt":
            raise HTTPException(422, f"实例{label}不是直接引用的 SLDPRT 零件，当前暂不支持嵌套总装。")
        if row.get("dirty"):
            dirty.append(label)
    if dirty and source:
        summary = "、".join(dirty[:4]) + (f"等 {len(dirty)} 个实例" if len(dirty) > 4 else "")
        raise DirtyMotionSource(409, f"实例{summary}在 SolidWorks 中有未保存标记。")


def require_motion_layout(initial_instances, rows, *, check_pose=True):
    """Check individual occurrences, including repeated instances of the same part."""
    from solidworks_motion import _matches, _rigid

    measured = {row["name"]: row for row in rows}
    if len(measured) != len(rows) or len(rows) != len(initial_instances):
        raise HTTPException(409, "运动总装的实例数量与源总装不一致。")
    for initial in initial_instances:
        name = initial["name"]
        current = measured.get(name)
        if not current:
            raise HTTPException(409, f"运动总装缺少源总装中的实例「{name}」。")
        if initial.get("file_path"):
            if PureWindowsPath(current.get("file_path") or "") != PureWindowsPath(initial["file_path"]):
                raise HTTPException(409, f"实例「{name}」引用的零件路径已改变。")
        elif current.get("part") != initial["part"]:
            raise HTTPException(409, f"实例「{name}」引用的零件已改变。")
        if current["configuration"] != initial["configuration"]:
            raise HTTPException(409, f"实例「{name}」的引用配置与源总装不一致。")
        try:
            matches = _matches(initial["transform"], _rigid(current.get("transform")))
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, f"无法读取实例「{name}」的保存位姿。") from exc
        if check_pose and not matches:
            raise HTTPException(409, f"实例「{name}」的初始位姿与源总装不一致。")
