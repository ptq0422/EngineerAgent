"use client";

import Icon from "./ui-icon";
import { hasTaskAcceptance } from "./task-acceptance";
import { solidWorksFirstFailure, solidWorksReviewSteps } from "../lib/solidworks-review";
import { TaskExecutionTime } from "./engineering-time";
import { designProgress } from "../lib/design-progress";

// 任务状态文案与任务面板保持一致，避免同一状态出现两种说法。
const statusLabels = {
  superseded: "已由新任务接续", awaiting_input: "待补充", awaiting_confirmation: "待确认",
  queued: "排队中", executing: "执行中", verifying: "校验中", completed: "已完成",
  failed: "失败", interrupted: "中断待核对",
};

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
const planningStatuses = [...stepStatuses.analyze, "superseded"];

// 阶段状态只由真实事件推导：没发生过的阶段保持 pending，不做乐观填充。
export function buildTaskSteps(task) {
  const events = task.events ?? [];
  // 每次确认执行或重试都会排队。需求分析沿用任务记录，执行阶段从最近一次排队开始计入。
  const latestQueue = events.findLastIndex(event => event.status === "queued");
  const attemptEvents = latestQueue < 0 ? events : events.slice(latestQueue);
  const seen = new Set(attemptEvents.map(event => event.status));
  seen.add(task.status);
  const failed = task.status === "failed" || task.status === "interrupted";
  const completed = seen.has("completed");
  const verifying = seen.has("verifying");
  const executing = seen.has("executing") || seen.has("queued");
  const planned = planningStatuses.includes(task.status) || events.some(event => planningStatuses.includes(event.status));

  const states = [
    planned ? "done" : "running",
    completed || verifying ? "done" : executing ? "running" : "pending",
    completed ? "done" : verifying ? "running" : "pending",
    completed ? "done" : "pending",
  ];

  if (failed) {
    const index = states.findIndex(state => state === "running");
    const target = index === -1 ? Math.max(0, states.lastIndexOf("done")) : index;
    states[target] = "failed";
    for (let i = target + 1; i < states.length; i += 1) if (states[i] !== "done") states[i] = "pending";
  }

  const plan = task.plan ?? {};
  const geometry = plan.geometry ?? {};
  const stages = geometry.stages ?? [];
  const entities = geometry.entities ?? [];
  const solidworks = task.kind === "solidworks";
  const nativeTools = task.kind === "solidworks_mcp";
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
      plan.modelingStage ? plan.modelingStage.goal || plan.modelingStage.milestones[plan.modelingStage.index] ||
        (solidWorksReviewSteps(plan).length + " 项建模操作") : (plan.operations?.length ?? 0) + " 个 MCP 步骤")
      : stages.length ? `${stages.length} 个阶段 · ${stageEntities} 个图元`
      : task.kind === "modify" ? `修改 ${new Set(rows.map(row => row.handle)).size} 个实体`
      : task.dependencyPending ? "等待前置任务完成"
      : task.kind === "wps" ? "写入文档副本" : solidworks ? "绘制草图并拉伸零件" : "创建几何实体",
    verify: componentOnly ? "核对 DWG 块定义和项目库登记" : nativeTools ? "核对工具执行结果与声明的输出" : task.kind === "wps" ? "核对保存后的文档" : solidworks ? "重开零件并核对几何" : `图层与图纸结构检查${unit}`,
    export: exported
      ? (task.result?.filename || (task.kind === "wps" ? "文档已就绪" : "输出文件已就绪"))
      : (componentOnly ? "保存至 compenent" : nativeTools ? (plan.modelingStage ? "保存本阶段 SLDPRT" : "保存执行报告") : task.kind === "wps" ? "完成后导出文档" : solidworks ? "完成后保存 SLDPRT" : "完成后导出 DWG"),
  };

  return steps.map((step, index) => ({
    ...step,
    title: step.key === "generate" ? kindLabels[task.kind] || step.title
      : step.key === "verify" && task.kind === "wps" ? "文档检查"
      : step.key === "verify" && solidworks ? "零件复验"
      : step.key === "verify" && nativeTools ? "核对输出" : step.title,
    status: states[index],
    detail: details[step.key],
    time: stepTime(step.key === "analyze" ? events : attemptEvents, step.key),
  }));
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

export default function TaskTimeline({ task, threadId, afterArtifact }) {
  if (!task) return null;
  const items = buildTaskSteps(task);
  const done = items.filter(item => item.status === "done").length;
  const completed = task.status === "completed";
  const unresolved = completed && ["create", "modify"].includes(task.kind)
    ? (task.result?.requirements || []).filter(item => item.passed !== true) : [];
  const progress = task.kind === "solidworks_mcp" && task.plan?.operations?.length ? designProgress(task) : null;
  const firstFailure = solidWorksFirstFailure(task);
  const belowCompletedArtifact = completed && afterArtifact;
  const current = items.find(item => item.status === "failed" || item.status === "running");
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
  return <section className={`task-timeline${belowCompletedArtifact ? " task-timeline--after-artifact" : ""}`}
    aria-label={completed ? "工程任务执行记录" : "工程任务进度"}>
    <header className="task-timeline-head">
      <span className="task-timeline-icon" aria-hidden="true"><Icon name="task" /></span>
      <div>
        <strong title={task.plan?.outputTitle || kindLabels[task.kind]}>
          {belowCompletedArtifact ? "执行记录" : task.plan?.outputTitle || kindLabels[task.kind] || "工程任务"}
        </strong>
        <small>{progress ? `${progress.done} / ${progress.total} 项完成 · ${progress.percent}%` : `${done} / ${items.length} 步完成`}</small>
      </div>
      <button type="button" className="task-timeline-link" data-tutorial-task={task.id} aria-haspopup="dialog"
        onClick={() => openTaskReview(task, threadId)}>
        <Icon name="task" />{!task.reportOutdated && task.status === "awaiting_confirmation" ? "核对任务单" : "任务单"}
      </button>
      <span className={`task-timeline-state ${task.status}`}>
        {task.reportOutdated ? "旧版报告" : unresolved.length ? "已保存，验收待处理" : statusLabels[task.status] || task.status}
      </span>
    </header>
    {progress && <div className="design-track" aria-hidden="true"><span style={{width: progress.percent + "%"}} /></div>}
    <TaskExecutionTime task={task} details />
    {firstFailure && <p className="task-timeline-error" role="status">{firstFailure}</p>}
    {unresolved.length > 0 && <p className="task-warning" role="status">
      DWG 已保存，{unresolved.length} 项验收未通过或待核对。请查看验收详情。
    </p>}
    {completed || progress ? <details className="task-timeline-details">
      <summary>查看执行过程</summary>
      {timeline}
    </details> : timeline}
    {((task.error && !task.failureNoteInChat) || (!completed && hasTaskAcceptance(task))) && <div className="task-timeline-error">
      {task.error && !task.failureNoteInChat && task.error !== firstFailure && <p role="status">{task.error}</p>}
      {!completed && hasTaskAcceptance(task) && <button type="button" className="task-timeline-link" data-tutorial-target="acceptance-open"
        aria-haspopup="dialog" onClick={() => openTaskReview(task, threadId, "acceptance")}>查看验收</button>}
    </div>}
  </section>;
}
