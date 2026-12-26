"""Route SolidWorks evidence methods and attach an auditable diagnosis to each check."""

from functools import lru_cache
from pathlib import Path
import re

_ROOT = Path(__file__).with_name("skills") / "solidworks-acceptance"
_METHODS = {"geometry": "尺寸与空间关系", "bores": "孔槽与贯通", "gears": "齿轮与周期特征", "review": "异常复核",
            "assembly": "装配与接口", "scope": "姿态与运动",
            "motion": "运动工况与测项", "motion-diagnosis": "机构故障定位"}
_REVIEW = {
    "decision_coverage": ("判定缺失", "先依据已采集的读数重新判定本项。"),
    "axial_fixed": ("轴向约束", "读取两实例间未抑制的原生端面重合配合，核对法向与指定轴。"),
    "configuration": ("配置不匹配", "读取零件活动配置与实例引用配置，在同一配置下重新取证。"),
    "component_state": ("组件状态", "核对实例抑制状态、未保存修改和引用文件。"),
    "motion_state": ("缺少姿态证据", "检查原生配合、驱动自由度、到位读数与采样范围。"),
    "assembly_scope": ("装配绑定", "核对装配清单、组成员及测项对应的零件和基准。"),
    "interface": ("接口定位", "核对两侧实例、局部轴和对应的圆柱面或端面。"),
    "version": ("文件版本", "对变化的文件和关联装配重新取证。"),
    "comparison": ("规格与单位", "核对原文单位、量纲和公差适用范围。"),
    "ray": ("贯通路径", "沿孔轴从孔口外发射射线，并核对两端孔口。"),
    "rims": ("孔口不完整", "补查内圆柱面及两端闭合圆边。"),
    "coverage": ("实例覆盖不足", "核对组内各实例和分裂面，补齐遗漏的读数。"),
    "inspection": ("读取异常", "查看读取错误并补查失败的几何项。"),
    "incomplete": ("几何不完整", "按实体或特征缩小枚举范围并核实没有截断。"),
}


@lru_cache(maxsize=None)
def guidance(name):
    if name == "core":
        return (_ROOT / "SKILL.md").read_text(encoding="utf-8").split("---\n", 2)[-1].split("按测项使用对应方法")[0]
    if name not in _METHODS:
        raise ValueError("Unknown inspection method")
    return (_ROOT / "references" / (name + ".md")).read_text(encoding="utf-8")


def requires_pose(row):
    label = row["parameter"]
    if re.search("全程|运动中|滑动时|缩回|伸出(?:后|端点|状态|工况|位置|时)|极限位置", label):
        return True
    if row.get("frame") == "part":
        return False
    if row.get("constraint") or re.search("轴向固定|轴向锁定", label):
        return False
    if row.get("frame") == "motion":
        return True
    return bool(re.search(
        r"行程|滑动配合|同心滑动|限位范围|自由度|传动比|转动范围|转角范围|驱动位移|运动范围", label)
        or re.search(r"(?:缩回|伸出)(?:状态|工况|位置|总长|轴向|极限|时)|极限位置", row["specification"]))


def method(row):
    rule = row.get("rule") or {}
    if requires_pose(row) or (row.get("rule") or {}).get("motion"):
        return "scope"
    if row.get("frame") == "assembly" or rule.get("interface") or rule.get("op") in {
            "component_group_count", "component_type_count", "component_count", "mate_count", "interference"}:
        return "assembly"
    if re.search("齿|模数|分度圆|压力角", row["parameter"]):
        return "gears"
    if re.search("孔|槽|贯通|内径", row["parameter"]) or rule.get("op") in {"grid", "through", "slot_side"}:
        return "bores"
    return "geometry"


def diagnostic_prompt(parameters):
    topics = sorted({method(row) for row in parameters.values()})
    return "\n".join(guidance(name) for name in ["core", *topics])


def describe_checks(rows):
    trace = []
    for row in rows:
        if row.get("criteria"):
            continue
        topic = method(row)
        info = {"id": topic, "name": _METHODS[topic]}
        if row.get("status") == "missing":
            label, action = _REVIEW.get(row.get("reasonCode"), ("证据定位", "按原文确认目标对象、基准和实测范围。"))
            if topic == "scope" and re.search("行程|限位|滑动|自由度|固定", row["parameter"]):
                action = "读取配合类型、方向与限位值，并核对允许的运动范围。"
            info.update(issue=label, nextStep=action)
        row["inspection"] = info
        trace.append({"requirement": row.get("id"), "status": row.get("status"), "method": topic,
                      "reasonCode": row.get("reasonCode"), "detail": row.get("detail"),
                      **{k: row[k] for k in ("agentReview", "reviewError", "reviewCorrection") if k in row},
                      "readings": [f.get("id") for f in row.get("evidence", ())]})
    return trace
