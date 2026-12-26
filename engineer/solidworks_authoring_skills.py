"""Load only the local SolidWorks guidance needed by the current planner."""

from functools import lru_cache
from pathlib import Path

from solidworks_axes import AXIS_GUIDANCE


_ROOT = Path(__file__).with_name("skills") / "solidworks-authoring"
_REFERENCES = {"part", "assembly", "motion", "drawing", "recovery"}

STATIC_ASSEMBLY_GUIDANCE = (
    "静态总装与静态验收只看设计初态，不需要添加任何运动效果。"
    "建总装时按各实例的原点和朝向用 insert_components 放置，按要求固定基座，核对初态位置、间隙和干涉后保存。"
    "同轴、贴合、间距等几何要求通过初态定位和测量核对，默认省略 joints，不调用 add_mate 或 add_mates。"
    "例如摆臂铰孔与支柱同轴、臂端朝 +X 时，按该姿态放置即可，不为保留转动自由度设置浮动或创建铰接配合。"
    "只有规格明确要求原生静态配合或验收需要约束证据时，才逐项建立必要的静态配合，禁止使用 add_mates。"
    "例如 axial_fixed 需要相应实例的实际端面重合配合，不能只看位置。"
    "资料中的行程、转角和传动关系仅用于预留几何空间，不创建运动副、限位、传动、驱动或动画，不试驱或采样。"
)


@lru_cache(maxsize=None)
def guidance(stage):
    if stage == "planning":
        skill = (_ROOT / "SKILL.md").read_text(encoding="utf-8")
        return skill.split("---\n", 2)[-1].partition("## 按阶段读取")[0].strip()
    if stage not in _REFERENCES:
        raise ValueError("Unknown SolidWorks authoring stage")
    text = (_ROOT / "references" / f"{stage}.md").read_text(encoding="utf-8").strip()
    return AXIS_GUIDANCE + "\n" + text if stage in {"part", "assembly"} else text


def planning_guidance(*, drawing, assembly=False, recovery=False):
    """Top-level planners can build single parts or delegate component work."""
    stages = ["planning", "part"]
    if assembly:
        stages.append("assembly")
    if drawing:
        stages.append("drawing")
    if recovery:
        stages.append("recovery")
    sections = [guidance(stage) for stage in stages]
    if assembly:
        sections.append(STATIC_ASSEMBLY_GUIDANCE)
        if recovery:
            sections.append(
                "静态总装续建先按原规格核对失败配合的用途。若仅为实现运动且确认未写入，"
                "在新任务图中省略该节点并更新后续依赖，不要换用单条配合重试。保留必需的静态约束。"
            )
    return "\n" + "\n\n".join(sections) + "\n"
