export const taskLabels = {
  superseded: "已由新任务接续", awaiting_input: "待补充", awaiting_confirmation: "待确认",
  queued: "排队中", executing: "执行中", verifying: "校验中", completed: "已完成",
  failed: "失败", interrupted: "中断待核对",
};

export function reviewed(task) {
  const receipt = task.cadReviewReceipt;
  return task.status === "completed" && ["create", "modify"].includes(task.kind) && task.result?.verified &&
    receipt?.cadId && receipt.cadId === task.result.cadId && receipt.revision === task.revision;
}

export function unresolvedRequirements(task) {
  if (task.status !== "completed" || !["create", "modify"].includes(task.kind) || reviewed(task)) return [];
  return (task.result?.requirements ?? []).filter(item => item.passed !== true);
}

export function taskState(task) {
  const { status } = task;
  if (task.reportOutdated) return { label: "旧版报告", tone: "neutral", icon: "clock" };
  if (status === "completed" && task.result?.saveError) return { label: "保存异常", tone: "warning", icon: "alert" };
  if (status === "completed" && task.result?.diagnosticOnly)
    return { label: "诊断完成", tone: "neutral", icon: "task" };
  if (status === "completed" && task.result?.projectAcceptance?.status === "failed")
    return { label: "验收未通过", tone: "danger", icon: "alert" };
  if (status === "completed" && task.result?.projectAcceptance?.status === "incomplete")
    return { label: "验收待复核", tone: "warning", icon: "alert" };
  if (reviewed(task)) return { label: task.result.requirements?.some(item => item.passed === false)
    ? "已知悉问题" : "已人工复核", tone: "neutral", icon: "check" };
  if (unresolvedRequirements(task).length) return { label: "验收待处理", tone: "warning", icon: "alert" };
  if (task.stopRequestedAt && status === "interrupted") return { label: "已停止", tone: "neutral", icon: "stop" };
  if (task.stopRequestedAt && ["queued", "executing", "verifying"].includes(status))
    return { label: "正在停止", tone: "neutral", icon: "spinner" };
  const label = taskLabels[status] || status;
  if (status === "completed") return { label, tone: "success", icon: "check" };
  if (["awaiting_confirmation", "awaiting_input"].includes(status)) return { label, tone: "warning", icon: "clock" };
  if (["failed", "interrupted"].includes(status)) {
    // 失败后已生成续建（或正在规划）时，本任务实际会被续建重试；自动续建失败则仍显示失败。
    if (["planning", "queued"].includes(task.continuation?.status))
      return { label: "重试", tone: "warning", icon: "refresh" };
    return { label, tone: "danger", icon: "alert" };
  }
  if (["executing", "verifying", "queued"].includes(status)) return { label, tone: "brand", icon: "spinner" };
  return { label, tone: "neutral" };
}

export function currentTask(taskId, tasksById) {
  let task = tasksById.get(taskId);
  const visited = new Set();
  while (task?.kind === "solidworks_mcp") {
    visited.add(task.id);
    const next = tasksById.get(task.continuation?.taskId);
    if (!next || next.kind !== task.kind || next.thread !== task.thread || visited.has(next.id)) break;
    task = next;
  }
  return task;
}

export function solidWorksAcceptanceState(row) {
  if (row.status) return row.status;
  if (row.passed === true) return "passed";
  return row.passed === false && row.actual != null && !row.detail ? "failed" : "missing";
}

export function solidWorksAssemblyChecks(task) {
  const name = task.plan?.parallelBuild?.assembly?.filename?.toLowerCase();
  if (!task.plan?.parallelBuild) {
    return (task.result?.modelChecks ?? []).filter(({ result }) =>
      result?.checks?.length || ["fail", "failed", "inconclusive"].includes(result?.verdict));
  }
  if (!name) return [];
  return (task.result?.modelChecks ?? []).filter(entry =>
    entry.document?.toLowerCase() === name || entry.step === "总装引用检查");
}

// A retry starts a fresh execution. The plan belongs to the task, not to an attempt.
export function taskStages({ status, events = [], result }) {
  const latestQueue = events.findLastIndex(event => event.status === "queued");
  const attemptEvents = events.slice(Math.max(0, latestQueue));
  const seen = new Set(attemptEvents.map(event => event.status));
  seen.add(status);
  const completed = status === "completed";
  const verifying = seen.has("verifying");
  const executing = seen.has("queued") || seen.has("executing");
  const failed = status === "failed" || status === "interrupted";
  // A shortened history can omit the plan event. Never show a second running step.
  const states = [status === "awaiting_input" ? "pending" : "done", "pending", "pending", "pending"];
  if (["superseded", "awaiting_confirmation", "awaiting_input"].includes(status)) return { states, attemptEvents };
  if (completed) {
    states.fill("done");
    if (result?.saveError) states[3] = "failed";
  } else if (verifying) {
    states[1] = "done";
    states[2] = failed ? "failed" : "running";
  } else if (executing) states[1] = failed ? "failed" : "running";
  else if (failed) states[0] = "failed";
  return { states, attemptEvents };
}

// Older replies only have a message-level cadId. Match it once, without assigning
// the same file or its verification data to unrelated tasks in a batch.
export function drawingOwner(tasks, cadId) {
  const completed = tasks.filter(item => item.status === "completed" && ["create", "modify"].includes(item.kind));
  if (completed.length === 1 && (!cadId || !completed[0].result?.cadId)) return completed[0];
  if (cadId) return completed.find(item => item.result?.cadId === cadId);
}
