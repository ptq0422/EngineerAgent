const preparation = new Set(["open_model", "activate_document", "close_model", "exit_sketch", "set_selection",
  "clear_selection", "set_point_marks", "rebuild_model", "save_file", "save_part", "save_as", "save_assembly",
  "create_bounding_box"]);

const labels = {
  save_file: "保存文件", save_part: "保存零件", save_as: "另存为", open_model: "打开模型",
  activate_document: "激活文档", close_model: "关闭模型", exit_sketch: "退出草图", rebuild_model: "重建模型",
  list_bodies: "读取实体", verify_model: "验证模型", add_arc: "绘制圆弧", add_ellipse: "绘制椭圆",
  add_slot: "绘制槽口", add_polygon: "绘制多边形", create_axis: "建立基准轴",
  create_reference_point: "建立基准点", create_coordinate_system: "创建坐标系", create_helix: "创建螺旋线",
  create_cut_sweep: "扫描切除", create_shell: "抽壳", add_draft: "拔模", create_rib: "创建筋板",
  create_base_flange: "创建基体法兰", add_edge_flange: "添加边线法兰", create_sketched_bend: "创建草图折弯",
  set_flat_pattern: "设置展开状态", add_cosmetic_thread: "添加装饰螺纹", set_material: "设置材料",
  set_custom_property: "设置自定义属性", set_equation: "设置方程式", set_units: "设置单位",
  delete_feature: "删除特征", suppress_feature: "设置特征抑制状态", rename_feature: "重命名特征",
  add_equation_curve: "绘制方程式曲线", add_centerline: "绘制中心线", add_sketch_text: "添加草图文字",
  set_sketch_text: "修改草图文字", add_sketch_constraint: "添加草图约束", add_sketch_dimension: "标注草图尺寸",
  sketch_linear_pattern: "草图线性阵列", sketch_circular_pattern: "草图圆周阵列", sketch_mirror: "镜像草图",
  sketch_offset: "偏移草图", sketch_convert_entities: "转换实体引用", add_sketch_fillet: "草图圆角",
  add_sketch_chamfer: "草图倒角", sketch_trim: "剪裁草图", sketch_extend: "延伸草图",
  set_construction_geometry: "设置构造几何线",
  add_sketch_entities: "批量绘制草图", create_extruded_profile: "绘制轮廓并拉伸", create_cut_profile: "绘制轮廓并切除",
  create_hole_group: "创建孔组", apply_fillets: "分组倒圆角", create_section_profiles: "创建截面组",
  inspect_geometry: "核对实体与拓扑", inspect_model_state: "核对模型状态", list_ray_hits_batch: "批量检测射线",
  create_part: "创建零件文档", create_sketch: "建立草图", create_reference_plane: "建立基准面",
  add_circle: "绘制圆", add_circles: "绘制圆孔轮廓", add_line: "绘制轮廓线", add_spline: "绘制样条曲线",
  add_rectangle: "绘制矩形轮廓", create_extrusion: "拉伸生成实体", create_cut_extrude: "拉伸切除材料",
  create_revolve: "旋转生成实体", create_sweep: "沿路径扫掠", create_loft: "放样生成实体",
  add_fillet: "创建圆角", add_chamfer: "创建倒角", create_hole: "创建孔特征",
  move_copy_body: "移动或复制实体",
  pattern_circular: "创建圆周阵列", pattern_linear: "创建线性阵列", mirror_feature: "镜像特征",
  set_appearance: "设置外观", set_dimension: "修改模型尺寸", create_bounding_box: "添加包围盒特征",
};

export function solidWorksToolLabel(tool) {
  return Object.hasOwn(labels, tool) ? labels[tool] : null;
}

export function solidWorksReviewSteps(plan) {
  const operations = plan.reviewSteps ?? (plan.operations ?? []).filter(({ tool }) =>
    !preparation.has(tool) && !/^(list|get|measure|inspect|find|select|check|verify)_/.test(tool));
  const native = new Map((plan.operations ?? []).map(operation => [operation.id, operation.arguments]));
  return operations.map(operation => {
    const args = native.get(operation.id);
    const bodies = args?.input_data?.feature?.bodies ?? (args?.input_data ?? args)?.bodies;
    const guard = plan.geometryGuard && ["create_cut_extrude", "create_cut_profile", "create_hole_group", "move_copy_body"].includes(operation.tool);
    const names = Array.isArray(bodies) && bodies.every(body => typeof body === "string") ? bodies.join("、") : "";
    const detail = guard && (names ? `目标实体：${names}，其余实体受保护` : "执行前核对目标实体，保护其余实体");
    const toolName = solidWorksToolLabel(operation.tool) || operation.tool;
    const title = operation.description?.trim() || toolName;
    return [operation.id, title, detail || (title !== toolName ? toolName : null)];
  });
}

export function solidWorksFirstFailure(task) {
  if (task.kind !== "solidworks_mcp" || task.status !== "failed") return null;
  const failed = task.plan?.operations?.find(({ id }) => task.nodeStates?.[id]?.status === "failed");
  const state = failed && task.nodeStates[failed.id];
  return state?.firstFailure || state?.detail || null;
}
