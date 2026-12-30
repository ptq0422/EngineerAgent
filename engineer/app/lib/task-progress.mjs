export function hasDesignMotion(task) {
  const result = task?.result;
  const placement = result?.assemblyPlacement;
  return Boolean(task?.status === "completed" && task.plan?.motionTask?.mechanism?.joints?.length &&
    task.plan.parallelBuild?.assembly?.motions?.length && placement?.instances?.length && !placement.staticOnly &&
    result.modelDelivery?.digest && result.modelDelivery.digest === result.assemblyReference?.digest);
}

export function nativeMotionRuns(task) {
  const result = task?.result;
  const preview = result?.nativePreview;
  if (!preview?.snapshot || preview.snapshot !== result.assemblyReference?.digest) return [];
  return preview.runs || [];
}

export function hasNativeMotion(task) {
  return hasDesignMotion(task) || nativeMotionRuns(task).some(run => run.driver && run.frames?.length > 1);
}

export function deliveredModelFile(task, part, resultFiles) {
  if (task.status !== "completed" || !task.result) return;
  const files = resultFiles.filter(file => ["sldprt", "sldasm"].includes(file.kind));
  if (part.id === "_model") return files[0];
  const kind = part.id === "_assembly" ? "sldasm" : "sldprt";
  const state = task.parallelProgress?.[part.id];
  const normalize = path => path.replaceAll("\\", "/").toLowerCase();
  const candidates = files.filter(file => file.kind === kind);
  if (state?.savedPath) return candidates.find(file => normalize(file.path) === normalize(state.savedPath));
  // Older tasks may only identify a part by filename. Never guess between duplicates.
  const matches = candidates.filter(file => normalize(file.name) === normalize(state?.filename || part.filename || ""));
  if (matches.length === 1) return matches[0];
}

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

export function isStaticAssembly(task) {
  return task.plan?.stageKind === "static" && !task.plan.motionTask;
}

export function taskState(task) {
  const { status } = task;
  if (replanningUnit(task)) return { label: "重新规划中", tone: "brand", icon: "spinner" };
  if (task.continuation?.status === "failed" && (task.continuation.retryUnit || status === "completed"))
    return { label: task.continuation.retryUnit ? "重试规划失败" : "续建规划失败", tone: "danger", icon: "alert" };
  if (task.reportOutdated) return { label: "旧版报告", tone: "neutral", icon: "clock" };
  if (status === "completed" && task.result?.saveError) return { label: "保存异常", tone: "warning", icon: "alert" };
  if (status === "completed" && task.result?.diagnosticOnly)
    return { label: "诊断完成", tone: "neutral", icon: "task" };
  const acceptance = status === "completed" && task.result?.projectAcceptance?.status;
  if (acceptance === "failed")
    return { label: "验收未通过", tone: "danger", icon: "alert" };
  if (acceptance === "incomplete")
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

function continuationChain(taskId, tasksById) {
  const chain = [];
  let task = tasksById.get(taskId);
  const visited = new Set();
  while (["solidworks", "solidworks_mcp"].includes(task?.kind)) {
    chain.push(task);
    visited.add(task.id);
    const next = tasksById.get(task.continuation?.taskId);
    if (next?.kind !== "solidworks_mcp" || next.thread !== task.thread || visited.has(next.id)) break;
    task = next;
  }
  return chain.length ? chain : task ? [task] : [];
}

export function currentTask(taskId, tasksById) {
  return continuationChain(taskId, tasksById).at(-1);
}

// Keep the most recent attempt within a batch, without replacing earlier batches.
export function messageBatches(taskId, tasksById) {
  const chain = continuationChain(taskId, tasksById);
  const latest = chain.at(-1);
  const delivery = latest?.plan?.deliveryId;
  if (!delivery || !(latest.plan.deliveryProgress?.titles?.length > 1)) return latest ? [latest] : [];
  const batches = new Map();
  for (const task of chain) {
    const stage = task.plan?.deliveryProgress?.current;
    if (task.plan?.deliveryId === delivery && Number.isInteger(stage)) batches.set(stage, task);
  }
  return [...batches.values()];
}

export function replanningUnit(task) {
  return task.continuation?.status === "planning" ? task.continuation.retryUnit : null;
}

export function retryRequest(task, unit) {
  if (!["solidworks", "solidworks_mcp"].includes(task.kind) ||
      !task.solidworksRetryTargets?.includes(unit) || task.outdated || task.dependencyPending ||
      task.projectSuccessor || task.continuation?.taskId || ["planning", "queued"].includes(task.continuation?.status)) return null;
  return { action: "retry", task_id: task.id, thread_id: task.thread, revision: task.revision,
    version: task.attempt ?? 0, retry_unit: unit, retry_generation:
      (task.status === "executing" ? task.parallelProgress?.[unit] : task)?.retryGeneration ?? 0 };
}

export function visibleParallelProgress(task) {
  const progress = task.parallelProgress || {};
  const unit = replanningUnit(task);
  if (!unit) return progress;
  return { ...progress, _assembly: { status: "waiting" },
    [unit]: { status: "planning" } };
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
