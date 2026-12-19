import { reviewed } from "../lib/task-progress.mjs";

// A saved file can still contain failed layout checks or unverified requirements.
export function cadDelivery(task, rows) {
  if (task.status !== "completed" || !["create", "modify"].includes(task.kind)) return null;
  const result = task.result ?? {};
  const checks = result.requirements ?? [];
  const layouts = checks.filter(c => c.kind === "annotation_check");
  const layoutIssues = layouts.filter(c => c.passed === false)
    .flatMap(c => Array.isArray(c.actual) ? c.actual : [c.actual || "标注检查未通过"]);
  const layoutPending = layouts.filter(c => c.passed == null)
    .flatMap(c => [c.actual ?? "缺少检查结果"].flat().map(text => [c.target, text].filter(Boolean).join(" · ")));
  const evidence = result.requestEvidence?.rows ?? [];
  const pending = rows.filter(row => row.status === "pending").length;
  const failed = rows.filter(row => row.status === "failed").length;
  const open = evidence.filter(row => !["已核实", "历史版本", "已撤销", "撤销指令", "设计自由度"].includes(row.status));
  const conflict = failed || layoutIssues.length || open.some(row => row.status === "冲突")
    || (result.revisionComparison && result.revisionComparison.status !== "passed");
  const incomplete = pending || open.length || !rows.length || !layouts.length || !evidence.length
    || layouts.some(c => c.passed !== true) || task.plan.requestContract?.inheritedMissing
    || (task.plan.revisionCheck && !result.revisionComparison);
  const title = !result.verified ? "缺少保存回读确认" : reviewed(task)
    ? conflict ? "已知悉问题，仍需修订" : "已人工复核"
    : conflict ? "已生成，需修订"
    : incomplete ? "已生成，需复核" : "已记录的检查均通过";
  return { title, conflict, incomplete: Boolean(incomplete), layoutIssues, layoutPending, open: open.length, pending, failed, total: evidence.length,
    layout: !layouts.length ? "无记录" : layoutIssues.length ? `${layoutIssues.length} 条冲突`
      : layouts.every(c => c.passed === true) ? "通过" : "待核对" };
}
