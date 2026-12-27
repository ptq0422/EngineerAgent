import { solidWorksToolLabel } from "./solidworks-review";

const phases = [
  [/drawing|_view|_bom|balloon|dimension_table/, "制作工程图"],
  [/check_interference|verify_model|check_surface|inspect_geometry/, "检查模型质量"],
  [/save_|export_|render_|close_model/, "整理设计成果"],
  [/assembly|component|mate/, "装配与定位"],
  [/section_profiles|spline|surface|loft|knit|reference_plane/, "构建截面与曲面"],
  [/cut_|hole|slot/, "加工孔槽与开口"],
  [/fillet|chamfer|appearance|pattern_|mirror_/, "完善形状与细节"],
  [/^(list_|inspect_|get_|open_|activate_|transform_)/, "核对模型与基准"],
  [/sketch|^add_/, "绘制设计轮廓"],
];

function phaseAt(ops, index) {
  const op = ops[index];
  if (op?.phase?.trim()) return op.phase.trim().replace(/^正在\s*/, "");
  const label = solidWorksToolLabel(op?.tool) || phases.find(([pattern]) => pattern.test(op?.tool))?.[1] || "构建实体";
  for (let i = index; i >= 0; i--) {
    const row = ops[i];
    if (/^(open_|activate_|close_|create_drawing)/.test(row.tool)) break;
    if (!["create_part", "create_assembly"].includes(row.tool)) continue;
    const name = row.arguments?.input_data?.name;
    if (typeof name === "string" && name.trim()) return name.trim() + " · " + label;
    break;
  }
  return label;
}

export function designProgress(task) {
  const plan = task.plan || {};
  const ops = plan.operations || [];
  const states = task.nodeStates || {};
  const planning = task.continuation?.status === "planning";
  const finished = task.status === "completed";
  const segment = plan.deliveryProgress;
  const stage = segment?.titles?.[segment.current - 1];
  const done = finished ? ops.length : ops.filter(op => states[op.id]?.status === "completed").length;
  const active = ops.findIndex(op => ["running", "repairing", "failed"].includes(states[op.id]?.status));
  const current = active >= 0 ? active : ops.findIndex(op => states[op.id]?.status !== "completed");
  let label = current >= 0 ? phaseAt(ops, current) : "整理成果与检查记录";
  if (planning) label = finished ? "规划下一阶段" : "分析原因并规划续建";
  else if (task.status === "queued") label = task.dependencyPending ? "等待前置任务" : "准备建模环境";
  else if (task.status === "verifying") label = "检查交付成果";
  else if (states[ops[current]?.id]?.status === "repairing") label = "调整建模方案";
  else if (finished) label = "已完成";
  return {
    label, done, total: ops.length, planning,
    percent: ops.length ? Math.floor(done * 100 / ops.length) : null,
    context: stage ? "阶段 " + segment.current + "/" + segment.titles.length + " · " + stage : plan.outputTitle || "SolidWorks",
  };
}

export function liveDesign(tasks) {
  const models = tasks.filter(task => task.kind === "solidworks_mcp");
  return models.find(task => ["executing", "verifying"].includes(task.status))
    || models.find(task => task.continuation?.status === "planning")
    || models.find(task => task.status === "queued");
}
