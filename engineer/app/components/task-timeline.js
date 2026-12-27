"use client";

import Icon from "./ui-icon";
import { TaskExecutionTime } from "./engineering-time";
import { AcceptanceButton, SolidWorksLiveButton } from "./solidworks-result";
import { AcceptanceProgress, hasTaskAcceptance } from "./task-acceptance";
import { solidWorksReviewSteps } from "../lib/solidworks-review";
import SolidWorksParallelProgress from "./solidworks-parallel-progress";
import { designProgress } from "../lib/design-progress";
import TaskStatus from "./task-status";
import Button from "./ui/button";
import { replanningUnit, taskStages, unresolvedRequirements } from "../lib/task-progress.mjs";
import SolidWorksRetry from "./solidworks-retry";

const kindLabels = { create: "生成图纸", modify: "修改图纸", wps: "生成文档", solidworks: "生成 SolidWorks 零件", solidworks_mcp: "执行 SolidWorks MCP", cad_component: "创建项目组件" };

const steps = [
  { key: "analyze", title: "需求分析" },
  { key: "generate", title: "生成图纸" },
  { key: "verify", title: "图纸检查" },
  { key: "export", title: "导出文件" },
];

const stepStatuses = {
  analyze: ["awaiting_confirmation", "awaiting_input"],
  generate: ["queued", "executing"],
  verify: ["verifying"],
  export: ["completed"],
};

// 阶段状态只由真实事件推导：没发生过的阶段保持 pending，不做乐观填充。
export function buildTaskSteps(task) {
  const { states, attemptEvents } = taskStages(task);
  const plan = task.plan ?? {};
  const geometry = plan.geometry ?? {};
  const stages = geometry.stages ?? [];
  const entities = geometry.entities ?? [];
  const solidworks = task.kind === "solidworks";
  const nativeTools = task.kind === "solidworks_mcp";
  const motion = Boolean(plan.motionTask || plan.pendingMotion || plan.stageKind === "motion");
  const requirementCount = plan.modelRequirements?.parameters?.length ?? 0;
  const componentOnly = task.kind === "cad_component";
  const rows = plan.rows ?? [];
  const replacements = plan.replacements ?? [];
  const documentSections = plan.documentSections ?? [];
  const stageEntities = stages.reduce((total, stage) => total + (stage.entity_count ?? 0), 0);
  const unit = plan.unit ? ` · ${plan.unit}` : "";

  // 文案全部取自任务单本身；尚未到达的阶段只描述将要发生的事，不写成已完成。
  const exported = states[3] === "done";
  const details = {
    analyze: task.kind === "modify" ? `影响 ${new Set(rows.map(row => row.handle)).size} 个实体`
      : task.kind === "wps" ? (documentSections.length ? `${documentSections.length} 个章节` : `${replacements.length} 处文本替换`)
      : entities.length ? `${entities.length} 个图元${unit}` : "已整理任务单",
    generate: componentOnly ? (plan.projectComponents?.length || 0) + " 个组件" : nativeTools ? (task.dependencyPending ? "等待前置任务完成" :
      motion ? `${requirementCount} 项运动测项` :
      plan.modelingStage ? plan.modelingStage.goal || plan.modelingStage.milestones[plan.modelingStage.index] ||
        (solidWorksReviewSteps(plan).length + " 项建模操作") : (plan.operations?.length ?? 0) + " 个 MCP 步骤")
      : stages.length ? `${stages.length} 个阶段 · ${stageEntities} 个图元`
      : task.kind === "modify" ? `修改 ${new Set(rows.map(row => row.handle)).size} 个实体`
      : task.dependencyPending ? "等待前置任务完成"
      : task.kind === "wps" ? "写入文档副本" : solidworks ? "绘制草图并拉伸零件" : "创建几何实体",
    verify: componentOnly ? "核对 DWG 块定义和项目库登记" : nativeTools ? (motion ? "核对总装引用与初始位姿" : "核对工具执行结果与声明的输出") : task.kind === "wps" ? "核对保存后的文档" : solidworks ? "重开零件并核对几何" : `图层与图纸结构检查${unit}`,
    export: states[3] === "failed" ? "文件已生成，自动保存失败" : exported
      ? (task.result?.filename || (task.kind === "wps" ? "文档已就绪" : "输出文件已就绪"))
      : (componentOnly ? "保存至项目组件库" : nativeTools ? (task.partBatch ? "保存本批零件" : motion ? "完成后保存运动版总装" : plan.modelingStage ? "保存本阶段 SLDPRT" : "保存执行报告") : task.kind === "wps" ? "完成后导出文档" : solidworks ? "完成后保存 SLDPRT" : "完成后导出 DWG"),
  };

  return steps.map((step, index) => ({
    ...step,
    title: step.key === "generate" && motion ? "生成运动总装"
      : step.key === "generate" ? kindLabels[task.kind] || step.title
      : step.key === "verify" && task.kind === "wps" ? "文档检查"
      : step.key === "verify" && motion ? "检查运动总装"
      : step.key === "export" && task.partBatch ? "交付本批零件"
      : step.key === "export" && motion ? "保存运动版总装"
      : step.key === "verify" && solidworks ? "零件复验"
      : step.key === "verify" && nativeTools ? "核对输出" : step.title,
    status: states[index],
    detail: details[step.key],
    time: ["create", "modify"].includes(task.kind)
      ? stepTime(step.key === "analyze" ? task.events ?? [] : attemptEvents, step.key) : null,
  })).filter(step => step.key !== "verify" || !task.partBatch);
}

// 每个阶段真实发生的时间，来自 events 里对应状态的时间戳。
function stepTime(events, key) {
  const event = events.findLast(item => stepStatuses[key].includes(item.status));
  if (!event?.at) return null;
  const date = new Date(event.at);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

export function openTaskReview(task, threadId, view = "plan") {
  window.dispatchEvent(new CustomEvent("engineering-task-focus", {
    detail: { threadId: threadId || task.thread, taskId: task.id, kind: task.kind, view },
  }));
}

export default function TaskTimeline({ task, threadId, afterArtifact, children }) {
  if (!task) return null;
  const items = buildTaskSteps(task);
  const done = items.filter(item => item.status === "done").length;
  const completed = task.status === "completed";
  const unresolved = task.plan?.motionTask ? [] : unresolvedRequirements(task);
  const progress = task.kind === "solidworks_mcp" && task.plan?.operations?.length ? designProgress(task) : null;
  const cad = ["create", "modify"].includes(task.kind);
  const belowCompletedArtifact = completed && afterArtifact;
  const current = items.find(item => item.status === "failed" || item.status === "running");
  const needsReview = !task.reportOutdated && task.status === "awaiting_confirmation";
  const replanning = replanningUnit(task);
  const showAcceptance = hasTaskAcceptance(task) && !afterArtifact;
  const timeline =
    <ol className="task-steps">
      {items.map((item, index) => <li key={item.key} className={`task-step ${item.status}`}
        aria-current={item === current ? "step" : undefined}>
        <span className="task-step-marker" aria-hidden="true">
          {item.status === "done" ? <Icon name="check" />
            : item.status === "failed" ? <Icon name="alert" />
            : item.status === "running" ? <span className="progress-spinner" />
            : <span className="task-step-index">{index + 1}</span>}
        </span>
        <div className="task-step-body">
          <strong>{item.title}</strong>
          <p>{item.detail}</p>
        </div>
        {item.time && <time className="task-step-time">{item.time}</time>}
      </li>)}
    </ol>;
  if (belowCompletedArtifact && cad) {
    return <section className="task-timeline task-timeline--after-artifact cad-result-history" aria-label="图纸交付记录">
      {task.result?.saveError && <p role="status" className="task-timeline-error">{task.result.saveError}</p>}
      {task.error && !task.failureNoteInChat && <p className="task-timeline-error">{task.error}</p>}
      <details className="task-timeline-details">
        <summary><Icon name="chevron" />执行记录 <TaskStatus task={task} /></summary>
        {timeline}
        <TaskExecutionTime task={task} details />
      </details>
      <Button variant="ghost" size="sm" data-tutorial-task={task.id} aria-haspopup="dialog"
        onClick={() => openTaskReview(task, threadId)}>任务单<Icon name="chevron" /></Button>
    </section>;
  }
  return <section className={`task-timeline${belowCompletedArtifact ? " task-timeline--after-artifact" : ""}`}
    aria-label={completed ? "工程任务执行记录" : "工程任务进度"}>
    <header className="task-timeline-head">
      <Icon name="task" />
      <strong title={task.plan?.outputTitle || kindLabels[task.kind]}>
        {belowCompletedArtifact ? "执行记录" : task.plan?.outputTitle || kindLabels[task.kind] || "工程任务"}
      </strong>
      <TaskStatus task={task} />
    </header>
    {task.manualRetry && <small>手动重试 · 第 {task.manualRetry.number} 次</small>}
    {task.plan?.parallelBuild ? <SolidWorksParallelProgress task={task} /> : replanning ?
      <p role="status">正在根据上次执行记录重新规划，完成后自动执行。</p> : <>
    {progress?.percent != null
      ? <div className="design-track" aria-hidden="true"><span style={{ width: progress.percent + "%" }} /></div>
      : !completed && <div className="task-segments" aria-hidden="true">
        {items.map(item => <span key={item.key} data-state={item.status} />)}
      </div>}
    <details className="task-timeline-details" open={current?.status === "failed" || (Boolean(current) && !progress)}>
      <summary>
        <Icon name="chevron" />执行过程
        <span>{progress?.percent != null ? `${progress.done} / ${progress.total} 项 · ${progress.percent}%` : `${done} / ${items.length} 步完成`}</span>
      </summary>
      {timeline}
      {cad && <TaskExecutionTime task={task} details />}
    </details>
    </>}
    {!replanning && task.error && ((cad && !task.failureNoteInChat) ||
      (["solidworks", "solidworks_mcp"].includes(task.kind) && !task.plan?.parallelBuild)) &&
      <p className="task-timeline-error" role="status">{task.error}</p>}
    {cad && task.result?.saveError && task.result.saveError !== task.error &&
      <p className="task-timeline-error" role="status">{task.result.saveError}</p>}
    {unresolved.length > 0 && <p className="task-warning" role="status">
      {unresolved.length} 项验收未通过或待核对。请查看验收详情。
    </p>}
    {!replanning && <AcceptanceProgress task={task} />}
    {!replanning && children}
    <footer className="task-timeline-actions">
      {!task.plan?.parallelBuild && <SolidWorksRetry task={task} />}
      {!replanning && <SolidWorksLiveButton task={task} />}
      {!replanning && showAcceptance && <AcceptanceButton task={task} threadId={threadId} data-tutorial-target="acceptance-open"
        aria-haspopup="dialog" onView={() => openTaskReview(task, threadId, "acceptance")} />}
      <Button size="sm" variant={needsReview ? "primary" : "ghost"} data-tutorial-task={task.id} aria-haspopup="dialog"
        onClick={() => openTaskReview(task, threadId)}>
        {needsReview ? "核对任务单" : "查看任务单"}<Icon name={needsReview ? "arrowCorner" : "chevron"} />
      </Button>
    </footer>
  </section>;
}
