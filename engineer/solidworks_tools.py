
"""Discover and execute reviewed SolidWorks MCP tool sequences."""
import asyncio
import hashlib
import json
import logging
import math
import re
import shutil
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
from typing import Any
from uuid import uuid4

from jsonschema import validators
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from agent_activity import activity
from agent_outputs import INTERMEDIATE_FOLDER, OUTPUT_FOLDERS, output_subfolder
from engineering_tasks import digest, is_part_batch
from solidworks_evidence import SolidWorksAcceptanceBinding, acceptance_verdict, expectation_result, read_bound_expectations
from solidworks_graph import result_dependencies
from solidworks_mechanism import VerifyModelInput
from solidworks_snapshot import capture_model_snapshot
from solidworks_motion_source import check_motion_instances, require_motion_layout
from workflow_intent import solidworks_drawing_requested

logger = logging.getLogger(__name__)

ELLIPSE_SECTION_GUIDANCE = (
    "半椭圆截面用 add_equation_curve 直接画保留的半边，再用 add_line 精确连接曲线的两个端点。"
    "用当前草图坐标写方程和端点，参考 add_equation_curve 返回的 endpoints_mm。"
    "整椭圆加贯穿直线后连续三次 sketch_trim 在 SolidWorks 可能删除整条椭圆及直线，禁止用该做法。"
)
_ELLIPSE_TRIM_SEQUENCE = ("add_ellipse", "add_line", "sketch_trim", "sketch_trim", "sketch_trim")

_catalog = {}
_catalog_at = 0.0
_catalog_lock = asyncio.Lock()
MAX_TOOL_QUERY = 50
DEFAULT_PLANNING_TOOLS = (
    "create_part", "open_model", "save_file", "create_extruded_profile",
    "create_cut_profile", "create_sketch", "add_sketch_entities", "exit_sketch",
    "create_reference_plane", "list_bodies", "rebuild_model", "verify_model",
)
BATCH_TOOLS = ("add_sketch_entities", "create_extruded_profile", "create_cut_profile",
               "create_hole_group", "create_section_profiles", "apply_fillets",
               "inspect_geometry", "inspect_model_state", "list_ray_hits_batch")
COMMON_PART_TOOLS = (
    *BATCH_TOOLS,
    "create_part", "open_model", "open_models", "get_model_info", "list_open_documents", "activate_document",
    "create_sketch", "exit_sketch", "add_line", "add_circle", "add_circles", "add_rectangle", "add_arc",
    "add_spline", "add_equation_curve", "add_ellipse", "add_slot", "create_reference_plane", "create_extrusion",
    "create_cut_extrude", "create_loft", "create_shell", "create_hole", "add_fillet", "add_chamfer",
    "mirror_feature", "list_features", "list_faces", "list_edges", "list_bodies", "transform_points",
    "rebuild_model", "verify_model", "save_file", "save_part", "save_as",
    "move_copy_body", "set_equation", "list_equations",
)
COMMON_ASSEMBLY_TOOLS = (
    "create_assembly", "insert_components", "set_component_states", "insert_component",
    "add_mate", "replace_component", "set_component_state", "list_components", "check_interference", "save_assembly",
)
COMMON_DRAWING_TOOLS = (
    "create_drawing", "create_drawing_view", "create_technical_drawing", "generate_drawing_package",
    "create_section_view", "create_detail_view", "auto_dimension_view", "add_dimension",
    "arrange_dimensions", "check_drawing", "add_note", "export_pdf",
)
DRAWING_WRITE_TOOLS = frozenset(COMMON_DRAWING_TOOLS) - {"check_drawing"} | {
    "new_drawing", "add_drawing_view", "add_sheet", "insert_model_dimensions", "insert_bom_table",
    "add_gtol", "add_datum_tag", "set_sheet_scale", "update_sheet_format", "update_title_block",
    "auto_center_marks", "add_balloons", "export_dwg",
}
EXPORT_TOOLS = ("export_step", "export_pdf", "export_stl", "export_iges")
# These are routing hints. Schemas and availability always come from the installed MCP.
PLANNING_GROUPS = (
    (r"边界曲面|曲面缝合|斑马纹|连续性|写实渲染|boundary.surface|knit|zebra|\bg2\b|photoreal",
     ("create_boundary_surface", "knit_surfaces", "export_zebra_stripes", "check_surface_g2", "render_photorealistic", "list_edges")),
    (r"矩形|长方形|方板|安装板|rectangle|mounting plate", ("create_part", "create_sketch", "add_rectangle",
        "exit_sketch", "create_extrusion", "save_part", "save_file")),
    (r"草图|拉伸|挤出|sketch|extrud", ("create_part", "create_sketch", "add_line", "exit_sketch", "create_extrusion", "save_part")),
    (r"通孔|盲孔|钻孔|切除|hole|cut.extrud", ("add_circles", "add_circle", "create_cut_extrude", "create_hole")),
    (r"装配|配合|sldasm|assembly|mate", COMMON_ASSEMBLY_TOOLS),
    (r"工程图|装配图|总装图|尺寸标注|出图|三视图|剖视|详图|slddrw|drawing", COMMON_DRAWING_TOOLS),
    (r"导出|交换格式|export", EXPORT_TOOLS),
    (r"钣金|折弯|展开|sheet.metal|(?:base|edge) flange", ("create_part", "create_sketch", "add_rectangle", "exit_sketch",
        "create_base_flange", "add_edge_flange", "export_flat_pattern", "save_part")),
    (r"偏移面|基准面|reference plane|offset plane", ("create_reference_plane", "create_sketch", "list_features")),
    (r"圆角|fillet", ("add_fillet", "select_face_edges")),
    (r"倒角|chamfer", ("add_chamfer", "select_face_edges")),
    (r"旋转体|旋转凸台|revolve", ("create_part", "create_sketch", "add_line", "exit_sketch", "create_revolve", "save_part")),
    (r"阵列|pattern", ("pattern_circular", "pattern_linear", "select_feature")),
    (r"\b(?:STEP|STP)\b", ("export_step",)),
    (r"\bSTL\b", ("export_stl",)),
    (r"\bIGES\b", ("export_iges",)),
    (r"\bPDF\b", ("export_pdf",)),
)
SOLIDWORKS_REQUEST = re.compile(r"Solid\s*Works|\bSLD(?:PRT|ASM|DRW)\b|(?:三维|3\s*[D维])\s*(?:零件|模型|建模)", re.I)
RADIAL_REQUEST = re.compile(r"轮毂|法兰|圆盘|圆环|\b(?:hub|flange|disk|disc|ring)\b", re.I)

EXPLICIT_DOCUMENT_START = {"open_model", "open_models", "create_part", "create_assembly", "create_drawing", "activate_document"}
PROFILE_SKETCH_TOOLS = {"create_extruded_profile", "create_cut_profile", "create_hole_group"}
PLANE_ARGUMENTS = {
    "create_sketch": "plane",
    "create_reference_plane": "reference",
    "mirror_feature": "mirror_plane",
    **dict.fromkeys(PROFILE_SKETCH_TOOLS, "sketch.plane"),
}
SKETCH_REFERENCE_GUIDANCE = (
    '草图实体引用必须使用当前草图创建节点的实际返回值，如 {"$result":"line1#/line/id"}。'
    '约束的端点写 {"$result":"line1#/line/id.start"} 或 {"$result":"arc1#/arc/id.end"}，禁止猜测 Line_5 等编号。'
    'origin 仅用于草图约束。标注到原点可用起点与 origin 重合的构造线，标注构造线长度。'
    '局部切除和阵列种子要核对材料去除侧，保留主体包络。切除后主体丢失时从切除前重新规划。'
)

CIRCLE_INPUT_GUIDANCE = (
    "add_circle 的 input_data 必须分别填写草图局部坐标 center_x、center_y 和半径 radius（毫米），禁止用 center 数组。"
    '批量轮廓的 entities 每个圆也遵循此规则，例如 {"tool":"add_circle","params":{"center_x":12,"center_y":8,"radius":3}}。'
)
PLANE_REFERENCE_GUIDANCE = (
    SKETCH_REFERENCE_GUIDANCE +
    "create_reference_plane 返回 plane.name。本任务新建的基准面通过 "
    '{"$result":"创建基准面步骤ID#/plane/name"} 引用。'
    "create_sketch 填 plane；create_reference_plane 填 reference；mirror_feature 填 mirror_plane；"
    "create_extruded_profile、create_cut_profile、create_hole_group 填 input_data.sketch.plane。"
    '例如 {"input_data":{"sketch":{"plane":{"$result":"top_plane#/plane/name"}}}}，'
    "将 top_plane 换成实际对应的创建步骤 ID，继续填写其余必需参数。"
    "已有自定义基准面使用经核对的真实名称，标准基准面可用 Front、Top、Right。"
    "截面与已有基准面共面时，单个草图直接用 create_sketch 引用该面。"
    '批量截面可用 create_section_profiles 的 plane={"reference":"Front","offset":0} 在基准面上直接绘制。'
)
LOFT_TERMINAL_GUIDANCE = (
    "圆弧偏置轮廓直接收至全直线端截面时，SolidWorks 有时会拒绝实体放样。"
    "优先保持相邻截面的边段对应并平缓收口。设计允许时保留公差内的有限圆角并注明近似量。"
    "设计要求平端或精确尖角时，保留端面高度和原设计形状，可分段放样并单独完成收口。"
    "按当前设计提交完整任务单，在建模阶段验证实体和端面。"
)
PRINCIPAL_PLANE_ALIASES = {
    "front plane": "front", "xy": "front",
    "top plane": "top", "xz": "top",
    "right plane": "right", "yz": "right",
}
NUMBERED_PLANE = re.compile(r"(?:Plane|基准面|參考基準面|参考基准面)\s*\d+", re.IGNORECASE)
PART_SAVE_TOOLS = {"save_file", "save_part", "save_as"}
SAVE_TOOLS = PART_SAVE_TOOLS | {"save_assembly"}
CUT_TOOLS = {"create_cut_extrude", "create_cut_profile", "create_hole_group"}
GUARDED_BODY_TOOLS = CUT_TOOLS | {"move_copy_body"}
FEATURE_NAME_RESULTS = {
    "exit_sketch": "/sketch/name",
    "create_loft": "/loft/name",
    "create_extrusion": "/extrusion/name",
    "create_cut_profile": "/cut_extrude/name",
    "create_hole_group": "/cut_extrude/name",
    "create_extruded_profile": "/extrusion/name",
    "create_cut_extrude": "/cut_extrude/name",
}
COMMON_RESULT_FIELDS = {
    "create_part": "/part/name /part/units /part/template /part/material",
    "open_model": "/model/title /model/path /model/type /model/configuration",
    "open_models": "/models/*/file_path /models/*/status /models/*/title /models/*/reused /models/*/error /opened",
    "get_model_info": "/model_info/title /model_info/path /model_info/type /model_info/configuration /model_info/rebuild_status",
    "list_open_documents": "/documents/*/title /documents/*/path /documents/*/type /documents/*/is_active /count",
    "activate_document": "/data/activated /data/path /data/verified",
    "create_sketch": "/sketch/name /sketch/plane /sketch/face_point /sketch/name_on_exit",
    "exit_sketch": "/sketch/name",
    "add_line": "/line/id /line/start /line/end /line/length",
    "add_circle": "/circle/id /circle/center /circle/radius /circle/diameter",
    "add_circles": "/circles/*/id /circles/*/center /circles/*/radius",
    "add_rectangle": "/rectangle/id /rectangle/corner1 /rectangle/corner2 /rectangle/width /rectangle/height",
    "add_arc": "/arc/id /arc/kind /arc/start_point /arc/end_point /arc/center",
    "add_spline": "/spline/id /spline/control_points /spline/point_count",
    "add_equation_curve": "/curve/id /curve/x_expression /curve/y_expression /curve/z_expression /curve/range_start /curve/range_end /curve/endpoints_mm /curve/native_verified",
    "add_ellipse": "/ellipse/id /ellipse/center /ellipse/major_axis /ellipse/minor_axis /ellipse/angle",
    "add_slot": "/slot/id /slot/width /slot/area",
    "create_reference_plane": "/plane/name",
    "create_extrusion": "/model_info /extrusion/name /extrusion/sketch /extrusion/depth /extrusion/end_condition /measured_change",
    "create_cut_extrude": "/body_report /model_info /cut_extrude/name /cut_extrude/sketch_name /cut_extrude/direction_flipped /measured_change",
    "create_loft": "/loft/name /loft/profiles /loft/guide_curves",
    "create_shell": "/shell/name /shell/thickness_mm /shell/faces_removed",
    "create_hole": "/hole/name /hole/hole_count /hole/hole_type /hole/end_condition_used",
    "add_fillet": "/fillet/name /fillet/radius /fillet/edges",
    "add_chamfer": "/chamfer/name /chamfer/distance /chamfer/angle /chamfer/edges",
    "mirror_feature": "/mirror/name /mirror/mirrored /mirror/mirror_plane",
    "list_features": "/features/*/name /features/*/type /features/*/suppressed /count /assembly_tree",
    "list_faces": "/faces/*/id /faces/*/body /faces/*/type /faces/*/point_mm /faces/*/normal /count",
    "add_sketch_entities": "/steps/*/node /steps/*/result /count",
    "create_extruded_profile": "/sketch/name /extrusion/name /measured_change /model_info /steps",
    "create_cut_profile": "/sketch/name /cut_extrude/name /measured_change /model_info /body_report /steps",
    "create_hole_group": "/sketch/name /cut_extrude/name /measured_change /model_info /body_report /steps",
    "create_section_profiles": "/sections/*/plane/name /sections/*/sketch/name /sketch_names",
    "apply_fillets": "/steps/*/result/fillet/name /count",
    "list_ray_hits_batch": "/rays/*/hits /rays/*/count /count",
    "inspect_geometry": "/body_report/bodies /faces/faces /edges/edges /edges/edge_ids",
    "inspect_model_state": "/document/path /document/title /model_info/configuration /model_info/rebuild_status /model_info/sketch_active /body_report/bodies",
    "transform_points": "/points_mm/* /source /target /count /component/name /component/file_path /sketch",
    "list_edges": "/edges/*/id /edge_ids /count",
    "create_boundary_surface": "/feature_name /surface_bodies/* /created_bodies/* /solid_body_count /rebuild_warning",
    "knit_surfaces": "/feature_name /surface_bodies/* /formed_solid /solid_body_count /tolerance_mm",
    "export_zebra_stripes": "/file_path /width /height",
    "check_surface_g2": "/passed /max_gap_mm /max_angle_deg /max_curvature_per_mm /samples",
    "render_photorealistic": "/file_path /renderer /material",
    "list_bodies": "/bodies/*/name /bodies/*/component /bodies/*/body_name /bodies/*/volume_mm3 /bodies/*/bounding_box_mm /body_names_by_volume/* /count /total_volume_mm3 /coordinate_system",
    "rebuild_model": "/data/rebuilt /data/errors /data/error_count /data/warning_count",
    "verify_model": "/verdict /checks /measured",
    "save_file": "/file_path /data/source_document /data/saved_document_path",
    "save_part": "/file_path",
    "save_as": "/file_path /format /current_path /kept_original",
    "create_assembly": "/assembly/name /assembly/template",
    "insert_component": "/component/component /component/file_path /component/position",
    "insert_components": "/components/*/component /components/*/file_path /components/*/position /components/*/status /components/*/error /components_before /components_after /unmatched_components",
    "add_mate": "/mate/mate_type /mate/components /mate/component_paths /mate/entities /mate/geometry_moved /mate/moved_components",
    "replace_component": "/replace/instances/*/name /replace/instances/*/file_path /replace/replaced",
    "set_component_state": "/state/component /state/file_path /state/appearance",
    "list_components": "/components/* /instances/*/name /instances/*/file_path /assembly_path",
    "set_component_states": "/components/*/component /components/*/before /components/*/after /components/*/status /components/*/error",
    "check_interference": "/data/interference_found /data/interference_count /data/interferences /data/scope",
    "save_assembly": "/file_path /copied_files /missing_source_files",
    "create_drawing": "/drawing/name /drawing/template",
    "create_drawing_view": "/data/name /data/orientation /data/position /data/scale /data/fits_sheet",
    "auto_dimension_view": "/data/added /data/views/*/measurements /data/views/*/warnings",
    "add_drawing_view": "/data/name /data/orientation /data/position /data/scale",
    "create_section_view": "/view/name /view/label /view/parent /view/outline_mm",
    "create_detail_view": "/view/name /view/label /view/scale /view/outline_mm",
    "create_technical_drawing": "/data/views /data/model_path /data/projection /data/dimensions",
    "generate_drawing_package": "/data/views /data/dimensions /data/dimension_check /data/drawing_path /data/pdf_path /data/steps",
    **{name: "/export/file_path /export/format" for name in EXPORT_TOOLS},
}
DOCUMENT_SWITCHES = EXPLICIT_DOCUMENT_START | {
    "close_model", "execute_macro", "create_technical_drawing",
    "generate_drawing_package",
} | SAVE_TOOLS
READ_ONLY = {"list_mates", "inspect_mate", "get_component_dof", "component_clearance",
             "list_ray_hits_batch", "list_sketch_profiles", "inspect_geometry", "inspect_model_state", "list_open_documents", "list_features", "get_model_info", "get_mass_properties",
             "list_faces", "list_edges", "list_ray_hits", "list_components", "list_bodies", "list_model_dimensions", "transform_points",
             "verify_model", "check_interference", "check_drawing", "check_surface_g2", "export_zebra_stripes",
             "render_photorealistic"}
MODEL_CHECK_TOOLS = {"verify_model", "check_interference"}
INSPECTION_TOOLS = READ_ONLY | {"create_bounding_box"}
STAGE_INVENTORY = {
    "bodies": ("list_bodies", {}, ("bodies",), None),
    "features": ("list_features", {"input_data": {"max_assembly_depth": 0}}, ("features",), 70),
}
BODY_INVENTORY_TIMEOUT = 60
GEOMETRY_INSPECTION_TIMEOUT = 240
DEFAULT_EXECUTOR_TOOL_TIMEOUT = 10 * 60
TRANSPORT_ERROR = re.compile(
    r"stdio 连接失败|connection (?:closed|reset|refused|lost)|broken pipe|closedresourceerror|"
    r"endofstream|not connected|transport closed|server disconnected|rpc server is unavailable|"
    r"connection error|eai_again|econnreset|econnrefused|etimedout|"
    r"0x800706ba|0x800706be|0x80010108|-2147023170|-2147023174|-2147417848|远程过程调用失败|rpc 服务器不可用", re.I,
)


class SolidWorksOperation(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    tool: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,95}$")
    arguments: dict[str, Any] = Field(default_factory=dict, description=(
        '保存新成果时，file_path 使用 JSON 对象 {"$output":"阶段1.sldprt"}。'
        '工具使用 input_data 时，将 file_path 放入 input_data。'
    ))
    description: str = Field(default="", max_length=100)
    measurement_ids: list[str] | None = Field(default=None, max_length=200,
        description="由此特征整体形成的成品测项 ID。仅用于定位，保存后独立实测。")
    phase: str | None = Field(default=None, description="可选的界面阶段短语，同一组步骤共用，如“成形摇杆帽”。仅展示，不参与执行。")
    depends_on: list[str] | None = Field(default=None,
        description="直接前置节点 ID。省略时依赖上一节点；空列表表示无显式前置。$result 自动建立依赖。")


class SolidWorksDeliveryProgress(BaseModel):
    titles: list[str] = Field(description="完整交付顺序中的任务单标题，用于向用户说明进度。")
    current: int = Field(description="本次执行的是第几项，从 1 开始。")


class SolidWorksSequence(BaseModel):
    output_title: str = Field(min_length=1, max_length=120)
    operations: list[SolidWorksOperation] = Field(min_length=1)
    expected_document: str | None = Field(default=None, max_length=1500)
    final_verification: VerifyModelInput = Field(
        default_factory=VerifyModelInput, description="只填已明确的最终验收预期值，直接填写字段，禁止嵌套 input_data。")
    acceptance_bindings: list[SolidWorksAcceptanceBinding] = Field(default_factory=list, max_length=80, description="将已有规格规则绑定到保存副本的测量项。共享规格只填规则 ID。")
    delivery_progress: SolidWorksDeliveryProgress | None = Field(default=None, description="分阶段时填写完整任务标题及当前序号。用于通知、自动规划和执行下一阶段。")


class SolidWorksToolQuery(BaseModel):
    query: str = Field(default="", max_length=220)
    names: list[str] = Field(default_factory=list, max_length=MAX_TOOL_QUERY)
    queries: list[str] = Field(default_factory=list, max_length=6)


NATIVE_CHECKS = {
    **dict.fromkeys(BATCH_TOOLS, "SolidWorks 2026，独立后台零件模型批量操作"),
    "transform_points": "SolidWorks 2026，平面草图与零件、装配实例坐标往返转换",
    "create_boundary_surface": "SolidWorks 2026 SP0，单方向双直线及六条开放方程曲线。双向网络和边选择未验证",
    "knit_surfaces": "两张相邻平面缝合，保留共享边",
    "check_surface_g2": "共面接缝采样，非全曲面证明",
    "export_zebra_stripes": "桌面零件视图 PNG",
    "render_photorealistic": "Blender Cycles 中性材质 PNG",
}


def verification_status(name):
    if name in NATIVE_CHECKS:
        return "实机通过（限定场景）：" + NATIVE_CHECKS[name]
    return "未登记实机验证"


async def fetch_catalog(client):
    try:
        cards = await client.list_tools(timeout=30)
    except TimeoutError as exc:
        raise HTTPException(504, "读取 SolidWorks MCP 工具目录超时。") from exc
    catalog = {
        card.name: {"name": card.name, "description": card.description or "", "schema": card.input_params,
                    "verification": verification_status(card.name)}
        for card in cards
    }
    if not catalog or {"search_tools", "call_tool"} <= catalog.keys():
        raise HTTPException(503, "SolidWorks MCP 未返回完整 tools/list 目录。")
    return catalog


async def catalog_for(service):
    global _catalog, _catalog_at
    async with _catalog_lock:
        if not _catalog or monotonic() - _catalog_at >= 300:
            for delay in (0, 1, 3):
                try:
                    if delay:
                        with activity("step", "reconnect"):
                            await asyncio.sleep(delay)
                    async with service("solidworks") as client:
                        _catalog = await fetch_catalog(client)
                    break
                except Exception as exc:
                    if not is_transport_error(exc) or delay == 3:
                        raise
                _catalog_at = monotonic()
        return _catalog


def is_final_delivery_stage(plan):
    if plan.get("stageKind") == "diagnostic":
        return False
    progress = plan.get("deliveryProgress") or {}
    current, titles = progress.get("current"), progress.get("titles") or []
    return not (isinstance(current, int) and 1 <= current < len(titles))


def default_assembly_drawing(operations, catalog, request, progress=None, *, requested=None):
    """Append a native drawing package for the last assembly delivery."""
    tool = "generate_drawing_package"
    if requested is None:
        requested = solidworks_drawing_requested(request)
        if re.search(r"(?:不要|无需|不用|不需要|不必|不做|取消|跳过|不生成|不输出|暂不)[^，。\n]{0,8}(?:出图|图纸|装配图|工程图|二维图|制图)|不出图|"
                     r"(?:仅|只)(?:需要|需|要|交付|生成|输出|做|建)?(?:三维|3D|模型|建模|装配体|STEP|SLDASM)|"
                     r"\b(?:no drawings?|model only|3d only|without drawings?)\b", request, re.I):
            return operations
    if not requested or tool not in catalog or catalog[tool].get("blocked"):
        return operations
    if progress and progress["current"] < len(progress["titles"]):
        return operations
    assembly = None
    for op in operations:
        args = op["arguments"].get("input_data", op["arguments"])
        path = args.get("file_path")
        output = path.get("$output") if isinstance(path, dict) else None
        if (op["tool"] in SAVE_TOOLS and isinstance(output, str) and output.lower().endswith(".sldasm")
                and not is_intermediate_output(Path(output))):
            assembly = output
    if not assembly:
        return operations
    for op in operations:
        args = op["arguments"].get("input_data", op["arguments"])
        if op["tool"] in {tool, "create_technical_drawing", "create_drawing_view", "add_drawing_view"}:
            model = args.get("model_path", args.get("model_file"))
            if model == {"$output": assembly} or isinstance(model, dict) and "$result" in model:
                return operations
    ids = {op["id"] for op in operations}
    step = next(f"assemblyDrawing{i}" for i in range(len(ids)+1) if f"assemblyDrawing{i}" not in ids)
    return [*operations, {"id": step, "tool": tool, "arguments": {"input_data": {
        "model_path": {"$output": assembly}, "write_model_properties": False}},
        "phase": "生成装配工程图", "description": "核对安装与连接尺寸，交付装配图和 PDF"}]


def planning_tool_names(query):
    drawing_requested = solidworks_drawing_requested(query)
    if (not (SOLIDWORKS_REQUEST.search(query) or drawing_requested) or re.search(r"怎么|如何|为什么|\b(?:how|why)\b", query, re.I)
            or not re.search(r"创建|设计|实现|生成|建模|拉伸|挤出|出(?:图|一[张份套])|导出|装配(?!体|件|文件|关系|干涉|尺寸|数量)|修改|制作|画|"
                             r"另存|(?<!已)(?<!已经)(?<!已被)保存(?!的|版本)|建一|做一|"
                             r"\b(?:create|design|build|model|extrude|export|assemble|save|modify|generate)\b", query, re.I)):
        return ()
    groups = [names for pattern, names in PLANNING_GROUPS if re.search(pattern, query, re.I)]
    if drawing_requested and re.search(r"装配|总装|整机|减速器|assembly|sldasm", query, re.I):
        groups.insert(0, ("generate_drawing_package",))
    # The verified radial workflow already handles holes without the native catalog.
    radial_groups = {"add_circles", "create_extrusion"}
    if RADIAL_REQUEST.search(query):
        if all(radial_groups.intersection(names) for names in groups):
            return ()
        groups.insert(0, ("create_part", "create_sketch", "add_circle", "exit_sketch", "create_extrusion",
                          "add_circles", "create_cut_extrude", "save_part", "save_file"))
    if re.search(r"已有|现有|打开|修改|\b(?:existing|open|modify)\b", query, re.I):
        groups.insert(0, ("open_model", "get_model_info", "save_as"))
    return tuple(dict.fromkeys(name for name in [*COMMON_PART_TOOLS, *(name for group in groups for name in group)]
                               if drawing_requested or name not in DRAWING_WRITE_TOOLS))


def capability_index(catalog):
    return {name: f"[{row.get('verification', verification_status(name))}] " + row["description"].split("\n", 1)[0][:160]
            for name, row in sorted(catalog.items())}


def tool_definition(row):
    name = row["name"]
    return {
        "name": name,
        "verification": row.get("verification", verification_status(name)),
        "description": row["description"],
        "schema": row["schema"],
        **({"result_fields": COMMON_RESULT_FIELDS[name].split()} if name in COMMON_RESULT_FIELDS else {}),
        **({"feature_name_result": FEATURE_NAME_RESULTS[name]} if name in FEATURE_NAME_RESULTS else {}),
    }


def search_catalog(catalog, query="", names=None, queries=None, *, delivered=None, keyword_limit=MAX_TOOL_QUERY):
    """Return usable schemas in one call, interleaving results across search terms."""
    delivered = delivered if delivered is not None else set()
    known = {name.casefold(): name for name in catalog}
    requested = [*dict.fromkeys(name.strip() for name in names or [] if name.strip())]
    exact = [known[name.casefold()] for name in requested if name.casefold() in known]
    unknown = [name for name in requested if name.casefold() not in known]
    terms = dict.fromkeys(term.strip().casefold() for term in (query, *(queries or ())) if term.strip())
    rankings = []
    for term in terms:
        if term in known:
            exact.append(known[term])
            continue
        tokens = set(re.findall(r"[^\W_]+", term))
        aliases = {name for pattern, group in PLANNING_GROUPS if re.search(pattern, term, re.I) for name in group}
        matches = []
        for name, row in catalog.items():
            parts = set(name.casefold().split("_"))
            description = set(re.findall(r"[^\W_]+", row["description"].casefold()))
            score = (100 * (name.casefold() == term) + 12 * len(tokens & parts)
                     + 2 * len(tokens & description) + 16 * (name in aliases))
            if score:
                matches.append((-score, name))
        rankings.append([name for _, name in sorted(matches)[:MAX_TOOL_QUERY]])
    ranked = dict.fromkeys(name for depth in range(MAX_TOOL_QUERY)
                           for ranking in rankings for name in ranking[depth:depth + 1])
    candidates = dict.fromkeys([*exact, *list(ranked)[:keyword_limit]])
    fresh = [name for name in candidates if name not in delivered][:MAX_TOOL_QUERY]
    delivered.update(fresh)
    return {
        "tools": [tool_definition(catalog[name]) for name in fresh],
        "unknown": unknown,
        "already_provided": [name for name in candidates if name not in fresh and name in delivered],
        "next_step": "使用本轮已提供的 schema 整理操作，只按名称补查仍缺少的工具。"
                     if candidates else "未匹配工具。请一次给出所缺的操作关键词或明确工具名。",
    }


class AssemblyDraftDiscarded(HTTPException):
    """A failed unpublished assembly was closed without saving in the owning session."""


class SolidWorksPlanError(HTTPException):
    def __init__(self, step, tool_name, detail):
        super().__init__(422, f"步骤 {step}（{tool_name}）：{detail}")
        self.step = step
        self.tool_name = tool_name


class ResultReferenceError(HTTPException):
    def __init__(self, spec):
        super().__init__(422, f"无法定位前序结果 {spec}。")
        self.spec = spec


def _allow_unresolved_refs(validator, keyword, validate):
    def check(instance_validator, constraint, instance, schema):
        if isinstance(instance, dict) and set(instance) == {"$result"}:
            return
        if keyword in {"if", "not", "oneOf", "enum", "const", "uniqueItems"} and any(result_dependencies(instance)):
            # Substituting a reference can change the conditional branch or equality.
            if keyword == "oneOf":
                yield from validator.VALIDATORS["anyOf"](instance_validator, constraint, instance, schema)
            return
        yield from validate(instance_validator, constraint, instance, schema)
    return check


def validate_arguments(tool, arguments, *, allow_unresolved=False):
    schema = tool["schema"]
    validator = validators.validator_for(schema)
    if allow_unresolved and any(result_dependencies(arguments)):
        validator = validators.extend(validator, {
            key: _allow_unresolved_refs(validator, key, check)
            for key, check in validator.VALIDATORS.items()
        })
    errors = validator(schema).iter_errors(arguments)
    if error := next(errors, None):
        field = "/".join(str(part) for part in error.absolute_path)
        raise HTTPException(422, f"{tool['name']} {field}：{error.message[:600]}")
    inputs = arguments.get("input_data", arguments)
    if not isinstance(inputs, dict):
        return
    if tool["name"] == "create_shell":
        extras = set(inputs) - {"thickness", "faces", "outward"}
        if extras:
            raise HTTPException(422, "create_shell 不支持字段 " + "、".join(sorted(extras))
                                + "。用 faces 指定要移除的面；空列表会保留封闭外壳。")
    if tool["name"] in {"add_sketch_entities", "create_extruded_profile", "create_cut_profile"}:
        validate_circle_entities(inputs)
    if tool["name"] == "add_sketch_entities":
        validate_rounded_polygon(inputs, "rounded_polygon.vertices")
    elif tool["name"] == "create_section_profiles" and isinstance(inputs.get("sections"), list):
        for index, section in enumerate(inputs["sections"], start=1):
            if isinstance(section, dict):
                validate_circle_entities(section, f"sections[{index - 1}].")
                label = f"第 {index} 个截面"
                if isinstance(section.get("sketch_name"), str):
                    label += f"「{section['sketch_name']}」"
                validate_rounded_polygon(section, f"{label}的 rounded_polygon.vertices")


def validate_circle_entities(profile, prefix=""):
    entities = profile.get("entities")
    if not isinstance(entities, list):
        return
    for index, entity in enumerate(entities):
        if not isinstance(entity, dict) or entity.get("tool") != "add_circle":
            continue
        params = entity.get("params")
        if isinstance(params, dict) and set(params) == {"$result"}:
            continue
        if not isinstance(params, dict) or "center" in params or not {"center_x", "center_y", "radius"} <= params.keys():
            raise HTTPException(422, f"{prefix}entities[{index}].params：{CIRCLE_INPUT_GUIDANCE}")


def validate_rounded_polygon(profile, field):
    polygon = profile.get("rounded_polygon")
    vertices = polygon.get("vertices") if isinstance(polygon, dict) else None
    if not isinstance(vertices, list) or not 3 <= len(vertices) <= 64 or not all(
        isinstance(point, (list, tuple)) and len(point) == 2
        and all(isinstance(c, (int, float)) for c in point) for point in vertices
    ):
        return  # Shape is checked by the tool schema, including after result references resolve.
    # Match the SolidWorks MCP RoundedPolygon validator before any model writes.
    for index, ((x, y), (u, v)) in enumerate(zip(vertices, vertices[1:] + vertices[:1])):
        dx, dy = u - x, v - y
        next_index = (index + 1) % len(vertices)
        if math.hypot(dx, dy) < 1e-8:
            raise HTTPException(422, f"{field} 的第 {index + 1} 条边退化，请检查重复或过近的顶点。")
        for j, (a, b) in enumerate(vertices):
            if j not in (index, next_index) and dx * (b - y) - dy * (a - x) <= 1e-8:
                raise HTTPException(422, f"{field} 的第 {j + 1} 个顶点须严格位于第 {index + 1} 条边左侧。"
                                    "请保留设计尺寸和放样对应关系，提供严格凸的逆时针轮廓。凹轮廓请用 entities 明确定义。")


def output_name(value):
    if (not isinstance(value, str) or not value or len(value) > 220 or value.endswith((".", " "))
            or value.startswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
            or PureWindowsPath(value).is_reserved()):
        raise HTTPException(422, "$output 必须是有效且不含路径的文件名。")
    return value


def primary_solidworks_file(files):
    """Select the main deliverable without changing native reference paths."""
    paths = [Path(file) for file in files]
    for extension in (".sldasm", ".slddrw", ".sldprt", ".step", ".stp", ".pdf", ".stl", ".dwg", ".dxf"):
        for path in paths:
            if path.suffix.lower() == extension and not is_intermediate_output(path):
                return path
    return next((path for path in paths if not is_intermediate_output(path)), None)


def is_intermediate_output(path):
    return path.parent.name in {INTERMEDIATE_FOLDER, "过程文件"} or bool(re.search(
        r"(?:^|[ _-])checkpoint(?:$|[ _-])|检查点|保存点|部分成果", path.stem, re.I
    ))


def solidworks_output_folder(plan, category):
    folder = Path(plan["outputFolder"]) / category
    return folder / plan["outputBatch"] if plan.get("outputBatch") else folder


def solidworks_output_paths(plan):
    root = Path(plan["outputFolder"])
    paths = {name: root / name for name in plan["outputNames"]}
    if plan.get("organizeOutputs"):
        for name, path in paths.items():
            folder = INTERMEDIATE_FOLDER if is_intermediate_output(path) else output_subfolder(name)
            if folder:
                paths[name] = solidworks_output_folder(plan, folder) / name
    return paths


def convert(value, known, outputs, results=None, output_paths=None, workspace=None, *,
            strict_feature_refs=False, preserve_refs=False):
    if isinstance(value, list):
        return [convert(item, known, outputs, results, output_paths, workspace,
                        strict_feature_refs=strict_feature_refs, preserve_refs=preserve_refs) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"$output"}:
        name = output_name(value["$output"])
        outputs.add(name)
        if output_paths is not None:
            return str(output_paths[name])
        return name
    if set(value) == {"$workspace"}:
        relative = value["$workspace"]
        if not isinstance(relative, str) or PureWindowsPath(relative).drive:
            raise HTTPException(422, "$workspace 必须是工作区内的相对路径。")
        components = relative.replace("\\\\", "/").split("/")
        if not all(components) or ".." in components:
            raise HTTPException(422, "$workspace 不能引用工作区以外的路径。")
        if workspace is None:
            return relative
        root = workspace.resolve()
        source = root.joinpath(*components).resolve()
        if source == root or not source.is_relative_to(root) or not source.exists():
            raise HTTPException(404, f"工作区来源不存在：{relative}。")
        return str(source)
    if set(value) == {"$result"}:
        spec = value["$result"]
        step, separator, pointer = spec.partition("#") if isinstance(spec, str) else ("", "", "")
        if step not in known or not separator or (pointer and not pointer.startswith("/")):
            raise HTTPException(422, "$result 使用此前步骤 ID 和 JSON Pointer，例如 step#/model/path。")
        if strict_feature_refs and isinstance(known, dict) and known[step] == "list_bodies" and pointer == "/body_names":
            raise HTTPException(422, f"{step} 返回 bodies 数组，每项含 name 和 bounding_box_mm。"
                                "请用已核对的目标实体名称；单个位置已确认时可引用 "
                                f"{step}#/bodies/0/name。不要将全部实体用作移动目标。")
        if strict_feature_refs and pointer == "/feature/name" and isinstance(known, dict):
            if correct := FEATURE_NAME_RESULTS.get(known[step]):
                raise HTTPException(422, f"{known[step]} 的特征名称应引用 {step}#{correct}。")
        if results is None:
            return value if preserve_refs else None
        endpoint = re.search(r"/(?:line|arc|centerline)/id\.(start|end)$", pointer)
        if endpoint:
            pointer = pointer.rsplit(".", 1)[0]
        item = results[step]
        try:
            for component in pointer.split("/")[1:]:
                key = component.replace("~1", "/").replace("~0", "~")
                item = item[int(key)] if isinstance(item, list) and key.isdecimal() else item[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise ResultReferenceError(spec) from exc
        if endpoint:
            if not isinstance(item, str) or not item:
                raise ResultReferenceError(spec)
            return f"{item}.{endpoint[1]}"
        return item
    return {key: convert(item, known, outputs, results, output_paths, workspace,
                         strict_feature_refs=strict_feature_refs, preserve_refs=preserve_refs)
            for key, item in value.items()}


def replace_result_pointer(value, previous, updated):
    if isinstance(value, list):
        return [replace_result_pointer(item, previous, updated) for item in value]
    if isinstance(value, dict):
        if value == {"$result": previous}:
            return {"$result": updated}
        return {key: replace_result_pointer(item, previous, updated) for key, item in value.items()}
    return value


def verified_feature_reference(spec, operations, results):
    step, _, path = spec.partition("#")
    if path != "/feature/name":
        return None
    producer = next((op["tool"] for op in operations if op["id"] == step), None)
    if correct := FEATURE_NAME_RESULTS.get(producer):
        updated = step + "#" + correct
        try:
            name = convert({"$result": updated}, results, set(), results)
        except ResultReferenceError:
            return None
        if isinstance(name, str) and name.strip():
            return {"from": spec, "to": updated, "featureName": name}
    return None


def normalize_plane_arguments(name, arguments):
    if name != "create_reference_plane":
        return arguments
    original = arguments.get("input_data", arguments)
    if not isinstance(original, dict):
        return arguments
    inputs = dict(original)
    for old, new in (("plane", "reference"), ("offset_distance", "offset")):
        if old in inputs:
            if new in inputs and inputs[new] != inputs[old]:
                raise HTTPException(422, f"基准面参数 {old} 与 {new} 冲突。")
            inputs.setdefault(new, inputs.pop(old))
    if inputs.get("reference") and (inputs.get("face_id") or inputs.get("face_point") is not None):
        raise HTTPException(422, "基准面只能指定 reference、face_point 或 face_id 之一。")
    if not any(inputs.get(key) is not None and inputs[key] != "" for key in ("reference", "face_point", "face_id")):
        raise HTTPException(422, "create_reference_plane 需要 reference、face_point 或 face_id。")
    return {**arguments, "input_data": inputs} if "input_data" in arguments else inputs


def validate_plane_reference(name, arguments, created_planes):
    field = PLANE_ARGUMENTS.get(name)
    if not field:
        return
    inputs = arguments.get("input_data", arguments)
    if field == "sketch.plane":
        inputs = inputs.get("sketch") if isinstance(inputs, dict) else None
    plane = inputs.get(field.rsplit(".", 1)[-1]) if isinstance(inputs, dict) else None
    if isinstance(plane, str) and created_planes and NUMBERED_PLANE.fullmatch(plane.strip()):
        example = created_planes[-1] + "#/plane/name"
        raise HTTPException(422, f"{field} 引用了可能随语言或特征顺序变化的名称「{plane}」。"
                            f"请改用对应基准面创建步骤的返回值，例如 {{\"$result\":\"{example}\"}}。")
    if isinstance(plane, dict):
        spec = plane.get("$result")
        if isinstance(spec, str):
            step, _, pointer = spec.partition("#")
            if step in created_planes and pointer != "/plane/name":
                raise HTTPException(422, f"{field} 引用 {step} 的基准面名称时，请使用 {step}#/plane/name。")


def rounding_edge_reference(arguments, queries, *, legacy=False):
    names = arguments.get("input_data", arguments).get("edge_names")
    candidates = names if isinstance(names, list) else [names]
    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("$result"), str):
            continue
        step, _, pointer = candidate["$result"].partition("#")
        query = queries.get(step)
        if query is None:
            continue
        scope = query.get("input_data", query)
        scoped = bool(scope.get("body") or scope.get("face"))
        if pointer == "/edge_ids" and scoped and not isinstance(names, list):
            return step if legacy else None
        if isinstance(names, list) and re.fullmatch(r"/edges/[0-9]+/id", pointer):
            continue
        if (legacy and scoped and pointer in {"/edges", "/edge_ids"}
                and (not isinstance(names, list) or len(names) == 1)):
            return step
        raise HTTPException(
            422, "edge_names 必须是一维选择器字符串数组。"
            f"请选择目标边的 ID，如 [{json.dumps({'$result': step + '#/edges/0/id'})}]；"
            f"只有完整的按实体或面筛选结果全部符合设计时，才将整个字段设为 "
            f"{json.dumps({'$result': step + '#/edge_ids'})}。",
        )
    return None


def loft_spline_line_contact(geometry):
    # This check uses literal coordinates. Sketch edits and constraints may move those points.
    if any(row["tool"] not in READ_ONLY | {"add_spline", "add_line", "add_centerline"} for row in geometry):
        return None
    lines, points = [], []
    for row in geometry:
        name, arguments = row["tool"], row["arguments"]
        inputs = arguments.get("input_data", arguments)
        if name == "add_line" and not inputs.get("construction"):
            coordinates = [inputs.get(key) if inputs.get(key) is not None else inputs.get(alias)
                           for key, alias in zip(("x1", "y1", "x2", "y2"), ("start_x", "start_y", "end_x", "end_y"))]
            if all(isinstance(value, (int, float)) and math.isfinite(value) for value in coordinates):
                lines.append((row["id"], coordinates))
        if name == "add_spline" and isinstance(inputs.get("points"), list):
            for point in inputs["points"][1:-1]:
                if isinstance(point, dict) and all(isinstance(point.get(key), (int, float)) and
                                                   math.isfinite(point[key]) for key in ("x", "y")):
                    points.append((row["id"], point["x"], point["y"]))
    for line, (x1, y1, x2, y2) in lines:
        length = math.hypot(x2 - x1, y2 - y1)
        if length <= 2e-6:
            continue
        dx, dy = (x2 - x1) / length, (y2 - y1) / length
        for spline, x, y in points:
            along = (x - x1) * dx + (y - y1) * dy
            if 1e-6 < along < length - 1e-6 and abs((y - y1) * dx - (x - x1) * dy) <= 1e-6:
                return spline, line, x, y
    return None


def validate_loft_profiles(inputs, closed_sections, active_sketch, spline_defaults=(), *, batch_section_counts=None):
    if active_sketch is not None:
        raise HTTPException(422, "执行实体放样前须用 exit_sketch 退出当前草图。")
    profiles = inputs.get("profiles")
    if not isinstance(profiles, list):
        return
    selected = []
    used = set()
    profiles_to_prepare = []
    for profile in profiles:
        if isinstance(profile, str):
            key = profile.split("@", 1)[0].strip().casefold()
            candidates = [step for step, row in closed_sections.items() if row[0] == key]
            if not key or len(candidates) > 1:
                raise HTTPException(422, "放样需要不同且可唯一定位的截面草图。请用各 exit_sketch 的真实名称。")
            identity = ("step", candidates[0]) if candidates else ("name", key)
        elif isinstance(profile, dict) and isinstance(profile.get("$result"), str):
            producer, _, pointer = profile["$result"].partition("#")
            if producer in closed_sections:
                if pointer != "/sketch/name":
                    raise HTTPException(422, f"放样截面应引用 {producer}#/sketch/name。")
                if not closed_sections[producer][0]:
                    raise HTTPException(422, f"{producer} 对应的 create_sketch 须填写 sketch_name，退出后才可引用真实名称。")
            identity = ("step", producer) if producer in closed_sections else ("result", profile["$result"])
            if batch_section_counts and producer in batch_section_counts:
                match = re.fullmatch(r"/(?:sketch_names/(\d+)|sections/(\d+)/sketch/name)", pointer)
                if not match:
                    raise HTTPException(422, f"放样截面应引用 {producer}#/sketch_names/索引或 sections/索引/sketch/name。")
                index = int(match.group(1) or match.group(2))
                count = batch_section_counts[producer]
                if index >= count:
                    raise HTTPException(422, f"{producer} 只创建 {count} 个截面，索引 {index} 超出范围。")
                identity = ("batch", producer, index)
        else:
            selected.append(None)
            continue
        if identity in used:
            raise HTTPException(422, "放样的 profiles 重复引用同一草图。")
        used.add(identity)
        if identity[0] == "step":
            _, plane, geometry = closed_sections[identity[1]]
            if contact := loft_spline_line_contact(geometry):
                spline, line, x, y = contact
                raise HTTPException(422, f"放样截面 {identity[1]} 的样条 {spline} 在 ({x:g}, {y:g}) mm "
                                         f"接触轮廓直线 {line} 的内部，不能形成单一有效闭合轮廓。"
                                         "请保留已确认的外形尺寸，检查该插值点和封口线，使轮廓线段只在相邻端点连接。")
            if (spline_defaults and not inputs.get("guide_curves")
                    and all(row["tool"] in READ_ONLY | {"add_spline", "add_line", "add_centerline"} for row in geometry)
                    and any(row["tool"] == "add_line" for row in geometry)):
                profiles_to_prepare.extend(row for row in geometry if row["id"] in spline_defaults)
            selected.append(plane)
        else:
            selected.append(None)

    if any(left is not None and left == right for left, right in zip(selected, selected[1:])):
        raise HTTPException(422, "放样截面重用同一草图基准面。更改草图 XY 坐标不会产生截面间距；"
                            "请使用不同基准面，或创建实测距离非零的偏移面，并引用该步骤的 plane.name。")
    for row in profiles_to_prepare:
        args = row["arguments"]
        args.get("input_data", args).setdefault("natural_ends", True)


def edge_query_face_point(inputs):
    face = inputs.get("face")
    if not isinstance(face, str) or not face.casefold().startswith("face_mm:"):
        return None
    try:
        point = [float(part) for part in face.split(":", 1)[1].split(",")]
    except ValueError:
        point = []
    if len(point) != 3 or not all(map(math.isfinite, point)):
        raise HTTPException(422, "list_edges.face 的 face_mm: 选择器需要三个有限毫米坐标。")
    if inputs.get("body"):
        raise HTTPException(422, "list_edges 的 face 和 body 只能填写其中一项。")
    return point


def tool_input_properties(catalog, name):
    schema = catalog.get(name, {}).get("schema", {})
    input_schema = schema.get("properties", {}).get("input_data", {})
    if (ref := input_schema.get("$ref", "")).startswith("#/$defs/"):
        input_schema = schema.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {})
    return input_schema.get("properties", {})


def supports_natural_splines(catalog):
    return "natural_ends" in tool_input_properties(catalog, "add_spline")


DOCUMENT_ARGUMENTS = {"add_circles": "document", "save_file": "expected_document", "activate_document": "title_or_path"}


def document_arguments(name, arguments, *, producers=None, results=None):
    field = DOCUMENT_ARGUMENTS.get(name)
    inputs = arguments.get("input_data", arguments)
    if not field or not isinstance(inputs, dict):
        return arguments
    value = inputs.get(field)
    reference = value.get("$result") if isinstance(value, dict) else None
    if not isinstance(reference, str):
        return arguments
    producer, _, pointer = reference.partition("#")
    if producers is not None and producers.get(producer) == "activate_document" and pointer == "/data/activated":
        value = {"$result": f"{producer}#/data/path"}
    elif results is not None and pointer == "/data/path":
        data = results.get(producer, {}).get("data", {})
        if isinstance(data, dict) and data.get("verified") is True and not data.get("path") and data.get("activated"):
            value = data["activated"]
    if value == inputs.get(field):
        return arguments
    updated = {**inputs, field: value}
    return {**arguments, "input_data": updated} if "input_data" in arguments else updated


def validate_transform_frames(inputs, active_step):
    source, target = inputs.get("source"), inputs.get("target")
    if not source or not target or not inputs.get("points_mm"):
        raise HTTPException(422, "transform_points 必须提供 source、target 和非空 points_mm。")
    frames = [source, target]
    for frame in frames:
        if not isinstance(frame, dict) and frame not in ("part", "sketch", "assembly"):
            raise HTTPException(422, "坐标系仅支持 part、sketch 或 assembly。")
    if source == target:
        raise HTTPException(422, "transform_points 的源坐标系与目标坐标系必须不同。")
    sketch = inputs.get("sketch")
    if "sketch" in frames and (not sketch or isinstance(sketch, str) and not sketch.strip()):
        hint = (f'使用 {{"$result":"{active_step}#/sketch/name"}} 引用当前草图。'
                if active_step else "请引用已创建草图的实际名称。")
        raise HTTPException(422, "涉及草图坐标系时必须指定 sketch。" + hint)
    if sketch and all(isinstance(f, str) for f in frames) and "sketch" not in frames:
        raise HTTPException(422, "零件与装配坐标互转时请移除 sketch。")
    if "assembly" in frames and not inputs.get("component"):
        raise HTTPException(422, "涉及装配坐标系时必须指定 component，使用实际实例名或唯一完整路径。")


def validate_modeling_conditions(name, inputs, active_step):
    """Check known fields even when other fields are unresolved DAG references."""
    if set(inputs) == {"$result"}:
        return
    if name in PROFILE_SKETCH_TOOLS:
        feature = inputs.get("feature")
        if not isinstance(feature, dict) or feature.get("sketch_name"):
            raise HTTPException(422, "复合特征须提供 feature，草图名仅写入 sketch.sketch_name。")
        validate_modeling_conditions("create_extrusion" if name == "create_extruded_profile" else "create_cut_extrude",
                                     feature, active_step)
    if name == "transform_points":
        validate_transform_frames(inputs, active_step)
    elif name in {"create_extrusion", "create_cut_extrude"}:
        angle = inputs.get("draft_angle", 0)
        if not isinstance(angle, dict) and (not isinstance(angle, (float, int)) or not -90 < angle < 90):
            raise HTTPException(422, "draft_angle 必须大于 -90° 且小于 90°，正值向内，负值向外。")
        thickness = inputs.get("thin_thickness")
        if name == "create_extrusion" and inputs.get("thin_feature") is True and not isinstance(thickness, dict):
            if not isinstance(thickness, (int, float)) or thickness <= 0:
                raise HTTPException(422, "薄壁拉伸须提供正数 thin_thickness。")
    elif name == "create_boundary_surface":
        groups = [inputs.get(key, []) for key in ("direction_1", "direction_2")]
        if not groups[0] or (all(isinstance(g, list) for g in groups) and sum(map(len, groups)) < 2):
            raise HTTPException(422, "边界曲面需提供 direction_1，两方向合计至少两条曲线。")
        for group in groups:
            if isinstance(group, list):
                for curve in group:
                    if isinstance(curve, dict) and "$result" not in curve and bool(curve.get("sketch")) == bool(curve.get("edge_id")):
                        raise HTTPException(422, "每条边界曲线必须且只能提供 sketch 或 edge_id 之一。")
    elif name == "knit_surfaces" and isinstance(inputs.get("bodies"), list):
        names = [item.casefold() for item in inputs["bodies"] if isinstance(item, str)]
        if len(names) != len(set(names)):
            raise HTTPException(422, "缝合曲面不能重复引用同一曲面体。")
    elif name == "apply_fillets" and isinstance(inputs.get("groups"), list):
        for group in inputs["groups"]:
            if not isinstance(group, dict) or "$result" in group:
                continue
            selectors = group.get("edge_names")
            if not selectors or isinstance(selectors, list) and any(
                    isinstance(selector, str) and not selector.strip().lower().startswith(("face_mm:", "edge_mm:"))
                    for selector in selectors):
                raise HTTPException(422, "批量圆角每组须使用明确的 face_mm 或 edge_mm 坐标选择器。")


def validate_native_plan_inputs(name, inputs, definition, closed_sections, separate_revolves):
    if name == "execute_macro" and "vba_source" in inputs:
        if not re.search(r"VBA source mode: (?:restricted|full)\b", definition.get("description", ""), re.I):
            raise HTTPException(422, "当前 MCP 未声明允许执行 VBA 源码。请用原生零件、批量插入和配合工具规划。")
        source = inputs["vba_source"]
        if isinstance(source, str):
            try:
                source.encode("cp1252")
            except UnicodeEncodeError as exc:
                raise HTTPException(422, f"VBA 源码包含 Windows-1252 无法编码的字符 {source[exc.start]!r}。"
                                    "含中文名称的装配请用原生工具。") from exc
    elif name == "set_equation":
        variable, expression = inputs.get("name"), inputs.get("expression")
        if (isinstance(variable, str) and variable.strip().casefold() in {"pressureangle", "pressureangle_deg"}
                and isinstance(expression, str)
                and re.fullmatch(r"\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*deg\s*", expression, re.I)):
            raise HTTPException(422, "压力角全局变量请用 PressureAngle_deg 和纯数字，例如 20。"
                                "如需驱动角度尺寸，请使用尺寸全名并核对单位。")
    elif name == "transform_points":
        for producer in result_dependencies(inputs.get("sketch")):
            if producer in closed_sections and not any(
                row["tool"] not in READ_ONLY for row in closed_sections[producer][2]
            ):
                raise HTTPException(422, f"{producer} 退出的是空草图，可能已被 SolidWorks 丢弃。"
                                    "请在退出前转换坐标，或先绘制构造几何再引用退出后的草图。")
    elif name == "pattern_circular" and separate_revolves.intersection(result_dependencies(inputs.get("features"))):
        raise HTTPException(422, "复制不合并的独立旋转实体时，请先用 list_bodies 核对实体名称，"
                            "再用 move_copy_body 按实测轴线和轴心旋转复制。")


def validate_ellipse_sections(operations, *, completed=0):
    """Reject an unstable half-ellipse recipe before its first pending trim."""
    width = len(_ELLIPSE_TRIM_SEQUENCE)
    for start in range(len(operations) - width + 1):
        section = operations[start:start + width]
        if tuple(row["tool"] for row in section) == _ELLIPSE_TRIM_SEQUENCE and start + width > completed:
            first_pending_trim = section[max(2, completed - start)]
            nodes = "、".join(row["id"] for row in section)
            raise SolidWorksPlanError(first_pending_trim["id"], "sketch_trim",
                                      f"请整体替换 {nodes}。{ELLIPSE_SECTION_GUIDANCE}")


def validate_sketch_references(name, inputs, producers):
    if name not in {"add_sketch_constraint", "add_sketch_dimension"}:
        return
    for key in ("entity1", "entity2", "entity3"):
        value = inputs.get(key)
        if isinstance(value, str):
            if name == "add_sketch_dimension" and value.strip().casefold() == "origin":
                raise HTTPException(422, "尺寸接口不接受 origin，请将构造线起点约束至原点，再标注线长。")
            if re.fullmatch(r"(?:line|arc|circle|spline|centerline|ellipse|rectangle|polygon|slot)_\d+(?:\.(?:start|end))?", value, re.I):
                raise HTTPException(422, f"{key} 禁止猜测草图实体编号。{SKETCH_REFERENCE_GUIDANCE}")
        ref = value.get("$result") if isinstance(value, dict) else None
        if not isinstance(ref, str):
            continue
        step, _, pointer = ref.partition("#")
        direct = re.fullmatch(
            r"/(line|arc|circle|spline|centerline|ellipse|rectangle|polygon|slot|curve)/id(?:\.(start|end))?", pointer)
        if direct:
            expected = "add_equation_curve" if direct[1] == "curve" else "add_" + direct[1]
        elif re.fullmatch(r"/circles/\d+/id", pointer):
            expected = "add_circles"
        elif re.fullmatch(r"/steps/\d+/result/(line|arc|circle|spline|centerline|rectangle|ellipse)/id(?:\.(start|end))?", pointer):
            expected = "add_sketch_entities"
        else:
            raise HTTPException(422, f"{key} 需要当前草图中实体的 ID。{SKETCH_REFERENCE_GUIDANCE}")
        if producers.get(step) != expected:
            raise HTTPException(422, f"{key} 的实体类型与创建节点不一致或已跨草图。")
        if pointer.endswith((".start", ".end")) and (
                name != "add_sketch_constraint" or not re.search(r"/(line|arc|centerline)/id\.", pointer)):
            raise HTTPException(422, "端点引用仅适用于直线或圆弧的草图约束。")


def validate_sequence(operations, catalog, *, allow_legacy_planes=False, legacy_result_prefix=0,
                      prepare_loft_splines=False):
    # Execution also validates legacy plans separately before opening SolidWorks.
    validate_ellipse_sections(operations, completed=legacy_result_prefix)
    seen = {}
    edge_queries = {}
    sketch_producers = {}
    created_planes = []
    closed_sections = {}
    batch_section_counts = {}
    separate_revolves = set()
    active_sketch = None
    active_step = None
    outputs = set()
    spline_defaults = set()
    if prepare_loft_splines and supports_natural_splines(catalog):
        spline_defaults = {op["id"] for op in operations[legacy_result_prefix:] if op["tool"] == "add_spline"}
    for index, operation in enumerate(operations):
        step, name, args = operation["id"], operation["tool"], operation["arguments"]
        if step in seen or name not in catalog:
            raise SolidWorksPlanError(step, name, "步骤 ID 重复或安装的 SolidWorks MCP 未注册该工具。")
        if catalog[name].get("blocked"):
            raise SolidWorksPlanError(step, name, catalog[name]["verification"])
        try:
            args = document_arguments(name, args, producers=seen)
            operation["arguments"] = args
            args = normalize_plane_arguments(name, args)
            inputs = args.get("input_data", args)
            inputs = inputs if isinstance(inputs, dict) else {}
            face_point = edge_query_face_point(inputs) if name == "list_edges" else None
            if face_point is not None and "list_ray_hits" not in catalog:
                raise HTTPException(422, "当前 SolidWorks MCP 缺少 list_ray_hits，无法核对毫米坐标指定的面。")
            validate_plane_reference(name, args, [] if allow_legacy_planes else created_planes)
            if name in EXPLICIT_DOCUMENT_START or name in {"create_sketch", "exit_sketch", "close_model"}:
                sketch_producers.clear()
            validate_sketch_references(name, inputs, sketch_producers)
            if name.startswith("add_"):
                sketch_producers[step] = name
            if index >= legacy_result_prefix:
                validate_modeling_conditions(name, inputs, active_step)
                validate_native_plan_inputs(name, inputs, catalog[name], closed_sections, separate_revolves)
                if name == "apply_fillets":
                    groups = inputs.get("groups")
                    for group in groups if isinstance(groups, list) else ():
                        selectors = group.get("edge_names") if isinstance(group, dict) else None
                        for selector in selectors if isinstance(selectors, list) else [selectors]:
                            spec = selector.get("$result") if isinstance(selector, dict) else None
                            if isinstance(spec, str) and re.search(
                                r"#/(?:faces/|edges/)?(?:(?:faces|edges)/\d+/id|edge_ids(?:/\d+)?)$", spec,
                            ):
                                raise HTTPException(422, f"批量圆角不能直接使用拓扑 ID 引用 {spec}。"
                                                    "请用实测 face_mm 或 edge_mm，或用单步 add_fillet 引用该 ID。")
                if name in ROUNDING_REPAIR_TOOLS:
                    rounding_edge_reference(args, edge_queries)
                elif name == "create_loft":
                    validate_loft_profiles(inputs, closed_sections, active_sketch, spline_defaults,
                                           batch_section_counts=batch_section_counts)
                elif name == "list_edges":
                    face = inputs.get("face")
                    if isinstance(face, str) and face_point is None and not re.fullmatch(r"F[1-9]\d*", face):
                        raise HTTPException(422, "list_edges.face 须使用当前文档的 F 编号或 face_mm:x,y,z。")
                    if face and inputs.get("body"):
                        raise HTTPException(422, "list_edges 的 face 和 body 只能填写其中一项。")
                    if isinstance(face, dict) and isinstance(face.get("$result"), str):
                        producer, _, pointer = face["$result"].partition("#")
                        if seen.get(producer) == "list_faces" and not re.fullmatch(r"/faces/\d+/id", pointer):
                            raise HTTPException(422, f"list_edges.face 需要单个面 ID，例如 {producer}#/faces/0/id。")
            resolved = convert(args, seen, outputs, strict_feature_refs=index >= legacy_result_prefix,
                               preserve_refs=True)
            if face_point is not None:
                resolved.get("input_data", resolved)["face"] = "F1"
            validate_arguments(catalog[name], resolved, allow_unresolved=True)
        except HTTPException as exc:
            raise SolidWorksPlanError(step, name, exc.detail) from exc
        if name == "create_reference_plane":
            created_planes.append(step)
        elif name in EXPLICIT_DOCUMENT_START or name in {"close_model", "execute_macro"}:
            created_planes.clear()
            closed_sections.clear()
            batch_section_counts.clear()
            separate_revolves.clear()
            active_sketch = None
            active_step = None
        elif name == "create_sketch":
            active_step = step
            sketch_name = inputs.get("sketch_name")
            plane = inputs.get("plane")
            if inputs.get("face_point") or inputs.get("face_id"):
                plane = None
            signature = plane.strip().casefold() if isinstance(plane, str) and plane.strip() else None
            signature = PRINCIPAL_PLANE_ALIASES.get(signature, signature)
            if isinstance(plane, dict) and isinstance(plane.get("$result"), str):
                signature = plane["$result"]
            active_sketch = (sketch_name.strip().casefold() if isinstance(sketch_name, str) else None, signature, [])
        elif name == "exit_sketch" and active_sketch is not None:
            closed_sections[step] = active_sketch
            active_sketch = None
            active_step = None
        elif active_sketch is not None:
            active_sketch[2].append(operation)
        if name == "create_section_profiles" and isinstance(inputs.get("sections"), list):
            batch_section_counts[step] = len(inputs["sections"])
        seen[step] = name
        if name == "create_revolve" and inputs.get("merge_result") is False:
            separate_revolves.add(step)
        if name == "list_edges":
            edge_queries[step] = args
    if len({name.casefold() for name in outputs}) != len(outputs):
        raise HTTPException(422, "输出文件名不能仅大小写不同。")
    return sorted(outputs)


def validate_guarded_sequence(operations, *, completed=0):
    pending = operations[completed:]
    if not any(row["tool"] in GUARDED_BODY_TOOLS for row in pending):
        return
    for row in pending:
        name = row["tool"]
        if name in SAVE_TOOLS:
            args = row["arguments"]
            path = args.get("input_data", args).get("file_path")
            if path is not None and (not isinstance(path, dict) or set(path) != {"$output"}):
                raise SolidWorksPlanError(row["id"], name, "请用 $output 指定受保护任务的成果文件，避免保存到源文件。")


def measured_bodies(result):
    try:
        rows = result["bodies"]
        if not isinstance(rows, list) or result.get("truncated") or result.get("count", len(rows)) != len(rows):
            raise ValueError
        bodies = {}
        for row in rows:
            name = row["name"]
            box = row["bounding_box_mm"]
            low, high = box["min"], box["max"]
            volume = row["volume_mm3"]
            key = name.casefold()
            if (not name.strip() or key in bodies or len(low) != 3 or len(high) != 3 or volume <= 0
                    or not all(math.isfinite(value) for value in [*low, *high, volume])
                    or any(a > b for a, b in zip(low, high))):
                raise ValueError
            bodies[key] = (name, (*low, *high), volume)
        return bodies
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, "SolidWorks 未返回可唯一核对的实体名称、包络和体积。") from exc


def body_reference_arguments(arguments, previous_operations, results):
    inputs = arguments.get("input_data", arguments)
    bodies = inputs.get("bodies")
    entries = bodies if isinstance(bodies, list) else [bodies]
    queries = {row["id"]: index for index, row in enumerate(previous_operations)
               if row["tool"] in CUT_TOOLS | {"list_bodies", "inspect_geometry", "inspect_model_state"}}
    verified = {}
    normalized = []
    legacy = False
    for entry in entries:
        spec = entry.get("$result") if isinstance(entry, dict) else None
        if not isinstance(spec, str):
            normalized.append(entry)
            continue
        step, _, pointer = spec.partition("#")
        report = pointer.startswith("/body_report/")
        if report:
            pointer = pointer.removeprefix("/body_report")
        ordinal = re.fullmatch(r"/bodies/(\d+)/name", pointer)
        ranked = re.fullmatch(r"/body_names_by_volume/(\d+)", pointer)
        if step not in queries or (pointer != "/body_names" and not ordinal and not ranked):
            normalized.append(entry)
            continue
        if any(row["tool"] in DOCUMENT_SWITCHES - SAVE_TOOLS for row in previous_operations[queries[step] + 1:]):
            raise HTTPException(422, f"实体查询 {step} 来自切换前的文档，请在当前工作副本重新查询。")
        previous = results.get(step, {})
        if report:
            previous = previous.get("body_report") or {}
        measured = measured_bodies(previous)
        if ranked:
            names = previous.get("body_names_by_volume", [])
            index = int(ranked[1])
            if (not isinstance(names, list) or index >= len(names) or not isinstance(names[index], str)
                    or names[index].casefold() not in measured):
                raise HTTPException(422, f"实体引用 {spec} 无法按实测体积定位，请核对实体名称。")
            name = names[index]
            verified[name.casefold()] = measured[name.casefold()]
            normalized.append(name)
            continue
        if pointer == "/body_names":
            if len(entries) != 1 or len(measured) != 1:
                raise HTTPException(422, f"旧引用 {spec} 无法唯一确定目标；查询返回 {len(measured)} 个实体。"
                                         f"请使用 {step}#/bodies/索引/name 明确选择目标。")
            ordinal_index = 0
            legacy = True
        else:
            ordinal_index = int(ordinal[1])
        if ordinal_index >= len(previous["bodies"]):
            count = len(previous["bodies"])
            raise HTTPException(422, f"实体引用 {spec} 无法解析。上游节点 {step} 实测到 {count} 个实体。"
                                + (" 请检查缝合是否形成实体或重建闭合坯体。" if count == 0 else " 请核对目标实体的索引。"))
        name = previous["bodies"][ordinal_index]["name"]
        verified[name.casefold()] = measured[name.casefold()]
        normalized.append(name)
    if verified:
        inputs = {**inputs, "bodies": normalized}
        arguments = {**arguments, "input_data": inputs} if "input_data" in arguments else inputs
    return arguments, verified, legacy


def same_body_measurements(before, after):
    return (all(abs(x - y) <= 0.01 for x, y in zip(before[1], after[1]))
            and math.isclose(before[2], after[2], abs_tol=0.01, rel_tol=1e-8))


def guarded_targets(before, name, inputs):
    if not before:
        raise HTTPException(422, "当前文档没有可加工的实体。请先确认封口与缝合已形成实体，或从闭合截面重新建模。")
    requested = inputs.get("bodies")
    if not requested and name in CUT_TOOLS and len(before) == 1:
        requested = [next(iter(before.values()))[0]]
    if not requested:
        raise HTTPException(422, "请先读取模型实体，并用 bodies 明确指定目标实体。多实体零件不执行无范围切除。")
    targets = [target.casefold() for target in requested]
    if len(set(targets)) != len(targets) or any(target not in before for target in targets):
        raise HTTPException(422, "目标实体有重复或已不存在，请重新核对实体名称后修订任务单。")
    return targets


def verify_feature_change(operation, result, following):
    """Check measured solid changes before publishing a checkpoint or running dependents."""
    name = operation["tool"]
    change = result.get("measured_change") or {}
    body = result.get("body_verification") or {}
    if name in {"create_extrusion", "create_extruded_profile", "create_revolve", "create_loft", "create_sweep"}:
        before, after = (change.get(f"volume_{field}_mm3") for field in ("before", "after"))
        if (change.get("solid_body_count_after") == 0 or
                (isinstance(before, (int, float)) and isinstance(after, (int, float)) and after <= before)):
            raise HTTPException(409, f"实体特征未增加材料，体积 {before} → {after} mm³，请核对轮廓和拉伸方向。")
        return
    if name not in CUT_TOOLS | {"create_cut_revolve", "create_cut_sweep", "create_cut_loft"}:
        return
    # Prefer target-only measurements on multibody parts. Whole-model volume can hide loss of a target.
    before = body.get("target_volume_before_mm3", change.get("volume_before_mm3"))
    after = body.get("target_volume_after_mm3", change.get("volume_after_mm3"))
    if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in (before, after)) or before <= 0:
        return
    ratio = after / before
    sizes = [change.get(f"bounding_box_{key}_mm") or [] for key in ("before", "after")]
    target_before, target_after = (body.get("target_measurements_" + field) or [] for field in ("before", "after"))
    if len(target_before) == len(target_after) == 1:
        sizes = [[hi-lo for lo, hi in zip(row["min_mm"], row["max_mm"])]
                 for row in (target_before[0], target_after[0])]
    reduced = sum(0 <= b < 0.3*a for a, b in zip(*sizes) if isinstance(a, (int, float)) and isinstance(b, (int, float)))
    patterned = any(op["tool"] in {"pattern_linear", "pattern_circular", "mirror_feature"}
                    and operation["id"] in result_dependencies(op["arguments"]) for op in following)
    if after <= 0 or after >= before or (ratio < 0.05 and (reduced >= 2 or patterned)):
        raise HTTPException(409, f"切除后几何异常，体积 {before:g} → {after:g} mm³，剩余 {ratio:.3%}，"
                             f"包围盒 {sizes[0]} → {sizes[1]}。请从切除前核对轮廓、材料保留侧和作用实体。")


def verify_body_change(tool_name, inputs, targets, before, after):
    """Match protected bodies one-to-one and measure the change in the targets."""
    copying = tool_name == "move_copy_body" and inputs.get("as_copy", False)
    remaining = dict(after)

    protected = {key: value for key, value in before.items() if copying or key not in targets}
    for key, value in protected.items():
        if key in remaining:
            if not same_body_measurements(value, remaining.pop(key)):
                raise HTTPException(409, f"受保护实体「{value[0]}」的包络或体积变化。")
        else:
            # SolidWorks may rename bodies built by a new feature. Delay
            # geometry-only matching until all exact names have been reserved.
            continue
    for key, value in protected.items():
        if key not in after:
            candidates = [candidate for candidate, row in remaining.items() if same_body_measurements(value, row)]
            if len(candidates) != 1:
                raise HTTPException(409, f"受保护实体「{value[0]}」缺失或无法唯一匹配。")
            remaining.pop(candidates[0])
    target_volume = sum(before[key][2] for key in targets)
    remaining_volume = sum(row[2] for row in remaining.values())
    measured_after = list(remaining.values())
    if tool_name in CUT_TOOLS:
        if target_volume - remaining_volume <= 0.01:
            raise HTTPException(409, "未测得目标实体的材料减少。")
    else:
        copies = inputs.get("copies", 1) if copying else 1
        # SolidWorks can reintegrate curved faces with slight numerical drift after rotation.
        if (len(remaining) != len(targets) * copies
                or not math.isclose(remaining_volume, target_volume * copies, abs_tol=0.01, rel_tol=1e-7)):
            raise HTTPException(409, "移动或复制后的目标实体数量或体积与计划不符。")
        shift = inputs.get("translate") or (0, 0, 0)
        if any(shift) and not any(inputs.get("rotate") or ()):
            for key in targets:
                name, box, volume = before[key]
                for number in range(1, copies + 1):
                    translated = (name, tuple(value + number * shift[index % 3]
                                              for index, value in enumerate(box)), volume)
                    candidates = [candidate for candidate, row in remaining.items() if same_body_measurements(translated, row)]
                    if not candidates:
                        raise HTTPException(409, f"目标实体「{name}」未到达预定位置。")
                    remaining.pop(candidates[0])
    def snapshot(rows):
        return [{"name": name, "min_mm": list(box[:3]), "max_mm": list(box[3:]), "volume_mm3": volume}
                for name, box, volume in rows]

    return {"targets": [before[key][0] for key in targets], "protected_count": len(protected),
            "target_volume_before_mm3": target_volume, "target_volume_after_mm3": remaining_volume,
            "before_count": len(before), "after_count": len(after),
            "target_measurements_before": snapshot(before[key] for key in targets),
            "target_measurements_after": snapshot(measured_after)}


async def active_document(client, tool, **options):
    result = check_result(await tool(client, "list_open_documents", **options))
    if not isinstance(result.get("documents"), list):
        raise HTTPException(502, "无法核对 SolidWorks 活动文档。")
    active = [doc for doc in result["documents"] if doc.get("is_active")]
    if len(active) > 1:
        paths = [doc.get("path") or doc.get("title") or "未知文档" for doc in active]
        raise HTTPException(409, "SolidWorks MCP 返回多条活动文档记录，无法唯一确认：" + "、".join(paths))
    return (active[0].get("path") or active[0].get("title")) if active else None


def is_transport_error(exc):
    detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
    return (isinstance(exc, (TimeoutError, ConnectionError, EOFError))
            or isinstance(exc, HTTPException) and exc.status_code == 504
            or type(exc).__name__ in {"ClosedResourceError", "EndOfStream", "BrokenResourceError"}
            or bool(TRANSPORT_ERROR.search(str(detail))))


def check_result(result):
    if (result.get("status") in {"error", "failed"} or result.get("success") is False
            or result.get("error") or result.get("verdict") in {"fail", "failed"}):
        raise HTTPException(502, str(result.get("message") or result.get("error") or "工具检查未通过。"))
    return result


def sketch_plane_repair(step, arguments, error, features, created_planes):
    inputs = arguments.get("input_data", arguments)
    plane = inputs.get("plane")
    if (not isinstance(plane, str) or inputs.get("face_point") is not None
            or not re.search(r"Failed to select plane:.*not found in the document", str(error), re.I)):
        return None
    available = {row["name"] for row in features if isinstance(row, dict) and isinstance(row.get("name"), str)
                 and str(row.get("type")).casefold() in {"refplane", "plane", "reference plane"}
                 and not row.get("suppressed") and not row.get("component")}
    target = plane.strip().casefold()
    matches = {name for name in available if name.strip().casefold() == target}
    if not matches and NUMBERED_PLANE.fullmatch(plane.strip()):
        # A previous step may describe the same part of the model, e.g. left_wheel_plane.
        def stem(value):
            return re.sub(r"[-_](?:reference[-_])?(?:plane|sketch|profile)(?:[-_]?\d+)?$", "", value.casefold())
        def tokens(value):
            return set(re.split(r"[-_]", value.casefold())) - {"reference", "plane", "sketch", "profile"}
        key = stem(step)
        related = {name for source, name in created_planes.items() if name in available
                   and (tokens(source) == tokens(step) or stem(source) == key
                        or key.startswith(stem(source) + "_") or key.startswith(stem(source) + "-"))}
        number = re.search(r"\d+$", target).group()
        localized = {name for name in available if NUMBERED_PLANE.fullmatch(name.strip())
                     and re.search(r"\d+$", name.strip()).group() == number}
        matches = related or localized
    if len(matches) != 1 or plane in matches:
        return None
    replacement = {**inputs, "plane": next(iter(matches))}
    return {**arguments, "input_data": replacement} if "input_data" in arguments else replacement


def same_document(actual, expected):
    if actual is None or expected is None:
        return actual == expected
    actual_path, expected_path = PureWindowsPath(actual), PureWindowsPath(expected)
    if actual_path.is_absolute() or expected_path.is_absolute():
        return actual_path.is_absolute() and expected_path.is_absolute() and actual_path == expected_path
    return actual.casefold() == expected.casefold()


def review_operations(operations, *, include_bounding_box=False):
    """Project the native execution plan onto user-facing modeling actions."""
    internal = (DOCUMENT_SWITCHES - {"create_part", "create_assembly", "create_drawing", "execute_macro"}) | {
        "rebuild_model", "set_selection", "clear_selection", "exit_sketch", "set_point_marks",
    }
    return [op for op in operations if (
        (op["tool"] == "create_bounding_box" and include_bounding_box)
        or (op["tool"] not in INSPECTION_TOOLS | internal
            and not op["tool"].startswith(("list_", "get_", "measure_", "inspect_", "find_", "select_", "check_", "verify_")))
    )]


def modeling_operations(operations, *, include_bounding_box=False):
    return [op for op in review_operations(operations, include_bounding_box=include_bounding_box)
            if op["tool"] not in EXPLICIT_DOCUMENT_START | {"create_sketch"}
            and not op["tool"].startswith("export_")]


CHECKPOINT_FEATURES = {
    "create_extruded_profile", "create_cut_profile", "create_hole_group", "apply_fillets", "create_section_profiles",
    "create_extrusion", "create_cut_extrude", "create_revolve", "create_cut_revolve", "create_sweep",
    "create_cut_sweep", "create_loft", "create_hole", "add_fillet", "add_chamfer",
    "mirror_feature", "pattern_circular", "pattern_linear", "combine_bodies", "rebuild_model",
}
REPLAYABLE_PART_TOOLS = READ_ONLY | CHECKPOINT_FEATURES | GUARDED_BODY_TOOLS | {
    "create_reference_plane", "create_sketch", "exit_sketch", "add_sketch_entities", "add_line", "add_arc",
    "add_circle", "add_circles", "add_rectangle", "add_centerline", "add_ellipse",
    "add_spline", "add_equation_curve", "add_sketch_constraint", "add_sketch_dimension",
    "select_feature", "select_face_edges", "set_selection", "clear_selection", "rename_feature", "set_dimension",
}
REPAIR_FIELDS = {
    "create_reference_plane": {"reference", "axis", "face_point", "face_id"},
    "create_sketch": {"plane", "face_point", "face_id"},
    "create_extrusion": {"sketch_name"},
    "create_cut_extrude": {"sketch_name"},
    "create_loft": {"profiles", "guide_curves"},
    "add_fillet": {"edge_names"},
    "add_chamfer": {"edge_names"},
}
ROUNDING_REPAIR_TOOLS = {"add_fillet", "add_chamfer"}
ALL_EDGE_INTENT = re.compile(
    r"(?:主体|零件|实体|模型)(?:的)?(?:所有|全部)(?:锐|尖)?边|"
    r"\ball (?:sharp )?edges (?:of|on) (?:the )?(?:entire )?(?:body|part)\b", re.I,
)
EMPTY_ROUNDING_TARGET = re.compile(r"No edges selected|reported success but no fillet feature was added", re.I)
PICK_DISTANCE_ERROR = re.compile(
    r"No (face|edge) passes through \(([^)]+)\) mm; the nearest is ([\d.eE+-]+) mm away", re.I,
)
def revise_pending_operations(operations, index, edits, catalog, output_names, *, graph=None, geometry_guard=False):
    """Validate a replacement batch while preserving completed nodes and promised outputs."""
    pending = {row["id"]: row for row in operations[index:]}
    replacements = {}
    inserted_ids = {row["id"] for row in operations}
    for edit in edits:
        previous = pending.get(edit["node"])
        if not previous or edit["node"] in replacements:
            raise HTTPException(422, "修订只能指定当前及后续的不同节点。")
        changes = edit.get("operation") or {}
        additions = edit.get("insert_before") or []
        if not (changes or additions) or not changes.keys() <= {"tool", "arguments"}:
            raise HTTPException(422, "修订只接受工具名和完整参数。")
        inserted = []
        for operation in additions:
            new = SolidWorksOperation.model_validate(operation).model_dump(exclude_none=True)
            if new["id"] in inserted_ids:
                raise HTTPException(422, f"新增修复节点的 ID 已存在：{new['id']}。")
            if new["tool"] not in REPLAYABLE_PART_TOOLS or new["tool"] in DOCUMENT_SWITCHES:
                raise HTTPException(422, f"新增修复节点 {new['id']} 的工具 {new['tool']} 不在允许的模型内操作范围。")
            if new["tool"] in GUARDED_BODY_TOOLS and not geometry_guard:
                raise HTTPException(422, "当前任务未启用实体范围校验，不能新增此操作。")
            inserted_ids.add(new["id"])
            inserted.append(new)
        if inserted and previous["tool"] in EXPLICIT_DOCUMENT_START:
            raise HTTPException(422, "在任务目标文档打开前不能插入模型修复操作。")
        proposed = SolidWorksOperation.model_validate({**previous, **changes}).model_dump(exclude_none=True)
        if proposed["id"] != previous["id"] or proposed.get("depends_on") != previous.get("depends_on"):
            raise HTTPException(422, "修订必须保留节点 ID 和已声明的依赖。")
        if proposed["tool"] != previous["tool"] and proposed["tool"] not in REPLAYABLE_PART_TOOLS:
            raise HTTPException(422, "修订只能替换为可校验的建模或只读工具。")
        if proposed["tool"] in GUARDED_BODY_TOOLS and previous["tool"] not in GUARDED_BODY_TOOLS:
            raise HTTPException(422, "修订不能把原节点改为未经规划的实体范围写入操作。")
        if previous["tool"] in DOCUMENT_SWITCHES and (proposed["tool"] != previous["tool"]
                or proposed["arguments"] != previous["arguments"]):
            raise HTTPException(422, "修订不能更改文档切换或保存目标。")
        if not inserted and proposed == previous:
            raise HTTPException(422, f"{edit['node']} 的工具和参数没有变化。")
        replacements[edit["node"]] = [*inserted, proposed]
    if operations[index]["id"] not in replacements:
        raise HTTPException(422, "请同时修订当前失败节点。")
    updated = [entry for row in operations for entry in replacements.get(row["id"], [row])]
    declared = validate_sequence(updated, catalog, allow_legacy_planes=True, legacy_result_prefix=index)
    if set(declared) != set(output_names):
        raise HTTPException(422, "修订不能更改任务声明的交付文件。")
    validate_guarded_sequence(updated, completed=index)
    repair_task_graph(graph or {}, operations, updated)
    return updated


def repair_task_graph(graph, original, updated):
    original_ids = {row["id"] for row in original}
    seen = set()
    result = {}
    previous = None
    for row in updated:
        step = row["id"]
        parents = list(dict.fromkeys([
            *graph.get(step, ()), *(row.get("depends_on") or ()), *result_dependencies(row["arguments"]),
            *([previous] if previous and (step not in original_ids or previous not in original_ids) else []),
        ]))
        if not set(parents) <= seen:
            raise HTTPException(422, f"修订节点 {step} 的依赖必须已执行或位于该节点之前。")
        result[step] = parents
        seen.add(step)
        previous = step
    return result


def apply_pending_operations(plan, index, updated, on_node, reason):
    old = {row["id"]: row for row in plan["operations"]}
    changes = {row["id"]: row for row in updated if old.get(row["id"]) != row}
    anchor = plan["operations"][index]["id"]
    plan["taskGraph"] = repair_task_graph(plan.get("taskGraph") or {}, plan["operations"], updated)
    plan["operations"][:] = updated
    if on_node:
        on_node(anchor, "replanned", {
            "reason": reason, "changes": changes, "taskGraph": plan["taskGraph"], "operations": updated,
        })


class UnconfirmedModelWrite(HTTPException):
    pass


def loft_spline_sections(operations):
    """Find generated spline/line sections that can be replayed without external writes."""
    section_tools = READ_ONLY | {"create_reference_plane", "create_sketch", "exit_sketch",
                                 "add_line", "add_spline", "add_circle", "add_circles",
                                 "add_arc", "add_ellipse", "add_rectangle", "add_centerline"}
    closed = {}
    start = None
    candidates = {}
    for index, row in enumerate(operations):
        name = row["tool"]
        args = row["arguments"]
        inputs = args.get("input_data", args)
        inputs = inputs if isinstance(inputs, dict) else {}
        if name in DOCUMENT_SWITCHES:
            closed.clear()
            start = None
        elif name == "create_sketch":
            start = index
        elif name == "exit_sketch" and start is not None:
            sketch = operations[start]["arguments"]
            title = sketch.get("input_data", sketch).get("sketch_name")
            geometry = operations[start + 1:index]
            splines = [step for step in geometry if step["tool"] == "add_spline"]
            if (isinstance(title, str) and title and splines
                    and any(step["tool"] == "add_line" for step in geometry)
                    and all(step["tool"] in {"add_spline", "add_line"} for step in geometry)
                    and not loft_spline_line_contact(geometry)):
                closed[row["id"]] = (start, title, splines)
            start = None
        elif (name == "create_loft" and start is None and not inputs.get("guide_curves")
              and isinstance(inputs.get("profiles"), list)):
            for profile in inputs["profiles"]:
                if isinstance(profile, str):
                    matching = [key for key, (_, title, _) in closed.items() if title.casefold() == profile.casefold()]
                    source = matching[0] if len(matching) == 1 else None
                elif isinstance(profile, dict):
                    producer, _, pointer = str(profile.get("$result", "")).partition("#")
                    source = producer if pointer == "/sketch/name" else None
                else:
                    continue
                if source not in closed:
                    continue
                begin, _, splines = closed[source]
                if (any("natural_ends" in step["arguments"].get("input_data", step["arguments"]) for step in splines)
                        or any(step["tool"] not in section_tools
                               for step in operations[begin:index])):
                    continue
                candidates.setdefault(row["id"], {})[source] = (begin, splines)
    return candidates


def loft_spline_rejection(detail, candidates, anchors, results):
    found = re.search(r"Loft profile '(.*?)' failed the SolidWorks sketch check \([123]\):", str(detail))
    if not found:
        return None
    matched = [(begin, splines) for exit_id, (begin, splines) in candidates.items()
               if (results.get(exit_id, {}).get("sketch") or {}).get("name") == found[1] and begin in anchors]
    if len(matched) != 1:
        return None
    begin, splines = matched[0]
    return anchors[begin], splines


def reuse_principal_plane(operation, arguments, remaining, results):
    """A zero offset or rotation around a plane's normal leaves that plane unchanged."""
    inputs = arguments.get("input_data", arguments)
    reference = inputs.get("reference")
    ref = reference.strip().casefold() if isinstance(reference, str) else ""
    ref = ref.removesuffix(" plane")
    normal = {"front": "z", "top": "y", "right": "x"}.get(ref)
    if not normal or inputs.get("offset") or inputs.get("flip") or inputs.get("face_point") is not None or inputs.get("face_id"):
        return None
    if inputs.get("angle") and not any(
        isinstance(result.get("axis"), dict)
        and result["axis"].get("name") == inputs.get("axis")
        and result["axis"].get("reference") == normal
        for result in results.values()
    ):
        return None
    ref_id = operation["id"] + "#/plane/name"
    # Only substitute for sketch inputs, which explicitly accept the principal aliases.
    prefix = json.dumps(operation["id"] + "#")[:-1]
    used = False
    for row in remaining:
        uses = json.dumps(row["arguments"]).count(prefix)
        if uses and (uses != 1 or row["tool"] != "create_sketch" or
                     row["arguments"].get("input_data", row["arguments"]).get("plane") != {"$result": ref_id}):
            return None
        used |= bool(uses)
    return ref.capitalize() if used else None


def apply_repair_proposal(context, proposal):
    changes = proposal.get("changes")
    reason = proposal.get("reason", "").strip()
    if reference := context.get("verifiedResultReference"):
        accepted = {"from": reference["from"], "to": reference["to"]}
        if not reason or changes != {"result_reference": accepted}:
            return None
        revised = replace_result_pointer(context["arguments"], accepted["from"], accepted["to"])
        if revised == context["arguments"]:
            return None
        return {"sourceArguments": revised, "reason": reason, "resultReference": accepted}
    if not isinstance(changes, dict) or not changes or not reason or set(changes) - REPAIR_FIELDS[context["tool"]]:
        return None
    previous = context["arguments"]
    inputs = previous.get("input_data", previous)
    if context["tool"] == "create_loft" and any(
        not isinstance(value, list) or not all(isinstance(item, str) for item in value)
        or sorted(value) != sorted(inputs.get(key) or ())
        for key, value in changes.items()
    ):
        return None
    if "sketch_name" in changes:
        verified = context.get("verifiedSketch")
        if not verified or changes["sketch_name"] not in (None, verified):
            return None
    if "edge_names" in changes and (
            not context.get("verifiedEdgeNames") or changes["edge_names"] != context["verifiedEdgeNames"]):
        return None
    revised = {**inputs, **changes}
    updated = {**previous, "input_data": revised} if "input_data" in previous else revised
    if updated == previous or any(key in json.dumps(changes) for key in ('"$result"', '"$workspace"', '"$output"')):
        return None
    validate_arguments(context["definition"], updated)
    return {"arguments": updated, "reason": reason}


GUIDE_COORDINATES = {
    "add_line": {"x1", "y1", "x2", "y2"},
    "add_arc": {"center_x", "center_y", "start_x", "start_y", "end_x", "end_y", "through_x", "through_y"},
    "add_spline": {"points"},
}


def loft_guide_operations(operations, loft_index):
    """Locate sketches made in this plan and explicitly referenced as guides."""
    loft = operations[loft_index]["arguments"]
    guides = loft.get("input_data", loft).get("guide_curves") or []
    if not isinstance(guides, list):
        return {}
    references = {guide["$result"].partition("#")[0] for guide in guides
                  if isinstance(guide, dict) and isinstance(guide.get("$result"), str)}
    names = {guide for guide in guides if isinstance(guide, str)}
    sketches = {}
    start = None
    for index, row in enumerate(operations[:loft_index]):
        if row["tool"] == "create_sketch":
            start = index
        elif row["tool"] == "exit_sketch" and start is not None:
            sketch = operations[start]["arguments"]
            name = sketch.get("input_data", sketch).get("sketch_name")
            if row["id"] in references or isinstance(name, str) and name in names:
                for segment in operations[start + 1:index]:
                    if segment["tool"] in GUIDE_COORDINATES:
                        sketches[segment["id"]] = (start, segment)
            start = None
    return sketches


def apply_guide_repair(context, proposal):
    changes = proposal.get("node_changes")
    if proposal.get("changes") or not isinstance(changes, dict) or not changes:
        return None
    reason = proposal.get("reason", "").strip()
    revisions = {}
    if not reason:
        return None
    for step, edit in changes.items():
        row = context.get("editableGuideNodes", {}).get(step)
        if not row or not isinstance(edit, dict) or not edit or set(edit) - GUIDE_COORDINATES[row["tool"]]:
            return None
        previous = row["arguments"]
        inputs = previous.get("input_data", previous)
        if set(edit) - inputs.keys() or '"' + '$' in json.dumps(edit):
            return None
        updated = {**inputs, **edit}
        arguments = {**previous, "input_data": updated} if "input_data" in previous else updated
        validate_arguments(row["definition"], arguments)
        if arguments != previous:
            revisions[step] = {"sourceArguments": arguments, "reason": reason}
    return revisions or None


def rectangle_profile_repair(operations, extrusion_index, saved_count):
    """Trim a simple intersecting rectangle sketch to its exact single outer boundary."""
    if extrusion_index < 4:
        return None
    profile = operations[extrusion_index]["arguments"].get("input_data", {})
    if not profile.get("sketch_name") or operations[extrusion_index - 1]["tool"] != "exit_sketch":
        return None
    start = extrusion_index - 2
    while start >= 0 and operations[start]["tool"] == "add_rectangle":
        start -= 1
    if start < saved_count or not 2 <= extrusion_index - start - 2 <= 12:
        return None
    sketch = operations[start]
    if sketch["tool"] != "create_sketch" or sketch["arguments"].get("input_data", {}).get("sketch_name") != profile["sketch_name"]:
        return None
    rows = operations[start + 1:extrusion_index - 1]
    ids = [row["id"] for row in rows]
    if any(f'"{step}#' in json.dumps(row["arguments"])
           for step in ids for row in operations[extrusion_index:]):
        return None
    rectangles = []
    for row in rows:
        coords = row["arguments"].get("input_data", {})
        if set(coords) != {"x1", "x2", "y1", "y2"} or any(
            type(value) not in (int, float) or not math.isfinite(value) for value in coords.values()
        ):
            return None
        x1, x2 = sorted((coords["x1"], coords["x2"]))
        y1, y2 = sorted((coords["y1"], coords["y2"]))
        if x1 == x2 or y1 == y2:
            return None
        rectangles.append((x1, y1, x2, y2))
    xs = sorted({x for x1, _, x2, _ in rectangles for x in (x1, x2)})
    ys = sorted({y for _, y1, _, y2 in rectangles for y in (y1, y2)})
    cells = {(i, j) for i in range(len(xs) - 1) for j in range(len(ys) - 1)
             if any(x1 <= xs[i] < xs[i + 1] <= x2 and y1 <= ys[j] < ys[j + 1] <= y2
                    for x1, y1, x2, y2 in rectangles)}
    edges = {}
    for i, j in cells:
        a, b, c, d = (xs[i], ys[j]), (xs[i + 1], ys[j]), (xs[i + 1], ys[j + 1]), (xs[i], ys[j + 1])
        for neighbor, left, right in [((i, j - 1), a, b), ((i + 1, j), b, c),
                                       ((i, j + 1), c, d), ((i - 1, j), d, a)]:
            if neighbor not in cells:
                if left in edges:
                    return None
                edges[left] = right
    if not edges:
        return None
    first = min(edges)
    point, path = first, []
    while point in edges:
        path.append(point)
        point = edges.pop(point)
    if point != first or edges:
        return None
    corners = [p for k, p in enumerate(path)
               if not any(path[k - 1][axis] == p[axis] == path[(k + 1) % len(path)][axis] for axis in (0, 1))]
    if len(corners) < 4:
        return None
    lines = [{"input_data": {"x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1]}}
             for a, b in zip(corners, corners[1:] + corners[:1])]
    return {ids[0]: {"lines": lines, "reason": "已将互相重叠的矩形修剪为单一闭合外轮廓，保持原轮廓的并集。"},
            **{step: {"replacedBy": ids[0]} for step in ids[1:]}}


def concentric_profile_repair(operations, index, saved_count):
    """Separate a concentric annulus and disk without changing their dimensions."""
    if index < 5 or saved_count > index - 5:
        return None
    sketch, *circles, exit_sketch, extrusion = operations[index - 5:index + 1]
    inputs = extrusion["arguments"].get("input_data", {})
    sketch_input = sketch["arguments"].get("input_data", {})
    if (sketch["tool"] != "create_sketch" or exit_sketch["tool"] != "exit_sketch"
            or not inputs.get("sketch_name") or inputs["sketch_name"] != sketch_input.get("sketch_name")
            or inputs.get("merge_result") is not False
            or set(inputs) - {"sketch_name", "depth", "both_directions", "merge_result", "reverse_direction"}):
        return None
    args = [row["arguments"].get("input_data", {}) for row in circles]
    if any(row["tool"] != "add_circle" or set(value) != {"center_x", "center_y", "radius"}
           or any(type(x) not in (int, float) or not math.isfinite(x) for x in value.values())
           for row, value in zip(circles, args)):
        return None
    if len({(value["center_x"], value["center_y"]) for value in args}) != 1:
        return None
    radii = sorted(value["radius"] for value in args)
    if not 0 < radii[0] < radii[1] < radii[2]:
        return None
    smallest = next(row for row, value in zip(circles, args) if value["radius"] == radii[0])
    affected = (sketch["id"], smallest["id"], exit_sketch["id"], extrusion["id"])
    if any(f'"{step}#' in json.dumps(row["arguments"]) for step in affected for row in operations[index + 1:]):
        return None
    return {
        smallest["id"]: {"replacedBy": extrusion["id"]},
        extrusion["id"]: {
            "island": smallest["arguments"], "islandSketch": sketch["arguments"],
            "reason": "已将同心圆构成的外环和中心圆盘拆成独立拉伸，保留原半径和厚度。",
        },
    }


def verified_closed_sketch(operations, results, arguments):
    active_name = None
    requested = arguments.get("input_data", arguments).get("sketch_name")
    for row in reversed(operations):
        if row["tool"] == "exit_sketch" and active_name is None:
            active_name = (results.get(row["id"], {}).get("sketch") or {}).get("name")
        if row["tool"] == "create_sketch" and active_name:
            wanted = row["arguments"].get("input_data", row["arguments"]).get("sketch_name")
            return active_name if requested in (None, wanted, active_name) else None
        if row["tool"] in CHECKPOINT_FEATURES or row["tool"] in DOCUMENT_SWITCHES:
            break
    return None


def split_independent_extrusion_profiles(operations, index, completed):
    """Keep independent bosses' profile geometry and depth when sketch contours cross."""
    if index < 5 or operations[index - 1]["tool"] != "exit_sketch":
        return None
    extrusion = operations[index]
    inputs = extrusion["arguments"].get("input_data", {})
    end = operations[index - 1]
    start = index - 2
    while start >= completed and operations[start]["tool"] in {"add_circle", "add_spline"}:
        start -= 1
    if start < completed:
        return None
    sketch = operations[start]
    sketch_inputs = sketch["arguments"].get("input_data", {})
    sketch_name = sketch_inputs.get("sketch_name")
    sketch_ref = inputs.get("sketch_name")
    if (sketch["tool"] != "create_sketch" or not sketch_name or set(sketch_inputs) != {"sketch_name", "plane"}
            or sketch_ref not in (sketch_name, {"$result": f"{end['id']}#/sketch/name"})
            or inputs.get("merge_result") is not False or inputs.get("end_condition", "Blind") != "Blind"
            or set(inputs) - {"sketch_name", "depth", "merge_result", "reverse_direction", "end_condition"}):
        return None
    entities = operations[start + 1:index - 1]
    circles = [row["arguments"].get("input_data", {}) for row in entities if row["tool"] == "add_circle"]
    splines = [row for row in entities if row["tool"] == "add_spline"]
    if not circles or not splines or len(entities) > 32:
        return None
    centers = []
    for circle in circles:
        if set(circle) != {"center_x", "center_y", "radius"} or not all(
                type(value) in (int, float) and math.isfinite(value) for value in circle.values()):
            return None
        x, y, radius = circle["center_x"], circle["center_y"], circle["radius"]
        if radius <= 0 or any(math.hypot(x - cx, y - cy) <= radius + r + 1e-6 for cx, cy, r in centers):
            return None
        centers.append((x, y, radius))
    if any(row["arguments"].get("input_data", {}).get("closed") is not True for row in splines):
        return None
    affected = {row["id"] for row in operations[start:index + 1]}
    if any(affected.intersection(result_dependencies(row["arguments"])) or sketch_name in json.dumps(
            row["arguments"], ensure_ascii=False) for row in operations[index + 1:]):
        return None
    return sketch, splines


def prefix_digest(operations):
    text = json.dumps(operations, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resume_manifest(artifact):
    pointer = artifact.with_suffix(".resume") / "latest.json"
    if pointer.is_file():
        return json.loads(pointer.read_text(encoding="utf-8"))
    return None


def read_resume(reference, operations):
    record = Path(reference["record"])
    if not record.is_file() or digest(record) != reference["digest"]:
        raise HTTPException(409, "中途保存记录不存在或已变化。")
    state = json.loads(record.read_text(encoding="utf-8"))
    count = state["completed"]
    if (not 0 < count <= len(operations)
            or state["prefix"] != prefix_digest(operations[:count])
            or set(state["results"]) != {op["id"] for op in operations[:count]}):
        raise HTTPException(409, "任务步骤与中途保存记录不匹配。")
    model = Path(state["model"]["path"])
    if not model.is_file() or digest(model) != state["model"]["digest"]:
        raise HTTPException(409, "中途保存模型不存在或已变化。")
    return state


def resume_info(plan, artifact):
    reference = resume_manifest(artifact) or plan.get("resumeCheckpoint")
    if reference:
        state = read_resume(reference, plan["operations"])
        return {**reference, "completed": state["completed"], "lastStep": state["lastStep"]}
    return None


def saves_to_declared_output(operation, output_names):
    arguments = operation["arguments"]
    path = arguments.get("input_data", arguments).get("file_path")
    return isinstance(path, dict) and set(path) == {"$output"} and path["$output"] in output_names


def unique_native_output_paths(outputs, documents):
    """Reserve distinct native document titles without touching any open file."""
    titles = {PureWindowsPath(doc.get("path") or doc.get("title") or "").stem.casefold()
              for doc in documents}
    names = {path.name.casefold() for path in outputs.values()}
    resolved = {}
    for key, path in outputs.items():
        if path.suffix.casefold() not in {".sldprt", ".sldasm", ".slddrw"}:
            resolved[key] = path
            continue
        candidate = path
        while candidate.stem.casefold() in titles or candidate != path and (
                candidate.name.casefold() in names or candidate.exists() or candidate.is_symlink()):
            candidate = path.with_name(f"{path.stem[:185]}_{uuid4().hex[:8]}{path.suffix}")
        titles.add(candidate.stem.casefold())
        resolved[key] = candidate
    return resolved


async def save_partial_progress(artifact, operations, completed, results, planes, repairs, invoke, inspect_document, expected):
    directory = artifact.with_suffix(".resume")
    directory.mkdir(parents=True, exist_ok=True)
    stem = uuid4().hex
    model = directory / f"{stem}.sldprt"
    if not same_document(await inspect_document(), expected):
        raise HTTPException(409, "活动文档已切换，无法中途保存。")
    try:
        await invoke("save_as", {"input_data": {"file_path": str(model), "as_copy": True}}, document_expected=expected)
    except HTTPException as exc:
        if ("No copy was written at" not in str(exc.detail) or is_transport_error(exc)
                or not same_document(await inspect_document(), expected)):
            raise
        repairs.append({"step": operations[completed - 1]["id"],
                        "summary": f"未生成临时快照，已核对活动文档并保留上一次有效快照。{exc.detail}"})
        return False
    if not same_document(await inspect_document(), expected):
        raise HTTPException(409, "中途保存时活动文档发生变化。")
    if not model.is_file() or not model.stat().st_size:
        raise HTTPException(502, "SolidWorks 未写出可恢复的中途模型。")
    state = {"completed": completed, "lastStep": operations[completed - 1]["id"],
             "prefix": prefix_digest(operations[:completed]), "results": results,
             "createdPlanes": planes, "repairs": repairs, "model": {"path": str(model), "digest": digest(model)}}
    record = directory / f"{stem}.json"
    record.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    reference = {"record": str(record), "digest": digest(record)}
    pending = directory / "latest.pending"
    pending.write_text(json.dumps(reference), encoding="utf-8")
    pending.replace(directory / "latest.json")
    return True


def intersecting_sketch_contours(operations):
    """Find a definite circle/line crossing in the latest simple sketch."""
    start = next((i for i in range(len(operations) - 1, -1, -1)
                  if operations[i]["tool"] == "create_sketch"), len(operations))
    circles, lines = [], []
    for op in operations[start:]:
        args = op["arguments"].get("input_data", op["arguments"])
        keys = {"add_circle": ("center_x", "center_y", "radius"), "add_line": ("x1", "y1", "x2", "y2")}
        fields = keys.get(op["tool"])
        if not fields or not isinstance(args, dict) or not all(isinstance(args.get(key), (int, float)) for key in fields):
            continue
        (circles if op["tool"] == "add_circle" else lines).append(tuple(args[key] for key in fields))
    for cx, cy, radius in circles:
        for x1, y1, x2, y2 in lines:
            dx, dy = x2 - x1, y2 - y1
            if not (length_squared := dx * dx + dy * dy):
                continue
            t = min(1, max(0, ((cx - x1) * dx + (cy - y1) * dy) / length_squared))
            near = math.hypot(cx - x1 - t * dx, cy - y1 - t * dy)
            far = max(math.hypot(cx - x1, cy - y1), math.hypot(cx - x2, cy - y2))
            if near < radius - 1e-6 and far > radius + 1e-6:
                return True
    return False


def verify_saved_files(files, *, phase=None):
    """Compare against the original receipts, including when a save reports success."""
    for item in files:
        path = Path(item["path"])
        if path.is_symlink() or not path.is_file() or digest(path) != item["digest"]:
            where = f"{phase}，" if phase else ""
            raise HTTPException(409, f"{where}已保存的 SolidWorks 文件发生变化：{path.name}。")


def verified_checkpoint_path(checkpoint):
    source = Path(checkpoint["path"])
    if not source.is_file() or digest(source) != checkpoint["digest"]:
        raise HTTPException(409, "阶段模型已变化或找不到，请核对已保存的成果。")
    return source


@asynccontextmanager
async def checkpoint_copy(checkpoint, folder, client, tool, *, cleanup_options=None, opened=None,
                          current_client=None, close_detached=False, read_only=False):
    source = verified_checkpoint_path(checkpoint)
    folder.mkdir(parents=True, exist_ok=True)
    with ExitStack() as copies:
        # Keep the assembly's relative component search root and use a distinct document title.
        if source.suffix.casefold() == ".sldasm":
            with NamedTemporaryFile(dir=source.parent, prefix="~acceptance-", suffix=".sldasm", delete=False) as file:
                copy = Path(file.name)
            copies.callback(copy.unlink, missing_ok=True)
        else:
            directory = copies.enter_context(TemporaryDirectory(
                prefix="solidworks-stage-", dir=folder, ignore_cleanup_errors=True))
            copy = Path(directory) / f"checkpoint-{uuid4().hex[:16]}{source.suffix.lower()}"
        shutil.copyfile(source, copy)
        if digest(copy) != checkpoint["digest"]:
            raise HTTPException(409, "阶段模型在复制时发生变化。")
        options = cleanup_options or {}
        try:
            try:
                inputs = {"file_path": str(copy)}
                if read_only:
                    inputs["read_only"] = True
                result = check_result(await tool(client, "open_model", wait_seconds=180, input_data=inputs))
                if not same_document(await active_document(client, tool, **options), str(copy)):
                    raise HTTPException(409, "SolidWorks 没有激活阶段模型副本。")
                if opened is not None:
                    opened.update(result)
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"无法打开阶段模型「{source.name}」的独立副本。{exc.detail}") from exc
            yield copy
        finally:
            try:
                if current_client is not None:
                    client = current_client()
                active = await active_document(client, tool, **options)
                if same_document(active, str(copy)):
                    await tool(client, "close_model", input_data={"save": False}, **options)
                elif close_detached:
                    documents = await tool(client, "list_open_documents", **options)
                    if any(same_document(row.get("path"), str(copy)) for row in documents.get("documents", [])):
                        try:
                            check_result(await tool(client, "activate_document", input_data={"title_or_path": str(copy)}, **options))
                            if same_document(await active_document(client, tool, **options), str(copy)):
                                await tool(client, "close_model", input_data={"save": False}, **options)
                        finally:
                            if active:
                                await tool(client, "activate_document", input_data={"title_or_path": active}, **options)
            except Exception:
                pass


def inventory_path(checkpoint, folder, section):
    identity = [str(Path(checkpoint["path"]).resolve()), checkpoint["digest"]]
    if checkpoint.get("dependencies"):
        identity.append(checkpoint["dependencies"])
    if isinstance(section, tuple):
        section, feature = section
        if feature is not None:
            identity.append({"feature": feature.casefold()})
    key = hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()
    return folder / "stage-inventory-v1" / f"{key}.{section}.json"


def load_inventory(checkpoint, folder, section):
    try:
        value, count = json.loads(inventory_path(checkpoint, folder, section).read_text(encoding="utf-8"))
        expected = dict if section in ("geometry", ("geometry", None)) else list
        if isinstance(value, expected) and isinstance(count, int) and count >= len(value):
            return value, count
    except (OSError, ValueError, TypeError):
        pass
    return None


def save_inventory(checkpoint, folder, section, reading):
    try:
        target = inventory_path(checkpoint, folder, section)
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_suffix(f".{uuid4().hex}.pending")
        try:
            pending.write_text(json.dumps(reading, ensure_ascii=False), encoding="utf-8")
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        # Disk caching is optional. A valid stage or live reading can still be returned.
        pass


async def read_checkpoint_section(client, tool, copy, section, query, *, wait_seconds=None):
    if not same_document(await active_document(client, tool, wait_seconds=8), str(copy)):
        raise HTTPException(409, "活动文档已切换，请在当前模型核对结束后再继续。")
    name, params, fields, limit = query
    if name == "list_features":
        wait_seconds = DEFAULT_EXECUTOR_TOOL_TIMEOUT
    elif name == "list_bodies":
        wait_seconds = BODY_INVENTORY_TIMEOUT
    elif name in {"inspect_geometry", "list_faces", "list_edges"} and wait_seconds is None:
        wait_seconds = GEOMETRY_INSPECTION_TIMEOUT
    elif name == "verify_model":
        wait_seconds = 90
    options = {"wait_seconds": wait_seconds} if wait_seconds else {}
    data = check_result(await tool(client, name, **options, **params))
    if section in {"assembly", "mates"} and not same_document(data.get("assembly_path"), str(copy)):
        raise HTTPException(409, "组件清单来自其他装配文档。")
    value = next((data[field] for field in fields if data.get(field) is not None), None) if fields else data
    mapping = not fields or section in {"geometry", "properties", "material", "mass", "interference"}
    if not isinstance(value, dict if mapping else list):
        raise HTTPException(502, f"{name} 没有返回可读取的结果。")
    return value[:limit] if limit else value, len(value)


async def inspect_checkpoint(checkpoint, folder, service, tool, *, sections=("features",),
                             dimension_features=(), cache=None, cache_only=False):
    return await _inspect_model_inventory(
        checkpoint, folder, service, tool, checkpoint_copy, sections=sections,
        dimension_features=dimension_features, cache=cache, cache_only=cache_only, disk_cache=True,
    )


@asynccontextmanager
async def _open_saved_model(reference, _folder, client, tool, *, cleanup_options):
    source = str(await asyncio.to_thread(verified_checkpoint_path, reference))
    documents = check_result(await tool(client, "list_open_documents", **cleanup_options)).get("documents")
    if not isinstance(documents, list):
        raise HTTPException(502, "无法核对 SolidWorks 中已打开的文档。")
    active = [doc for doc in documents if doc.get("is_active")]
    if len(active) > 1:
        raise HTTPException(409, "无法唯一确认原来的活动文档。")
    previous = (active[0].get("path") or active[0].get("title")) if active else None
    already_open = any(same_document(doc.get("path"), source) for doc in documents)
    opened_here = False
    try:
        if already_open and not same_document(previous, source):
            check_result(await tool(client, "activate_document", wait_seconds=60,
                                    input_data={"title_or_path": source}))
        elif not already_open:
            opened = check_result(await tool(client, "open_model", wait_seconds=180,
                                             input_data={"file_path": source, "read_only": True}))
            if not same_document((opened.get("model") or {}).get("path"), source):
                raise HTTPException(409, "SolidWorks 没有返回所请求的成果路径。")
            opened_here = (opened.get("model") or {}).get("was_open") is not True
            already_open = not opened_here
        if not same_document(await active_document(client, tool, **cleanup_options), source):
            raise HTTPException(409, "SolidWorks 没有激活所请求的成果路径。")
        if already_open:
            info = check_result(await tool(client, "get_model_info", wait_seconds=60)).get("model_info") or {}
            if not same_document(info.get("path"), source) or info.get("is_dirty") is not False:
                raise HTTPException(409, "该文档已有未保存的修改，或无法确认其保存状态。请先处理窗口中的修改再检查磁盘成果。")
        yield Path(source)
        if already_open:
            info = check_result(await tool(client, "get_model_info", wait_seconds=60)).get("model_info") or {}
            if not same_document(info.get("path"), source) or info.get("is_dirty") is not False:
                raise HTTPException(409, "已打开的模型在检查期间发生变化，请重新核对。")
    finally:
        try:
            if same_document(await active_document(client, tool, **cleanup_options), source):
                if opened_here:
                    check_result(await tool(client, "close_model", wait_seconds=30, input_data={"save": False}))
                if previous and not same_document(await active_document(client, tool, **cleanup_options), previous):
                    check_result(await tool(client, "activate_document", wait_seconds=60,
                                            input_data={"title_or_path": previous}))
        except (HTTPException, OSError, TimeoutError, ConnectionError, EOFError):
            logger.warning("Could not restore SolidWorks document after saved-model inspection", exc_info=True)


async def inspect_saved_model(reference, service, tool, *, sections=("features",),
                              dimension_features=(), cache=None, inventory_folder=None):
    try:
        return await _inspect_model_inventory(
            reference, inventory_folder, service, tool, _open_saved_model, sections=sections,
            dimension_features=dimension_features, cache=cache, cache_only=False, disk_cache=inventory_folder is not None,
        )
    except HTTPException:
        if cache is not None:
            cache.clear()
        raise


def inspection_queries(sections, dimension_features):
    queries = {
        **{(section, None): query for section, query in STAGE_INVENTORY.items()},
        ("geometry", None): ("verify_model", {"input_data": {}}, ("measured",), None),
        ("properties", None): ("get_custom_properties", {"input_data": {}}, ("data",), None),
        ("material", None): ("get_material", {"input_data": {}}, ("data",), None),
        ("mass", None): ("get_mass_properties", {"input_data": {}}, ("mass_properties",), None),
        ("interference", None): ("check_interference", {"input_data": {"include_hidden": True}}, ("data",), None),
    }
    if "dimensions" in sections:
        for feature in dimension_features or (None,):
            params = {"feature_name": feature} if feature else {}
            queries["dimensions", feature] = (
                "list_model_dimensions", {"input_data": params}, ("data", "dimensions"), None,
            )
    return {key: query for key, query in queries.items() if key[0] in sections}


def check_inventory_version(reference):
    source = verified_checkpoint_path(reference)
    for dependency in reference.get("dependencies", ()):
        verified_checkpoint_path(dependency)
    return source


def dimensions_owned_by(rows, feature):
    matches = [row for row in rows if str(row.get("feature", "")).casefold() == feature.casefold()]
    return matches, len(matches)


async def _inspect_model_inventory(checkpoint, folder, service, tool, open_model, *, sections,
                                   dimension_features, cache, cache_only, disk_cache, session=None, extra_queries=None):
    readings = cache if cache is not None else {}
    queries = inspection_queries(sections, dimension_features)
    queries.update(extra_queries or {})
    requested = list(queries)
    full_dimensions = ("dimensions", None)
    await asyncio.to_thread(check_inventory_version, checkpoint)
    if disk_cache:
        for key in requested:
            if key not in readings:
                if reading := await asyncio.to_thread(load_inventory, checkpoint, folder, key):
                    readings[key] = reading
    missing_dimensions = [key for key in requested if key[0] == "dimensions" and key[1] and key not in readings]
    if missing_dimensions:
        full = readings.get(full_dimensions)
        if full is None and disk_cache:
            full = await asyncio.to_thread(load_inventory, checkpoint, folder, full_dimensions)
        if full and full[1] == len(full[0]):
            for key in missing_dimensions:
                readings[key] = dimensions_owned_by(full[0], key[1])
    pending = [key for key in requested if key not in readings]
    errors = {}
    guard_options = {"wait_seconds": 8}
    if pending and not cache_only:
        fresh = {}
        live_queries = {key: [key] for key in pending}
        pending_dimensions = [key for key in missing_dimensions if key not in readings]
        if len(pending_dimensions) > 1:
            for key in pending_dimensions:
                del live_queries[key]
            live_queries[full_dimensions] = pending_dimensions
            queries.update(inspection_queries(("dimensions",), ()))
        try:
            async with AsyncExitStack() as stack:
                client = await session() if session else await stack.enter_async_context(service("solidworks"))
                async with open_model(checkpoint, folder, client, tool, cleanup_options=guard_options) as copy:
                    for key, targets in live_queries.items():
                        try:
                            fresh[key] = await read_checkpoint_section(client, tool, copy, key[0], queries[key])
                            if key == full_dimensions and full_dimensions not in targets:
                                for target in targets:
                                    fresh[target] = dimensions_owned_by(fresh[key][0], target[1])
                        except (HTTPException, TimeoutError, ConnectionError, EOFError) as exc:
                            message = exc.detail if isinstance(exc, HTTPException) else f"{queries[key][0]} 读取中断。"
                            errors.update(dict.fromkeys(targets, message))
                            if (isinstance(exc, HTTPException) and exc.status_code == 409) or is_transport_error(exc):
                                raise
        except (HTTPException, OSError, EOFError, ValueError, KeyError) as exc:
            message = exc.detail if isinstance(exc, HTTPException) else "无法读取阶段模型。"
            if isinstance(exc, HTTPException) and exc.status_code == 409:
                fresh.clear()
            for key in pending:
                if key not in fresh:
                    errors.setdefault(key, message)
        await asyncio.to_thread(check_inventory_version, checkpoint)
        readings.update(fresh)
        if disk_cache:
            for key, reading in fresh.items():
                await asyncio.to_thread(save_inventory, checkpoint, folder, key, reading)

    result = {}
    counts = {}
    dimensions_without_values = []
    for key in requested:
        if key not in readings:
            continue
        section, feature = key
        value, count = readings[key]
        counts[section] = counts.get(section, 0) + count
        if section == "dimensions":
            result.setdefault(section, []).extend(value if not disk_cache else value[:100])
            if feature and count == 0:
                dimensions_without_values.append(feature)
        else:
            result[section] = value
    result["counts"] = counts
    if dimensions_without_values:
        result["dimension_features_without_values"] = dimensions_without_values
    if errors:
        result["errors"] = [
            {"section": section, **({"feature": feature} if feature else {}), "error": message}
            for (section, feature), message in errors.items()
        ]
    return result


@asynccontextmanager
async def open_inspection_copy(reference, folder, client, tool, *, cleanup_options):
    """Only task-owned copies may be rebuilt by an acceptance query."""
    previous = await active_document(client, tool, **cleanup_options)
    try:
        async with checkpoint_copy(reference, folder, client, tool, read_only=True, close_detached=True,
                                   cleanup_options=cleanup_options) as copy:
            yield copy
            if not same_document(await active_document(client, tool, **cleanup_options), str(copy)):
                raise HTTPException(409, "验收期间活动模型已离开验收副本。")
            await asyncio.to_thread(verified_checkpoint_path, {**reference, "path": str(copy)})
    finally:
        if previous:
            try:
                active = await active_document(client, tool, **cleanup_options)
                if not same_document(active, previous):
                    await tool(client, "activate_document", input_data={"title_or_path": previous}, **cleanup_options)
            except (HTTPException, OSError, TimeoutError, EOFError):
                logger.warning("Cannot restore document after inspection")


async def inspect_saved_models(requests, service, tool, *, inventory_folder):
    """Inspect prepared model requests, borrowing one session for cache misses."""
    results = []
    client = None
    connection_error = None
    async with AsyncExitStack() as stack:
        async def session():
            nonlocal client, connection_error
            if connection_error:
                raise connection_error
            if client is None:
                try:
                    client = await stack.enter_async_context(service("solidworks"))
                except (HTTPException, OSError, EOFError) as exc:
                    connection_error = exc
                    raise
            return client

        for item in requests:
            reference = item["reference"]
            try:
                result = await _inspect_model_inventory(
                    reference, inventory_folder, service, tool,
                    open_inspection_copy if item.get("isolated") else _open_saved_model, sections=item["sections"],
                    dimension_features=item["dimension_features"], cache=item.get("cache"), cache_only=False,
                    disk_cache=item["persist"], session=session, extra_queries=item.get("extra_queries"),
                )
            except (HTTPException, OSError, ValueError, KeyError) as exc:
                result = {"error": exc.detail if isinstance(exc, HTTPException) else "无法读取阶段模型。"}
            results.append({"model_path": reference["path"], **result})
    return results


def legacy_rounding_pick(arguments, error):
    """Locate the exact legacy coordinate rejected by SolidWorks."""
    found = PICK_DISTANCE_ERROR.search(error)
    if not found or float(found[3]) < 1:
        return None
    kind = found[1].lower()
    reported_mm = [float(part) for part in found[2].split(",")]
    if len(reported_mm) != 3 or not all(map(math.isfinite, reported_mm)):
        return None
    names = arguments.get("input_data", arguments).get("edge_names") or []
    matches = []
    for index, name in enumerate(names):
        prefix, separator, content = name.partition(":")
        if separator and (kind != "face" or prefix.strip().casefold() != "face"):
            continue
        if not separator and kind != "edge":
            continue
        parts = (content if separator else name).split(",")
        if len(parts) != 3:
            continue
        try:
            point = [float(part) for part in parts]
        except ValueError:
            continue
        if any(point) and all(math.isclose(value * 1000, reported, rel_tol=5e-6, abs_tol=0.001)
                              for value, reported in zip(point, reported_mm, strict=True)):
            matches.append((index, point))
    if len(matches) != 1:
        return None
    index, point = matches[0]
    updated = list(names)
    updated[index] = f"{kind}_mm:" + ",".join(format(value, ".15g") for value in point)
    return kind, point, updated


async def verify_rounding_pick(checkpoint, folder, service, tool, kind, point):
    """Only permit a unit correction if the saved model has an exact hit."""
    async with service("solidworks") as client:
        async with checkpoint_copy(checkpoint, folder, client, tool, cleanup_options={"wait_seconds": 8}) as copy:
            axes = sorted(range(3), key=lambda axis: abs(point[axis]), reverse=True)
            for axis in axes:
                if not same_document(await active_document(client, tool, wait_seconds=8), str(copy)):
                    raise HTTPException(409, "活动文档已切换，无法核对原选取位置。")
                origin = list(point)
                direction = [0, 0, 0]
                sign = 1 if origin[axis] >= 0 else -1
                origin[axis] += sign * 2
                direction[axis] = -sign
                results = check_result(await tool(client, "list_ray_hits", wait_seconds=15,
                                                  input_data={"origin": origin, "direction": direction}))
                candidates = {hit["id"] for hit in results.get("hits", [])
                              if hit.get("id") and hit.get("on") == kind and len(hit.get("point_mm", [])) == 3
                              and math.dist(point, hit["point_mm"]) <= 0.05}
                if len(candidates) == 1:
                    return True
                if candidates:
                    return False
    return False


async def resolve_edge_query_face(point, read_hits):
    candidates = set()
    for axis in range(3):
        origin, direction = list(point), [0, 0, 0]
        origin[axis] += 2
        direction[axis] = -1
        reply = await read_hits({"origin": origin, "direction": direction})
        rows = reply.get("hits")
        if not isinstance(rows, list) or reply.get("truncated"):
            raise HTTPException(502, "射线查询未返回完整命中记录。")
        for hit in rows:
            location = hit.get("point_mm") if isinstance(hit, dict) else None
            if (not isinstance(location, list) or len(location) != 3
                    or not all(isinstance(value, (float, int)) and math.isfinite(value) for value in location)):
                raise HTTPException(502, "射线查询返回了无效的命中坐标。")
            if math.dist(point, location) > 0.05:
                continue
            face = hit.get("id")
            if hit.get("on") != "face" or not isinstance(face, str) or not re.fullmatch(r"F[1-9]\d*", face):
                raise HTTPException(422, "目标坐标落在面边界，请提供面内部的坐标或明确的面 ID。")
            candidates.add(face)
    if len(candidates) != 1:
        detail = "目标坐标命中多个面" if candidates else "目标坐标未命中任何面"
        raise HTTPException(422, f"{detail}，请核对坐标或使用明确的面 ID。")
    return next(iter(candidates))


async def inspect_sharp_edges(checkpoint, folder, service, tool):
    """Return a complete, unambiguous sharp-edge set for one solid body."""
    async with service("solidworks") as client:
        async with checkpoint_copy(checkpoint, folder, client, tool, cleanup_options={"wait_seconds": 8}) as copy:
            if not same_document(await active_document(client, tool, wait_seconds=8), str(copy)):
                raise HTTPException(409, "活动文档已切换，无法核对圆角边。")
            bodies = measured_bodies(check_result(await tool(client, "list_bodies", wait_seconds=45)))
            if len(bodies) != 1:
                return []
            if not same_document(await active_document(client, tool, wait_seconds=8), str(copy)):
                raise HTTPException(409, "活动文档已切换，无法核对圆角边。")
            result = check_result(await tool(client, "list_edges", wait_seconds=45, input_data={"limit": 60}))
    rows = result.get("edges")
    if result.get("truncated") or not isinstance(rows, list) or len(rows) != result.get("count"):
        return []
    sharp = []
    for row in rows:
        faces = row.get("faces") or []
        adjacent = len(set(faces))
        point = row.get("point_mm")
        if row.get("convexity") == "smooth" or len(faces) >= 2 and adjacent == 1:
            continue
        if (adjacent != 2 or row.get("convexity") not in {"convex", "concave"}
                or not isinstance(point, list) or len(point) != 3
                or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in point)):
            return []
        # Native edge IDs are issued per MCP session/document. The measured
        # point is usable on the next copy of the same pinned checkpoint.
        sharp.append("edge_mm:" + ",".join(format(value, ".15g") for value in point))
    return sharp if len(set(sharp)) == len(sharp) else []


def stage_body_evidence(report_path, operations, bodies):
    """Compare live bodies with the saved pre-modeling and creation results."""
    try:
        steps = json.loads(report_path.read_text(encoding="utf-8"))["steps"]
        if [(row["id"], row["tool"]) for row in steps] != [(row["id"], row["tool"]) for row in operations]:
            return None
        first_edit = next(row["id"] for row in modeling_operations(operations))
        baseline = None
        for row in steps:
            if row["id"] == first_edit:
                break
            if row["tool"] == "list_bodies":
                baseline = row["result"]["bodies"]
            elif row["tool"] in {"inspect_model_state", "inspect_geometry"} and row["result"].get("body_report"):
                baseline = row["result"]["body_report"]["bodies"]
        if not baseline:
            return None

        def signature(row):
            box = row["bounding_box_mm"]
            return (tuple(box["min"]), tuple(box["max"]), row["volume_mm3"])

        before = {row["name"]: signature(row) for row in baseline}
        current = {row["name"]: signature(row) for row in bodies}
        # Match exact names first. A unique geometry match can survive native renaming.
        matched = {name: name for name, measurement in before.items() if current.get(name) == measurement}
        baseline_unmatched = {}
        live_unmatched = {}
        claimed = set(matched.values())
        for name, measurement in before.items():
            if name not in matched:
                baseline_unmatched.setdefault(measurement, []).append(name)
        for name, measurement in current.items():
            if name not in claimed:
                live_unmatched.setdefault(measurement, []).append(name)
        for measurement, names in baseline_unmatched.items():
            live_names = live_unmatched.get(measurement, [])
            if len(names) == len(live_names) == 1:
                matched[names[0]] = live_names[0]
        claimed = set(matched.values())
        created = []
        cuts = []
        for row in steps:
            result = row["result"]
            change = result.get("measured_change") or {}
            old_count = change.get("solid_body_count_before")
            new_count = change.get("solid_body_count_after")
            if row["tool"] in {"create_extrusion", "create_extruded_profile"} and isinstance(old_count, int) and new_count == old_count + 1:
                extrusion = result.get("extrusion") or {}
                name = extrusion.get("name")
                if name in current and name not in before and name not in claimed:
                    created.append({"name": name, "sketch": extrusion.get("sketch"), "step": row["id"]})
            if row["tool"] in CUT_TOOLS and old_count is not None and new_count is not None:
                cuts.append({"step": row["id"], "before": old_count, "after": new_count})
        return {
            "matches_baseline_geometry": sorted(claimed),
            "baseline_changed_or_missing": sorted(before.keys() - matched.keys()),
            "unmatched_current": sorted(current.keys() - claimed),
            "named_new_extrusions": created,
            "cut_body_counts": cuts,
        }
    except (OSError, ValueError, TypeError, KeyError, StopIteration):
        return None


def validate_execution_graph(operations, graph):
    if graph:
        seen = set()
        for row in operations:
            parents = graph.get(row["id"])
            if (not isinstance(parents, list) or row["id"] in seen or not set(parents) <= seen
                    or not set(result_dependencies(row["arguments"])) <= set(parents)):
                raise HTTPException(422, "已确认的 SolidWorks 任务图与节点顺序不一致。")
            seen.add(row["id"])
        if seen != graph.keys():
            raise HTTPException(422, "已确认的 SolidWorks 任务图包含未知节点。")


def feature_locators(operations, results, files, snapshots):
    """Record actual feature names returned by successful nodes. Never use operation arguments as evidence."""
    parts = [path for path in files if Path(path).suffix.casefold() == ".sldprt"]
    if len(parts) != 1 or not snapshots.get(parts[0]):
        return []
    hints = []
    for node in operations:
        reply = results.get(node["id"]) or {}
        if reply.get("status") != "success":
            continue
        data = reply.get("data")
        if isinstance(data, dict) and data.get("renamed") and data.get("new_name"):
            name = data["new_name"]
            for hint in hints:
                if hint["feature"] == data.get("old_name"):
                    hint["feature"] = name
        else:
            name = next((part.get("name") for part in reply.values()
                         if isinstance(part, dict) and isinstance(part.get("name"), str)), None)
        if name and node.get("measurement_ids"):
            hints.append({"path": str(Path(parts[0]).resolve()), "digest": snapshots[parts[0]],
                          "node": node["id"], "feature": name, "requirements": node["measurement_ids"]})
    return hints


async def read_saved_checks(read_copy, verify, native_inputs, rules):
    reading = {"status": "error", "verdict": "inconclusive"}
    native_rows = []
    measured = {}
    if verify or any(
            not row.get("unresolved") and row["measure"] != "dimension" for row in rules):
        reading = await read_copy("verify_model", {"input_data": native_inputs})
        native_rows = reading.get("checks") or []
        measured = reading.get("measured") or {}
    bound_rows = await read_bound_expectations(rules, read_copy, measured)
    rows = [*native_rows, *bound_rows]
    verdict = acceptance_verdict(rows, reading.get("verdict", "report_only") if not rules else "report_only")
    if native_inputs and reading.get("verdict") in {"fail", "inconclusive"} and verdict != "fail":
        verdict = reading["verdict"]
    reading = {**reading, "status": "success", "verdict": verdict, "checks": rows}
    if rules:
        passed = sum(row.get("passed") is True for row in rows)
        failed = sum(row.get("passed") is False for row in rows)
        reading["message"] = f"{passed} 项通过，{failed} 项未通过，{len(rows) - passed - failed} 项未确认。"
    return reading, measured


async def review_saved_parts(result, artifact, service, tool):
    """Read only version-matched copies. No execution phases or continuation decisions here."""
    checks, snapshots = [], {}
    for item in result["deferredPartReview"]:
        target, rules = item["path"], item["rules"]
        evidence = None
        measured = {}
        try:
            if not target:
                raise HTTPException(422, "无法将验收规则匹配到本批保存的唯一零件。")
            evidence = {"path": target, "digest": result["modelVersions"][target], "method": "saved_copy"}
            async with service("solidworks") as client:
                async with open_inspection_copy(evidence, artifact.parent, client, tool,
                                                cleanup_options={"wait_seconds": 8}) as copy:
                    async def assert_active():
                        if not same_document(await active_document(client, tool, wait_seconds=8), str(copy)):
                            raise HTTPException(409, "活动文档已离开成果副本。")

                    async def read_copy(name, arguments):
                        await assert_active()
                        reply = await tool(client, name, wait_seconds=15 if name == "export_image" else 60, **arguments)
                        await assert_active()
                        if name == "verify_model" and reply.get("status") == "success":
                            return reply
                        return check_result(reply)

                    if item["snapshot"]:
                        async def export(inputs):
                            await read_copy("export_image", {"input_data": inputs})

                        if await capture_model_snapshot(artifact, evidence["digest"], export):
                            snapshots[target] = evidence["digest"]
                    if item["verify"] or rules:
                        reading, measured = await read_saved_checks(read_copy, item["verify"], item["inputs"], rules)
                await asyncio.to_thread(verified_checkpoint_path, evidence)
                if measured:
                    await asyncio.to_thread(save_inventory, evidence, artifact.parent,
                                            ("geometry", None), (measured, len(measured)))
        except Exception as error:
            # A finished snapshot remains usable even if a later measurement fails.
            detail = str(getattr(error, "detail", error))
            logger.warning("Background inspection failed for %s: %s", target, detail)
            reading = {"status": "error", "verdict": "inconclusive", "message": detail,
                       "checks": [expectation_result(row, detail=row.get("unresolved") or detail) for row in rules],
                       "requested": item["inputs"]}
        if item["verify"] or rules:
            checks.append({"step": "最终验收", "tool": "verify_model", "result": reading,
                           **({"document": Path(target).name, "evidence": evidence} if target else {})})
    return {**({"modelSnapshots": snapshots} if snapshots else {}), **({"modelChecks": checks} if checks else {})}


async def execute_sequence(plan, artifact, service, tool, phase, propose_repair=None, *, on_node=None,
                           agent_attempts=0, on_part_preview=None, snapshot_artifact=None, on_verification=None):
    if plan.get("resumeCheckpoint"):
        raise HTTPException(409, "已取消保存点回放，可用已保存的模型文件创建新任务。")
    validate_execution_graph(plan["operations"], plan.get("taskGraph"))
    try:
        validate_ellipse_sections(plan["operations"])
    except SolidWorksPlanError as exc:
        if on_node:
            on_node(exc.step, "failed", exc.detail)
        raise
    plan = {**plan, "operations": [dict(operation) for operation in plan["operations"]],
            "taskGraph": dict(plan.get("taskGraph") or {})}
    async def ask_repair(context):
        nonlocal agent_attempts
        agent_attempts += 1
        return await propose_repair({**context, "repairAttempt": agent_attempts})

    return await execute_sequence_attempt(
        plan, artifact, service, tool, phase, on_node=on_node,
        ask_repair=ask_repair if propose_repair else None, on_part_preview=on_part_preview,
        snapshot_artifact=snapshot_artifact or artifact, on_verification=on_verification,
    )


def stage_checks_passed(results):
    return all(result.get("status") not in {"error", "failed"}
               and result.get("verdict") not in {"fail", "failed", "inconclusive"}
               and result.get("passed") is not False
               and not ((result.get("data") or {}).get("overlap_check") or {}).get("overlaps_after", 0)
               for result in results)


async def close_stage_parts(client, tool, initial_paths, stage_paths):
    cleanup = []
    for document, path in stage_paths.items():
        if document in initial_paths:
            continue
        try:
            result = check_result(await tool(client, "close_model", wait_seconds=15, input_data={"file_path": path}))
            cleanup.append({"file_path": path, "window": result["window"],
                            **({"reason": result["reason"]} if result.get("reason") else {})})
        except Exception as error:
            detail = str(getattr(error, "detail", error))
            cleanup.append({"file_path": path, "window": "unconfirmed", "reason": detail})
            logger.warning("Could not close stage part %s: %s", path, detail)
            if is_transport_error(error):
                break
    return cleanup


async def execute_sequence_attempt(plan, artifact, service, tool, phase, *, on_node=None, ask_repair=None,
                                   on_part_preview=None, snapshot_artifact=None, on_verification=None):
    operations = plan["operations"]
    bindings = plan.get("driveBindings", [])
    drive_nodes = {b["operation"] for b in bindings if "operation" in b}
    created_drives, drive_mates = {}, {}
    dependencies = []
    pins = plan.get("assemblyDependencyDigests")
    if pins is not None:
        paths = plan["assemblyDependencies"]
        if set(paths) != set(pins):
            raise HTTPException(409, "总装引用清单与零件版本记录不一致。")
        dependencies = [{"path": path, "digest": pins[path]} for path in paths]
    results = {}
    repairs = []
    created_planes = {}
    final_checks = []
    model_snapshots = {}
    cleanup = []
    artifact.parent.mkdir(parents=True, exist_ok=True)
    output_root = Path(plan["outputFolder"])
    output_paths = solidworks_output_paths(plan)
    generated_drawings = []
    async with AsyncExitStack() as scope:
        connection = await scope.enter_async_context(AsyncExitStack())

        async def connect(*, reconnect=False):
            nonlocal client, catalog
            await connection.aclose()
            for delay in ((1, 3, 7) if reconnect else (0, 1, 3)):
                try:
                    if delay:
                        with activity("step", "reconnect"):
                            await asyncio.sleep(delay)
                            client = await connection.enter_async_context(service("solidworks"))
                            catalog = await fetch_catalog(client)
                    else:
                        client = await connection.enter_async_context(service("solidworks"))
                        catalog = await fetch_catalog(client)
                    return
                except Exception as exc:
                    await connection.aclose()
                    if not is_transport_error(exc) or delay == (7 if reconnect else 3):
                        raise

        client = catalog = None
        await connect()
        initial_paths = None
        stage_paths = {}
        if "file_path" in tool_input_properties(catalog, "close_model") and "list_open_documents" in catalog:
            try:
                initial = check_result(await tool(client, "list_open_documents", wait_seconds=15))["documents"]
                initial_paths = {PureWindowsPath(doc["path"]) for doc in initial if doc.get("path")}
            except Exception:
                logger.warning("Could not read SolidWorks stage's initial document inventory", exc_info=True)

        def record_part_path(path):
            if path and (document := PureWindowsPath(path)).is_absolute() and document.suffix.casefold() == ".sldprt":
                stage_paths[document] = path

        pristine_working_parts = {}

        async def open_working_copy(source, opened=None):
            for attempt in range(2):
                try:
                    copy = await scope.enter_async_context(checkpoint_copy(
                        source, artifact.parent, client, tool, opened=opened, current_client=lambda: client,
                        close_detached="activate_document" in catalog,
                    ))
                    pristine_working_parts[str(copy).casefold()] = source["digest"]
                    return copy
                except Exception as exc:
                    if attempt or not is_transport_error(exc):
                        raise
                    await connect(reconnect=True)

        validate_sequence(operations, catalog, allow_legacy_planes=True, legacy_result_prefix=len(operations))
        geometry_guard = bool(plan.get("geometryGuard") and
                              any(row["tool"] in GUARDED_BODY_TOOLS for row in operations))
        if geometry_guard:
            validate_guarded_sequence(operations)
            if not {"list_bodies", "save_as", "close_model"} <= catalog.keys():
                raise HTTPException(422, "当前 SolidWorks MCP 缺少实体校验或工作副本工具。")
        if ("list_open_documents" in catalog and output_paths
                and any(row["tool"] == "save_as" and saves_to_declared_output(row, output_paths) for row in operations)):
            documents = check_result(await tool(client, "list_open_documents", wait_seconds=30))["documents"]
            resolved = unique_native_output_paths(output_paths, documents)
            for key, path in resolved.items():
                if path != output_paths[key]:
                    repairs.append({"step": "output_paths", "summary": f"文档标题冲突，输出「{key}」改用「{path.name}」。"})
            output_paths = resolved
        can_save_progress = "save_as" in catalog and (operations[0]["tool"] == "create_part" or plan.get("inputCheckpoint"))
        previous_copy = None
        stages = None
        if "motionInputs" in plan and plan.get("inputCheckpoint"):
            from solidworks_motion_stages import MotionStages
            stages = MotionStages(plan, artifact.parent)
        if checkpoint := plan.get("inputCheckpoint"):
            with activity("step", "_open_checkpoint"):
                if stages:
                    await asyncio.to_thread(verify_saved_files, [checkpoint, *dependencies], phase="运动阶段恢复前")
                    checkpoint = await asyncio.to_thread(stages.checkpoint) or checkpoint
                previous_copy = await open_working_copy(checkpoint)
        for path in output_paths.values():
            if path.parent.resolve() != output_root.resolve() / path.parent.relative_to(output_root):
                raise HTTPException(409, f"输出目录被重定向：{path.parent.name}。")
            if path.exists() or path.is_symlink():
                raise HTTPException(409, f"输出已存在：{path.name}。请重新规划文件名。")
        for folder in {path.parent for path in output_paths.values()}:
            folder.mkdir(parents=True, exist_ok=True)
        expected = str(previous_copy) if previous_copy else plan.get("expectedDocument")
        starts_with_selection = not previous_copy and operations[0]["tool"] in EXPLICIT_DOCUMENT_START
        private_document = previous_copy is not None
        document_key = "_checkpoint" if previous_copy else None
        owned_documents = {expected.casefold(): document_key} if previous_copy else {}
        assembly_copy = previous_copy and previous_copy.suffix.casefold() == ".sldasm"
        assembly_documents = {document_key} if assembly_copy else set()
        part_documents = {document_key} if previous_copy and not assembly_copy else set()
        written_outputs = {}
        saved_native_paths = {}
        saved_count = 0
        async def read_active_document(**options):
            parameters = catalog.get("list_open_documents", {}).get("schema", {}).get("properties", {})
            if "active_only" in parameters:
                options["active_only"] = True
            return await active_document(client, tool, **options)

        async def inspect_document():
            try:
                return await read_active_document()
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                await connect(reconnect=True)
                return await read_active_document()

        async def restore_pristine_source(source, active):
            if same_document(active, source) and source:
                return True
            if active or not source or "open_model" not in catalog:
                return False
            path = Path(source)
            seal = pristine_working_parts.get(source.casefold())
            if not seal or path.is_symlink() or not path.is_file() or digest(path) != seal:
                return False
            check_result(await tool(client, "open_model", wait_seconds=180, input_data={"file_path": source}))
            return same_document(await read_active_document(), source) and digest(path) == seal

        async def recover_save(name, arguments, source, target, previous_digest):
            if target is None:
                return None
            active = await read_active_document()
            inputs = arguments.get("input_data", arguments)
            copy_save = name == "save_as" and inputs.get("as_copy")
            if target.exists() or target.is_symlink():
                if target.is_symlink() or not target.is_file():
                    return None
                current_digest = digest(target)
                if current_digest != previous_digest:
                    if not target.stat().st_size:
                        return None
                    if copy_save:
                        if not await restore_pristine_source(source, active) or not {
                            "open_model", "close_model", "activate_document"
                        } <= catalog.keys():
                            return None
                        # Verify a detached copy and restore the working document.
                        try:
                            async with checkpoint_copy({"path": str(target), "digest": current_digest},
                                                       artifact.parent, client, tool):
                                pass
                        finally:
                            check_result(await tool(client, "activate_document", wait_seconds=30,
                                                    input_data={"title_or_path": source}))
                        if not same_document(await read_active_document(), source) or digest(target) != current_digest:
                            return None
                        return {"status": "success", "file_path": str(target), "current_path": source,
                                "kept_original": True}
                    if not same_document(active, str(target)):
                        if "open_model" not in catalog or (active and not same_document(active, source)):
                            return None
                        check_result(await tool(client, "open_model", wait_seconds=180,
                                                input_data={"file_path": str(target)}))
                    if same_document(await read_active_document(), str(target)) and digest(target) == current_digest:
                        return {"status": "success", "file_path": str(target),
                                "data": {"saved_document_path": str(target), "source_document": source}}
                    return None
            if not await restore_pristine_source(source, active):
                return None
            validate_arguments(catalog[name], arguments)
            return check_result(await tool(client, name, wait_seconds=DEFAULT_EXECUTOR_TOOL_TIMEOUT, **arguments))

        async def invoke(name, arguments, *, document_expected):
            wait_seconds = DEFAULT_EXECUTOR_TOOL_TIMEOUT
            target = None
            previous_digest = None
            if name in SAVE_TOOLS:
                inputs = arguments.get("input_data", arguments)
                path = Path(inputs.get("file_path") or document_expected or "")
                if (path.is_absolute() and path.suffix.casefold() in {".sldprt", ".sldasm", ".slddrw"}
                        and not path.is_symlink()):
                    target = path
                    if path.is_file():
                        previous_digest = digest(path)
            elif name not in READ_ONLY and document_expected:
                pristine_working_parts.pop(document_expected.casefold(), None)
            try:
                reply = await tool(client, name, wait_seconds=wait_seconds, **arguments)
                if reply.get("status") == "error" and is_transport_error(reply.get("message", "")):
                    raise HTTPException(502, reply["message"])
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                try:
                    await connect(reconnect=True)
                except Exception as reconnect_error:
                    if name not in READ_ONLY:
                        raise UnconfirmedModelWrite(502, f"{name} 调用中断。{exc.detail if isinstance(exc, HTTPException) else exc} 重连失败，写入结果未确认。") from reconnect_error
                    raise
                if name not in READ_ONLY:
                    recovered = None
                    if name in SAVE_TOOLS:
                        try:
                            with activity("step", "_recover_save"):
                                recovered = await recover_save(name, arguments, document_expected, target, previous_digest)
                        except Exception as recovery_error:
                            detail = getattr(recovery_error, "detail", str(recovery_error))
                            raise UnconfirmedModelWrite(502, f"{name} 保存恢复失败。{detail} 写入结果未确认。") from recovery_error
                    if recovered is None:
                        raise UnconfirmedModelWrite(502, f"{name} 调用中断。{exc.detail if isinstance(exc, HTTPException) else exc} 已重连，写入结果未确认。") from exc
                    reply = recovered
                else:
                    if not same_document(await read_active_document(), document_expected):
                        raise HTTPException(409, "重连后活动文档与任务目标不同。") from exc
                    validate_arguments(catalog[name], arguments)
                    reply = await tool(client, name, wait_seconds=wait_seconds, **arguments)
            if name == "verify_model" and reply.get("status") == "success" and reply.get("verdict") in {"fail", "failed", "inconclusive"}:
                return reply
            if name == "generate_drawing_package":
                data = reply.get("data") or {}
                if (data.get("drawing_path") and data.get("pdf_path")
                        and (data.get("overlap_check") or {}).get("overlaps_after", 0) > 0):
                    return reply
            result = check_result(reply)
            if name == "create_shell" and (faces := arguments.get("input_data", arguments).get("faces")):
                if (result.get("shell") or {}).get("faces_removed") != len(faces):
                    raise HTTPException(502, "抽壳未确认移除所有指定面，不能继续开孔。")
            return result

        async def read_drive_inventory():
            from solidworks_motion_drives import native_inventory
            raw = await invoke("list_mates", {}, document_expected=expected)
            if (not expected or not same_document(raw.get("assembly_path"), expected)
                    or not isinstance(raw.get("mates"), list)):
                raise HTTPException(409, "无法确认当前总装副本的原生配合清单。")
            return native_inventory(raw["mates"])

        async def read_bodies():
            if "inspect_model_state" in catalog:
                snapshot = await invoke("inspect_model_state", {"input_data": {"bodies": True, "model": False}},
                                        document_expected=expected)
                doc = snapshot.get("document") or {}
                if not doc.get("is_active") or not same_document(doc.get("path") or doc.get("title"), expected):
                    raise HTTPException(409, "活动文档已切换，无法核对实体。")
                return measured_bodies(snapshot.get("body_report") or {})
            if not same_document(await inspect_document(), expected):
                raise HTTPException(409, "活动文档已切换，无法核对实体。")
            return measured_bodies(await invoke("list_bodies", {}, document_expected=expected))

        async def query_edges_at_point(arguments, point):
            async def read(name, arguments):
                if not same_document(await read_active_document(), expected):
                    raise HTTPException(409, "活动文档已切换，无法在原模型核对目标面。")
                validate_arguments(catalog[name], arguments)
                return check_result(await tool(client, name, wait_seconds=45, **arguments))

            async def resolve_and_query():
                async def read_hits(inputs):
                    return await read("list_ray_hits", {"input_data": inputs})

                face = await resolve_edge_query_face(point, read_hits)
                inputs = {**arguments.get("input_data", arguments), "face": face}
                updated = {**arguments, "input_data": inputs} if "input_data" in arguments else inputs
                return await read("list_edges", updated), face

            try:
                return await resolve_and_query()
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                await connect(reconnect=True)
                return await resolve_and_query()

        if not starts_with_selection and not plan.get("pinActive") and expected is None:
            expected = await inspect_document()
        if on_node:
            on_node(None, "restored", set(results))
        index = 0
        previous_failures = []
        while index < len(operations):
            operation = operations[index]
            step, name = operation["id"], operation["tool"]
            reading_source = index == 0 and "motionInputs" in plan
            if reading_source and (not assembly_copy or name != "list_components"):
                raise HTTPException(409, "添加运动前必须先读取源总装副本的实例清单。")
            failure = None
            normalized_edges = False
            guarded = geometry_guard and name in GUARDED_BODY_TOOLS
            referenced_bodies = {}
            legacy_body_scope = False
            save_path = None
            save_digest = None
            saved_model = None
            arguments = operation["arguments"]
            document_verified = False
            write_started = False
            source_arguments = operation["arguments"]
            try:
                if not set(plan.get("taskGraph", {}).get(step, ())) <= results.keys():
                    raise HTTPException(409, "节点的前置结果尚未就绪。")
                if on_node:
                    on_node(step, "running", None)
                source_arguments = normalize_plane_arguments(name, source_arguments)
                if (stages and on_node and stages.phases[index]
                        and stages.phases[index] != stages.phases[index - 1]):
                    on_node(None, "stage", {"name": stages.phases[index], "start": index})
                if (index or not starts_with_selection) and not (stages and index in stages.pending):
                    actual = await inspect_document()
                    if not same_document(actual, expected):
                        if expected and PureWindowsPath(expected).is_absolute() and "activate_document" in catalog:
                            await invoke("activate_document", {"input_data": {"title_or_path": expected}},
                                         document_expected=expected)
                            actual = await inspect_document()
                        if not same_document(actual, expected):
                            raise HTTPException(409, "SolidWorks 活动文档已切换，无法恢复并核实任务目标。")
                document_verified = True
                if name in ROUNDING_REPAIR_TOOLS:
                    queries = {op["id"]: op["arguments"] for op in operations[:index] if op["tool"] == "list_edges"}
                    producer = rounding_edge_reference(source_arguments, queries, legacy=True)
                    if producer:
                        reply = results.get(producer, {})
                        rows = reply.get("edges")
                        if (reply.get("truncated") or not rows or not isinstance(rows, list)
                                or not all(isinstance(row, dict) and isinstance(row.get("id"), str)
                                           and row["id"] for row in rows)):
                            raise HTTPException(422, f"{producer} 没有返回完整且非空的目标边。请缩小查询范围并核对边 ID。")
                        inputs = source_arguments.get("input_data", source_arguments)
                        normalized_edges = inputs["edge_names"] != {"$result": producer + "#/edge_ids"}
                        inputs = {**inputs, "edge_names": [row["id"] for row in rows]}
                        source_arguments = ({**source_arguments, "input_data": inputs}
                                            if "input_data" in source_arguments else inputs)
                compound_cut = name in {"create_cut_profile", "create_hole_group"}
                if guarded:
                    scoped_arguments = source_arguments["input_data"]["feature"] if compound_cut else source_arguments
                    scoped_arguments, referenced_bodies, legacy_body_scope = body_reference_arguments(
                        scoped_arguments, operations[:index], results,
                    )
                    source_arguments = ({"input_data": {**source_arguments["input_data"], "feature": scoped_arguments}}
                                        if compound_cut else scoped_arguments)
                source_arguments = document_arguments(name, source_arguments, results=results)
                arguments = convert(
                    source_arguments, set(results), set(), results, output_paths, Path(plan.get("inputFolder") or output_root))
                package_paths = {}
                if name == "generate_drawing_package" and plan.get("organizeOutputs"):
                    inputs = arguments.get("input_data", arguments)
                    stem = Path(inputs["model_path"]).stem
                    revision = (inputs.get("revision") or "A").strip()
                    number = inputs.get("drawing_number") or f"{stem.upper().replace(' ', '-')}-Rev{revision}-01"
                    package_folder = solidworks_output_folder(plan, OUTPUT_FOLDERS[".slddrw"])
                    if package_folder.resolve() != output_root.resolve() / package_folder.relative_to(output_root):
                        raise HTTPException(409, f"输出目录被重定向：{package_folder.name}。")
                    package_paths = {key: package_folder / output_name(number + ext) for key, ext in (
                        ("drawing_path", ".SLDDRW"), ("pdf_path", ".pdf")
                    )}
                    for path in package_paths.values():
                        if path.exists() or path.is_symlink():
                            raise HTTPException(409, f"输出已存在：{path.name}。请重新规划文件名。")
                    package_folder.mkdir(parents=True, exist_ok=True)
                    inputs = {**inputs, "output_dir": str(package_folder)}
                    arguments = {**arguments, "input_data": inputs} if "input_data" in arguments else inputs
                face_point = edge_query_face_point(arguments.get("input_data", arguments)) if name == "list_edges" else None
                if face_point is None:
                    validate_arguments(catalog[name], arguments)
                with activity("step", step):
                    plane_alias = (reuse_principal_plane(operation, arguments, operations[index + 1:], results)
                                   if (can_save_progress or geometry_guard) and name == "create_reference_plane" else None)
                    if (can_save_progress and private_document and name == "create_loft" and index > saved_count
                            and expected and not any(path.exists() for path in output_paths.values())):
                        with activity("step", "_save_progress"):
                            if await save_partial_progress(artifact, operations, index, results, created_planes, repairs,
                                                        invoke, inspect_document, expected):
                                saved_count = index
                    if guarded:
                        if document_key not in part_documents:
                            failure = HTTPException(409, "当前零件不是本任务的新建零件或工作副本。请新建零件、打开源零件创建副本，或切换到本任务的零件。")
                            raise failure
                        with activity("step", "_verify_body_targets"):
                            inputs = arguments.get("input_data", arguments)
                            if compound_cut:
                                inputs = inputs["feature"]
                            before = await read_bodies()
                            for key, measured in referenced_bodies.items():
                                if key not in before or not same_body_measurements(measured, before[key]):
                                    raise HTTPException(409, f"实体「{measured[0]}」的包络或体积已变化，无法确认它仍是原查询目标。")
                            targets = guarded_targets(before, name, inputs)
                        if index > saved_count:
                            with activity("step", "_save_progress"):
                                if await save_partial_progress(artifact, operations, index, results, created_planes, repairs,
                                                            invoke, inspect_document, expected):
                                    saved_count = index
                    try:
                        if face_point is not None:
                            with activity("step", "_resolve_face_point"):
                                result, face = await query_edges_at_point(arguments, face_point)
                            repairs.append({"step": step, "summary": f"核对毫米坐标 {face_point}，按当前文档中的面 {face} 查询边。"})
                        elif plane_alias:
                            result = {"status": "success", "plane": {"name": plane_alias, "reused": True}}
                            repairs.append({"step": step, "plane": plane_alias,
                                            "summary": f"基准面与 {plane_alias} 共面，已直接引用现有基准面。"})
                        elif geometry_guard and name == "open_model" and Path(
                            arguments.get("input_data", arguments)["file_path"]
                        ).suffix.casefold() == ".sldprt" and (
                            arguments.get("input_data", arguments)["file_path"].casefold() not in written_outputs
                        ):
                            inputs = arguments.get("input_data", arguments)
                            source = Path(inputs["file_path"]).resolve(strict=True)
                            if source.suffix.lower() != ".sldprt" or not source.is_file():
                                raise HTTPException(422, "实体范围校验只支持从 SolidWorks 零件文件创建工作副本。")
                            result = {}
                            write_started = True
                            await open_working_copy({"path": str(source), "digest": digest(source)}, opened=result)
                            document_key = step
                            part_documents.add(step)
                        else:
                            inputs = arguments.get("input_data", arguments)
                            if geometry_guard and name == "close_model" and inputs.get("save"):
                                raise HTTPException(422, "请先用独立保存节点保存当前文档，再用 save=false 关闭。")
                            if name in SAVE_TOOLS and (geometry_guard or saves_to_declared_output(operation, output_paths)):
                                if not inputs.get("file_path"):
                                    receipt = written_outputs.get(expected.casefold()) if expected else None
                                    if not receipt or receipt[0] != document_key:
                                        raise HTTPException(422, "首次保存该文档须用 $output 指定新文件。")
                                    inputs = {**inputs, "file_path": expected}
                                save_path = inputs["file_path"]
                                target = Path(save_path)
                                if target.exists() or target.is_symlink():
                                    receipt = written_outputs.get(save_path.casefold())
                                    if (target.is_symlink() or not receipt or receipt[0] != document_key
                                            or digest(target) != receipt[1]):
                                        raise HTTPException(409, f"输出文件已存在或已变化：{target.name}。请选择新的输出名。")
                                    inputs = {**inputs, "overwrite": True}
                                elif inputs.get("overwrite"):
                                    inputs = {**inputs, "overwrite": False}
                                arguments = {**arguments, "input_data": inputs} if "input_data" in arguments else inputs
                                validate_arguments(catalog[name], arguments)
                            if name == "save_file" and expected and "expected_document" in tool_input_properties(catalog, name):
                                arguments = {**arguments, "input_data": {**inputs, "expected_document": expected}}
                                validate_arguments(catalog[name], arguments)
                            if name in SAVE_TOOLS and plan.get("initialLayout") and not written_outputs:
                                from solidworks_mechanism_probe import initial_layout_failure
                                with activity("step", "_verify_initial_layout"):
                                    issue = await initial_layout_failure(plan["initialLayout"], expected, invoke)
                                    if issue:
                                        raise HTTPException(409, "MATE_FAILURE " + json.dumps(issue, ensure_ascii=False))
                            if name in SAVE_TOOLS and plan.get("assemblyDependencies") and not dependencies:
                                # Legacy plans only contain paths. Capture their versions before writing.
                                dependencies = [{"path": p, "digest": await asyncio.to_thread(digest, Path(p))}
                                                for p in plan["assemblyDependencies"]]
                            if dependencies and name in SAVE_TOOLS:
                                pinned = [plan["inputCheckpoint"], *dependencies] if stages else dependencies
                                await asyncio.to_thread(verify_saved_files, pinned, phase="总装保存前")
                            if bindings and name in SAVE_TOOLS:
                                from solidworks_motion_drives import resolve_drives
                                drive_mates = resolve_drives(bindings, created_drives, await read_drive_inventory())
                            if step in drive_nodes:
                                previous_mates = await read_drive_inventory()
                            write_started = write_started or name not in READ_ONLY
                            receipt = None
                            if stages and name == "add_mate":
                                pristine_working_parts.pop(expected.casefold(), None)
                                receipt = await stages.batch(index, expected, client, tool, catalog, validate_arguments)
                            result = (check_result(receipt) if receipt is not None else
                                      await invoke(name, arguments, document_expected=expected))
                            if step in drive_nodes:
                                current_mates = await read_drive_inventory()
                                new_names = current_mates.keys() - previous_mates.keys()
                                if len(new_names) != 1 or not previous_mates.keys() <= current_mates.keys():
                                    raise HTTPException(409, f"无法唯一确认 {step} 新增的原生驱动配合。")
                                created_drives[step] = new_names.pop()
                                result["driveMate"] = created_drives[step]
                            if dependencies and name in SAVE_TOOLS:
                                await asyncio.to_thread(verify_saved_files, dependencies, phase="总装保存后")
                            if save_path:
                                saved_file = Path(save_path)
                                if saved_file.is_symlink() or not saved_file.is_file() or not saved_file.stat().st_size:
                                    raise HTTPException(502, f"SolidWorks 未确认写出可用的文件：{saved_file.name}。")
                                save_digest = digest(saved_file)
                    except HTTPException as exc:
                        failure = exc
                        if (ask_repair or name != "create_sketch" or not re.search(
                                r"Failed to select plane:.*not found in the document", str(exc.detail), re.I)):
                            raise
                        with activity("step", "repair_plane"):
                            if not same_document(await inspect_document(), expected):
                                raise HTTPException(409, "活动文档已切换，无法修复基准面。") from exc
                            features = await invoke("list_features", {"input_data": {"max_assembly_depth": 0}},
                                                    document_expected=expected)
                            updated = sketch_plane_repair(step, arguments, exc.detail,
                                                          features.get("features") or [], created_planes)
                            if updated is None:
                                failure = HTTPException(422, f"{exc.detail} 已核对特征树，无法唯一确定目标基准面。")
                                raise failure from exc
                            if not same_document(await inspect_document(), expected):
                                raise HTTPException(409, "重试前活动文档已切换。") from exc
                            validate_arguments(catalog[name], updated)
                            result = await invoke(name, updated, document_expected=expected)
                            repairs.append({"step": step, "reason": str(exc.detail),
                                            "plane": updated.get("input_data", updated)["plane"]})
                    if guarded:
                        with activity("step", "_verify_body_changes"):
                            info = result.get("model_info") or {}
                            if name in CUT_TOOLS and info and result.get("body_report") is not None:
                                if not same_document(info.get("path") or info.get("title"), expected):
                                    raise HTTPException(409, "切除回读的文档与预期不符。")
                                after = measured_bodies(result["body_report"])
                            else:
                                after = await read_bodies()
                            result["body_verification"] = verify_body_change(name, inputs, targets, before, after)
                if reading_source:
                    if not same_document(result.get("assembly_path"), expected):
                        raise HTTPException(409, "无法确认运动总装副本的实例来源。")
                    check_motion_instances(result.get("instances"))
                    initial = stages.restore["instances"] if stages and stages.restore else plan["motionInputs"]
                    require_motion_layout(initial, result["instances"])
                    actual_paths = {PureWindowsPath(item["file_path"]) for item in result["instances"]}
                    if actual_paths != {PureWindowsPath(item["path"]) for item in dependencies}:
                        raise HTTPException(409, "运动总装副本的零件路径与任务单不一致。")
                if name == "add_mate" and plan.get("assemblyDependencies") and not written_outputs:
                    from solidworks_mechanism import inserted_paths, mirrored_limit
                    mismatch = mirrored_limit(result.get("mate") or {}, plan.get("placementTargets", {}),
                                              inserted_paths(operations[:index], results))
                    if mismatch:
                        raise HTTPException(409, "MATE_FAILURE " + json.dumps(mismatch, ensure_ascii=False)
                                            + " 距离限位将组件移到了设计初态的另一侧。")
                verify_feature_change(operation, result, operations[index+1:])
                if normalized_edges:
                    repairs.append({"step": step, "summary": "从已限定实体或面的完整边查询中提取了选择器字符串。"})
                if legacy_body_scope:
                    repairs.append({"step": step, "summary": "核对查询结果及当前模型，已将旧字段转换为唯一实体名称。"})
                if package_paths:
                    data = result.get("data") or {}
                    for key, path in package_paths.items():
                        if (not same_document(data.get(key), str(path)) or path.is_symlink()
                                or not path.is_file() or not path.stat().st_size):
                            raise HTTPException(502, f"SolidWorks 未确认写出可用的文件：{path.name}。")
                    generated_drawings.extend(str(path) for path in package_paths.values())
                if name == "create_reference_plane":
                    plane = result.get("plane")
                    if not isinstance(plane, dict) or not isinstance(plane.get("name"), str) or not plane["name"].strip():
                        raise HTTPException(502, "SolidWorks 没有返回基准面名称，后续步骤无法安全引用。")
                    created_planes[step] = plane["name"]
                if name in DOCUMENT_SWITCHES:
                    previous_document = expected
                    receipt = result.get("data") if name in SAVE_TOOLS else None
                    verified_save = isinstance(receipt, dict) and "saved_document_path" in receipt
                    if verified_save:
                        target = save_path or arguments.get("input_data", arguments).get("file_path") or previous_document
                        if (not target or not PureWindowsPath(target).is_absolute()
                                or not same_document(receipt["saved_document_path"], target)
                                or not same_document(receipt.get("source_document"), previous_document)):
                            raise HTTPException(409, "保存回读的源文档或目标路径与任务记录不符。")
                        target_file = Path(target)
                        if target_file.is_symlink() or not target_file.is_file() or not target_file.stat().st_size:
                            raise HTTPException(502, f"SolidWorks 未确认写出可用的文件：{target_file.name}。")
                        verified_digest = save_digest or digest(target_file)
                    try:
                        active_after = await inspect_document()
                    except HTTPException as error:
                        if not (verified_save and error.status_code == 409):
                            raise
                        active_after = None
                    if verified_save and not same_document(active_after, target):
                        if "activate_document" in catalog:
                            with activity("step", "_restore_saved_document") as event:
                                try:
                                    await invoke("activate_document", {"input_data": {"title_or_path": target}},
                                                 document_expected=active_after)
                                    active_after = await inspect_document()
                                except HTTPException as error:
                                    event.update(status="failed", detail=str(error.detail))
                                    active_after = None
                        if not same_document(active_after, target):
                            raise HTTPException(409, f"文件已写入「{Path(target).name}」，但无法重新激活同一路径的文档。")
                    elif save_path and not (same_document(active_after, previous_document) or same_document(active_after, save_path)):
                        raise HTTPException(409, f"文件已写入「{Path(save_path).name}」，但活动文档路径无法确认。")
                    if verified_save and (target_file.is_symlink() or not target_file.is_file() or digest(target_file) != verified_digest):
                        raise HTTPException(409, f"保存后输出文件已变化：「{target_file.name}」。")
                    if verified_save and target_file.suffix.casefold() in {".sldprt", ".sldasm", ".slddrw"}:
                        saved_model = {"savedModel": str(target_file), "digest": verified_digest}
                        saved_native_paths[str(target_file).casefold()] = (str(target_file), verified_digest)
                    elif save_path and save_digest and Path(save_path).suffix.casefold() in {".sldprt", ".sldasm"}:
                        saved_native_paths[save_path.casefold()] = (save_path, save_digest)
                    if name in SAVE_TOOLS and (verified_save or save_digest is not None):
                        saved_path = target if verified_save else save_path
                        owned_part = document_key in part_documents or PureWindowsPath(previous_document or "") in stage_paths
                        if owned_part and same_document(active_after, saved_path):
                            record_part_path(saved_path)
                    if save_digest is not None:
                        written_outputs[save_path.casefold()] = (document_key, save_digest)
                    expected = active_after
                    if name in {"create_part", "create_assembly", "create_drawing"}:
                        document_key = step
                        if name == "create_part":
                            part_documents.add(step)
                        elif name == "create_assembly":
                            assembly_documents.add(step)
                    elif name == "open_model" and save_path is None:
                        opened_model = result.get("model") or {}
                        opened_path = opened_model.get("path") or ""
                        if opened_model.get("was_open") is False and opened_path.casefold() not in pristine_working_parts:
                            record_part_path(opened_path)
                        if expected and expected.casefold() in written_outputs:
                            document_key = written_outputs[expected.casefold()][0]
                        elif not (geometry_guard and document_key == step):
                            document_key = owned_documents.get(expected.casefold(), step) if expected else None
                    elif name not in SAVE_TOOLS:
                        document_key = owned_documents.get(expected.casefold()) if expected else None
                    if save_path and expected and document_key is None:
                        document_key = step
                        if save_path.casefold() in written_outputs:
                            written_outputs[save_path.casefold()] = (step, written_outputs[save_path.casefold()][1])
                    if expected and document_key is not None:
                        owned_documents[expected.casefold()] = document_key
                    private_document = document_key in part_documents
                    if name not in SAVE_TOOLS:
                        created_planes.clear()
                if name == "open_models":
                    for model in result.get("models", []):
                        if model.get("status") == "success" and model.get("reused") is False:
                            record_part_path(model.get("file_path"))
                if name == "insert_component":
                    record_part_path((result.get("component") or {}).get("file_path"))
                elif name == "insert_components":
                    for component in result.get("components", []):
                        if component.get("status") == "success":
                            record_part_path(component.get("file_path"))
                results[step] = result
                if (can_save_progress and document_key in part_documents
                        and (name in CHECKPOINT_FEATURES or geometry_guard and name in GUARDED_BODY_TOOLS
                             or plan.get("autonomous") and name == "create_part") and expected
                        and not any(path.exists() for path in output_paths.values())):
                    with activity("step", "_save_progress"):
                        if await save_partial_progress(artifact, operations, index + 1, results, created_planes, repairs,
                                                    invoke, inspect_document, expected):
                            saved_count = index + 1
                if on_node:
                    on_node(step, "completed", saved_model)
                if (not stages and on_part_preview
                        and not (name == "add_mate" and (result.get("mate") or {}).get("geometry_moved") is False)
                        and (document_key in part_documents or document_key in assembly_documents
                             or str(expected).lower().endswith((".sldprt", ".sldasm")))):
                    await on_part_preview(client, catalog, name, step, expected)
                index += 1
            except Exception as exc:
                if reading_source:
                    # No writes yet. Release the copy without initiating a modeling repair.
                    raise
                status = exc.status_code if isinstance(exc, HTTPException) else 502
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                if (name in MODEL_CHECK_TOOLS | {"check_drawing"}
                        or (name == "list_components" and step == plan.get("assemblyInventory"))):
                    results[step] = {"status": "error", "verdict": "inconclusive", "message": str(detail)}
                    if on_node:
                        on_node(step, "completed", str(detail))
                    index += 1
                    continue
                if (name == "create_extrusion" and "extrusion" in str(detail).casefold()
                        and intersecting_sketch_contours(operations[:index])):
                    detail = f"{detail} 草图中发现圆与其他轮廓相交。可修剪为一个闭合轮廓，或把中心毂和辐条拆成独立草图与特征。"
                message = f"步骤 {step}（{name}）失败，已完成 {len(results)} 项。{detail}"
                if on_node:
                    on_node(step, "failed", message)
                native_rejection = failure is exc and any(token in str(detail) for token in {
                    "create_revolve": ("neither a sketch line's id", "Failed to select sketch"),
                    "create_cut_revolve": ("neither a sketch line's id", "Failed to select sketch"),
                    "create_cut_extrude": ("Cut preflight: rectangular sketch",),
                    "create_sketch": ("Failed to select plane:",),
                    "create_extrusion": ("Failed to select sketch", "failed BossExtrude CheckFeatureUse (",
                                         "SolidWorks feature count unchanged after failed insertion."),
                    "create_loft": ("Failed to select loft profile sketch", "Failed to select loft guide curve",
                                    "failed the SolidWorks sketch check", "cannot intersect profile",
                                    "SolidWorks feature count unchanged after failed insertion."),
                    "create_reference_plane": ("Failed to select reference plane/face:", "Failed to select axis"),
                    "add_fillet": ("Failed to select edge", "No face passes through"),
                    "add_chamfer": ("Failed to select edge", "No face passes through"),
                }.get(name, ()))
                known_no_write = (document_verified and step not in results and (
                    not write_started or native_rejection
                ))
                repair_context = {
                    "step": step, "index": index, "tool": name, "arguments": arguments, "definition": catalog.get(name),
                    "plannedArguments": operation["arguments"], "knownPlanes": created_planes,
                    "previousFailures": list(previous_failures),
                    "savedThrough": operations[saved_count - 1]["id"] if saved_count else None,
                    "error": message, "design": operation.get("description", ""),
                    "dependencies": plan.get("taskGraph", {}).get(step, []),
                    "completedSteps": list(results), "activeDocument": expected,
                    "writtenOutputs": list(written_outputs), "_catalog": catalog, "_geometry_guard": geometry_guard,
                    "_task": {**plan, "operations": operations}, "_results": results,
                    **({"resultReferenceError": exc.spec,
                        "verifiedResultReference": verified_feature_reference(exc.spec, operations, results)}
                       if isinstance(exc, ResultReferenceError) else {}),
                }
                if ask_repair and not (plan.get("assemblyDependencies") and (name == "add_mate" or name in SAVE_TOOLS)):
                    can_retry_live = known_no_write and not is_transport_error(exc)
                    with activity("step", "_agent_repair_attempt") as event:
                        try:
                            async def inspect_live(sections):
                                readings = {}
                                for section in sections:
                                    query = STAGE_INVENTORY.get(section)
                                    if section == "geometry":
                                        query = ("verify_model", {"input_data": {}}, ("measured",), None)
                                    if query and query[0] in catalog:
                                        try:
                                            value, count = await read_checkpoint_section(client, tool, expected, section, query,
                                                                                        wait_seconds=12)
                                            readings[section] = {"items": value, "count": count}
                                        except (HTTPException, TimeoutError, ConnectionError, EOFError) as error:
                                            readings[section] = {"error": getattr(error, "detail", str(error))}
                                return readings

                            if on_node:
                                on_node(step, "repairing", message)
                            proposal = await ask_repair({
                                **repair_context, "recoveryMode": "live" if can_retry_live else "diagnosis",
                                **({"_inspect_live": inspect_live} if expected else {}),
                            })
                            if isinstance(proposal, dict) and proposal.get("edits") and can_retry_live and not proposal.get("blocked_on"):
                                if not same_document(await inspect_document(), expected):
                                    if on_node:
                                        on_node(step, "repair_draft", {**proposal, "blocked_on": "执行前活动文档已切换。"})
                                    raise HTTPException(409, "活动文档已切换。")
                                updated = revise_pending_operations(
                                    operations, index, proposal["edits"], catalog, output_paths,
                                    graph=plan["taskGraph"], geometry_guard=geometry_guard,
                                )
                                if updated[index]["id"] == step and any(row["step"] == step and row["tool"] == updated[index]["tool"]
                                       and row["arguments"] == updated[index]["arguments"] for row in previous_failures):
                                    raise HTTPException(422, "已尝试过相同的修订。")
                                previous_failures.append({"step": step, "tool": name,
                                                          "arguments": operation["arguments"], "error": message})
                                apply_pending_operations(plan, index, updated, on_node, proposal["reason"])
                                repairs.append({"step": step, "summary": proposal["reason"]})
                                event["detail"] = proposal["reason"]
                                continue
                            if isinstance(proposal, dict) and proposal.get("edits"):
                                if on_node:
                                    on_node(step, "repair_draft", proposal)
                                message += f" 已生成修复任务草案。执行前需核对：{proposal.get('blocked_on') or '目标文档和写入状态'}。"
                            elif isinstance(proposal, dict) and proposal.get("unable"):
                                message += f" 修复智能体判断：{proposal['unable']}"
                            else:
                                message += " 修复智能体未返回可执行的修订。"
                            event.update(status="failed", detail=message)
                        except (HTTPException, ValueError, TypeError) as error:
                            message += f" 修复建议未能执行：{getattr(error, 'detail', str(error))}"
                            event.update(status="failed", detail=message)
                discarded_assembly = False
                if (geometry_guard and private_document and expected) or (
                        plan.get("assemblyDependencies") and expected and document_key in assembly_documents
                        and not PureWindowsPath(expected).is_absolute()):
                    try:
                        with activity("step", "_discard_unverified_model"):
                            if not same_document(await read_active_document(wait_seconds=8), expected):
                                raise HTTPException(409, "活动文档已切换。")
                            check_result(await tool(client, "close_model", wait_seconds=8, input_data={"save": False}))
                        discarded_assembly = bool(plan.get("assemblyDependencies") and document_key in assembly_documents
                                                  and not written_outputs and not PureWindowsPath(expected).is_absolute())
                        message += "未验收的工作副本已关闭。"
                    except Exception:
                        message += "未验收的工作副本未发布。SolidWorks 窗口可能仍有该副本，请勿保存。"
                if on_node:
                    on_node(step, "failed", message)
                if discarded_assembly:
                    raise AssemblyDraftDiscarded(status, message) from exc
                raise HTTPException(status, message) from exc
            if stages and reading_source:
                if stages.restore:
                    index = stages.resume(result["instances"], await read_drive_inventory(),
                                          results, created_drives, on_node)
                if on_part_preview:
                    source_pose = stages.source_pose(result["instances"])
                    await on_part_preview(client, catalog, "motion_source" if source_pose else "motion_stage",
                                          "初始总装" if source_pose else "恢复总装", expected)
            elif stages and index in stages.ends:
                title = stages.ends[index]
                with activity("step", "_motion_stage"):
                    moved = await stages.finish(index, expected, invoke, read_drive_inventory, results,
                                                inspect_document)
                if on_node:
                    on_node(None, "stage", {"name": title, "completed": index})
                if moved and on_part_preview:
                    mode = "motion_source" if stages.source_pose(stages.last) else "motion_stage"
                    await on_part_preview(client, catalog, mode, title, expected)
        files = list(dict.fromkeys([str(path) for path in output_paths.values() if path.exists()] + generated_drawings))
        missing = [name for name, path in output_paths.items() if not path.exists()]
        if missing:
            raise HTTPException(502, "已执行的操作没有生成声明的输出：" + "、".join(missing))
        checkpoint = None
        if name := plan.get("checkpointFile"):
            path = output_paths[name]
            if not path.is_file() or not path.stat().st_size:
                raise HTTPException(502, "阶段模型为空或无法读取。")
            checkpoint = {"path": str(path), "digest": digest(path)}
            with activity("step", "_verify_checkpoint"):
                async with checkpoint_copy(checkpoint, artifact.parent, client, tool) as copy:
                    for section, query in STAGE_INVENTORY.items():
                        if query[0] not in catalog:
                            continue
                        try:
                            reading = await read_checkpoint_section(client, tool, copy, section, query, wait_seconds=12)
                        except (HTTPException, TimeoutError, ConnectionError, EOFError) as exc:
                            # Capture is best-effort; the verified file can be inspected on demand.
                            if (isinstance(exc, (TimeoutError, ConnectionError, EOFError)) or is_transport_error(exc)
                                    or isinstance(exc, HTTPException) and exc.status_code in {409, 504}):
                                break
                            continue
                        await asyncio.to_thread(save_inventory, checkpoint, artifact.parent, section, reading)
        verify_final = plan.get("verifyFinalModel", True) and is_final_delivery_stage(plan)
        bindings = [rule for rule in plan.get("acceptanceRules", ()) if not rule.get("manualReview")]
        models = {path: checksum for path, checksum in saved_native_paths.values()
                  if Path(path).suffix.casefold() in {".sldprt", ".sldasm"}}
        assemblies = [path for path in models if Path(path).suffix.casefold() == ".sldasm"]
        primary = next(reversed(assemblies or list(models)), None)
        inventory = results.get(plan.get("assemblyInventory"), {})
        if (dependencies and primary in assemblies and
                any(item.get("dirty") for item in inventory.get("instances", []))):
            # A silent assembly save intentionally leaves modified in-memory components unsaved.
            # Release only our new assembly so the inspection copy resolves parts from disk.
            if (document_key not in assembly_documents or primary.casefold() not in written_outputs
                    or written_outputs[primary.casefold()][0] != document_key
                    or not same_document(inventory.get("assembly_path"), primary)
                    or not same_document(await inspect_document(), primary)):
                raise HTTPException(409, "无法确认本次新建的总装，已停止释放引用。")
            await asyncio.to_thread(verify_saved_files, [{"path": primary, "digest": models[primary]}, *dependencies])
            check_result(await tool(client, "close_model", input_data={"save": False}, wait_seconds=30))
            if same_document(await inspect_document(), primary):
                raise HTTPException(409, "总装仍在占用未保存的零件，无法从磁盘核验。")
            inventory["requiresDiskCheck"] = True
        aliases = {name.casefold(): str(path) for name, path in output_paths.items() if str(path) in models}
        aliases.update((Path(path).name.casefold(), path) for path in models)
        targets = {primary: []} if verify_final else {}
        for rule in bindings:
            output = rule.get("output")
            target = aliases.get(output.casefold()) if output else (primary if len(models) == 1 else None)
            targets.setdefault(target, []).append(rule)

        snapshot_targets = [path for path in files if path in models] if snapshot_artifact and "export_image" in catalog else []
        deferred = []
        if (is_part_batch(plan) or plan.get("deferPartReview")) and models and not assemblies and not inventory.get("requiresDiskCheck"):
            await asyncio.to_thread(verify_saved_files, [{"path": p, "digest": d} for p, d in models.items()])
            for target in dict.fromkeys([*targets, *snapshot_targets]):
                verify = verify_final and target == primary
                deferred.append({"path": target, "rules": targets.get(target, []), "verify": verify,
                                 "inputs": (plan.get("finalVerification") or {}) if verify else {},
                                 "snapshot": target in snapshot_targets})
            targets, snapshot_targets = {}, []
        if targets:
            await phase("verifying")
        disk_targets = [primary] if inventory.get("requiresDiskCheck") else []
        for target in dict.fromkeys([*targets, *snapshot_targets, *disk_targets]):
            checking = target in targets
            rules = targets.get(target, [])
            native_inputs = dict(plan.get("finalVerification") or {}) if verify_final and target == primary else {}
            if verify_final and target == primary and target in assemblies:
                native_inputs.setdefault("no_interference", True)
            label = Path(target).name if target else (rules[0].get("output") if len(rules) == 1 else None)
            evidence = {"path": target, "digest": models[target], "method": "saved_copy"} if target else None
            reading = {"status": "error", "verdict": "inconclusive"}
            if checking and on_verification:
                on_verification(f"正在核对 {label or '保存的模型'} · {len(final_checks)+1}/{len(targets)}", final_checks)
            with activity("step", "_final_model_check" if checking else "_model_snapshot") as event:
                try:
                    if not target:
                        raise HTTPException(422, "无法将验收规则匹配到本次保存的唯一零件或装配体。")
                    if not {"open_model", "close_model", "list_open_documents"} <= catalog.keys():
                        raise HTTPException(503, "当前 SolidWorks 连接无法独立打开并关闭验收副本。")
                    previous = await inspect_document()
                    if target in assemblies and dependencies:
                        evidence["dependencies"] = dependencies
                        await asyncio.to_thread(check_inventory_version, evidence)
                    try:
                        async with checkpoint_copy(evidence, artifact.parent, client, tool, read_only=True,
                                                   close_detached=True, current_client=lambda: client) as copy:
                            async def read_copy(name, arguments):
                                if name not in catalog:
                                    raise HTTPException(503, f"当前 SolidWorks 连接未提供 {name}。")
                                if not same_document(await inspect_document(), str(copy)):
                                    raise HTTPException(409, "验收期间活动文档已离开成果副本。")
                                result = await invoke(name, arguments, document_expected=str(copy))
                                if not same_document(await inspect_document(), str(copy)):
                                    raise HTTPException(409, "验收期间活动文档已离开成果副本。")
                                return result

                            if target == primary and inventory.get("requiresDiskCheck"):
                                disk = await read_copy("list_components", {})
                                if not same_document(disk.get("assembly_path"), str(copy)):
                                    raise HTTPException(409, "引用回读的文档与只读总装副本不一致。")
                                inventory["diskInstances"] = disk.get("instances", [])
                            if target in snapshot_targets:
                                async def export_snapshot(inputs):
                                    if not same_document(await read_active_document(wait_seconds=5), str(copy)):
                                        raise HTTPException(409, "活动文档已离开成果副本。")
                                    check_result(await tool(client, "export_image", wait_seconds=15, input_data=inputs))
                                    if not same_document(await read_active_document(wait_seconds=5), str(copy)):
                                        raise HTTPException(409, "活动文档已离开成果副本。")

                                if await capture_model_snapshot(snapshot_artifact, models[target], export_snapshot):
                                    model_snapshots[target] = models[target]
                            reading, measured = await read_saved_checks(
                                read_copy, verify_final and target == primary, native_inputs, rules)
                            await asyncio.to_thread(verified_checkpoint_path, {**evidence, "path": str(copy)})
                        await asyncio.to_thread(check_inventory_version, evidence)
                        if measured and Path(target).suffix.casefold() == ".sldprt":
                            await asyncio.to_thread(save_inventory, evidence, artifact.parent,
                                                    ("geometry", None), (measured, len(measured)))
                    finally:
                        current = await inspect_document()
                        if previous and not same_document(current, previous) and "activate_document" in catalog:
                            await invoke("activate_document", {"input_data": {"title_or_path": previous}},
                                         document_expected=current)
                except Exception as error:
                    detail = str(getattr(error, "detail", error))
                    event.update(status="failed", detail=detail)
                    reading = {"status": "error", "verdict": "inconclusive", "message": detail,
                               "checks": [expectation_result(row, detail=row.get("unresolved") or detail) for row in rules],
                               "requested": native_inputs}
            if checking:
                final_checks.append({"step": "最终验收", "tool": "verify_model", "result": reading,
                                     **({"document": label} if label else {}),
                                     **({"evidence": evidence} if evidence else {})})
                if on_verification:
                    on_verification(f"已核对 {len(final_checks)}/{len(targets)} 个模型", final_checks)
        checks = [results[row["id"]] for row in operations if row["tool"] in {
            "verify_model", "check_drawing", "generate_drawing_package",
        }]
        checks.extend(entry["result"] for entry in final_checks)
        if initial_paths is not None and stage_paths and stage_checks_passed(checks):
            with activity("step", "_close_stage_parts") as event:
                cleanup = await close_stage_parts(client, tool, initial_paths, stage_paths)
                event["detail"] = f"已收起 {sum(row['window'] in {'closed', 'hidden'} for row in cleanup)} 个零件窗口。"
    model_checks = final_checks
    drawing_checks = []
    for row in operations:
        result = results[row["id"]]
        if row["tool"] in {"generate_drawing_package", "auto_dimension_view", "create_technical_drawing"}:
            data = result.get("data") or {}
            dimensions = data if row["tool"] == "auto_dimension_view" else data.get("dimensions") or {}
            if isinstance(dimensions, dict) and dimensions.get("method") == "assembly":
                drawing_checks.append({"step": row["id"], "assemblyDimensions": dimensions["views"],
                                       "supplement": dimensions.get("supplement")})
        if row["tool"] == "check_drawing":
            drawing_checks.append({"step": row["id"], **{key: result[key] for key in (
                "status", "message", "passed", "errors", "warnings", "findings"
            ) if key in result}})
        elif row["tool"] == "generate_drawing_package":
            if overlap := (result.get("data") or {}).get("overlap_check"):
                drawing_checks.append({"step": row["id"], "overlap": overlap})
    locators = feature_locators(operations, results, files, models)
    drive_receipt = {"driveMates": drive_mates} if "driveBindings" in plan else {}
    report = {"workflow": "solidworks_mcp", **drive_receipt, "steps": [
        {"id": row["id"], "tool": row["tool"], "result": results[row["id"]]} for row in operations
    ], "files": files, "repairs": repairs, "modelChecks": model_checks, "drawingChecks": drawing_checks,
        **({"modelSnapshots": model_snapshots} if model_snapshots else {}),
        **({"modelVersions": models} if models else {}),
        **({"featureLocators": locators} if locators else {}),
        **({"closedPartWindows": cleanup} if cleanup else {})}
    pending = artifact.with_suffix(".pending")
    pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    pending.replace(artifact)
    verifications = [{"step": row["id"], **measurement} for row in operations
                     if (measurement := results[row["id"]].get("body_verification"))]
    primary = primary_solidworks_file(files)
    return {"workflow": "solidworks_mcp", **drive_receipt, "stepCount": len(results), "files": files,
            **({"primaryFile": str(primary)} if primary else {}),
            "repairs": repairs, **({"checkpoint": checkpoint} if checkpoint else {}),
            **({"modelChecks": model_checks} if model_checks else {}),
            **({"modelSnapshots": model_snapshots} if model_snapshots else {}),
            **({"modelVersions": models} if models else {}),
            **({"featureLocators": locators} if locators else {}),
            **({"drawingChecks": drawing_checks} if drawing_checks else {}),
            **({"closedPartWindows": cleanup} if cleanup else {}),
            **({"deferredPartReview": deferred} if deferred else {}),
            **({"bodyVerifications": verifications} if verifications else {})}
