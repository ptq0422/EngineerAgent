import dynamic from "next/dynamic";
import { FilePreviewDialog } from "./file-preview";
import Icon from "./ui-icon";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });

const statuses = {
  pending: "待规划", waiting: "等待前置成果", planning: "准备参数和建模方案", queued: "等待执行器",
  modeling: "执行中", repairing: "修复中", verifying: "验收中", completed: "已保存", failed: "失败", interrupted: "已停止", blocked: "未执行",
};

function ParallelUnit({ job, state, task, showPlan }) {
  let status = state.status || (job.dependent ? "waiting" : "pending");
  if (["failed", "interrupted", "superseded"].includes(task.status) && !["completed", "failed"].includes(status)) {
    status = ["modeling", "planning", "repairing", "verifying", "interrupted"].includes(status) ? "interrupted" : "blocked";
  }
  const active = ["planning", "modeling", "repairing", "verifying"].includes(status);
  const current = state.operations?.find(operation => operation.id === state.operation);
  const label = status === "completed" ? job.completedLabel || statuses.completed : statuses[status];
  return <li className="sw-parallel-unit" data-status={status}>
    <div className="sw-parallel-unit-head">
      <Icon name={status === "completed" ? "check" : status === "failed" ? "alert" : job.icon} />
      <strong title={job.filename}>{job.label || job.filename}</strong>
      <span>{state.worker && active ? `执行器 ${state.worker} · ` : ""}{label}</span>
    </div>
    {state.total > 0 && <progress aria-label={`${job.label || job.filename}建模进度`} max={state.total}
      value={Math.min(state.done || 0, state.total)} />}
    {state.total > 0 && <small>{state.done || 0} / {state.total} 步{active && current ? ` · ${current.description || current.tool}` : ""}</small>}
    {state.attempt > 1 && <small>自动续建 · 第 {state.attempt} 次执行</small>}
    {state.error && <p className="task-warning">{state.error}</p>}
    {state.preview && <FilePreviewDialog className="sw-live-preview-button" name={job.filename} triggerLabel="建模预览"
      description={`最近快照 · ${state.operations?.find(part => part.id === state.preview.step)?.description || state.preview.tool}`}
      renderPreview={() => <ModelPreview format="stl" rememberView url={`/api/tasks?${new URLSearchParams({
        thread: task.thread, file: task.id, livePart: job.id, v: state.preview.version,
      })}`} />} />}
    {showPlan && (job.requirements || state.operations?.length > 0) && <details>
      <summary>查看要求和操作</summary>
      {job.requirements && <p>{job.requirements}</p>}
      {job.quantity > 1 && <p>总装用量 {job.quantity}</p>}
      {state.verification && <p>验收参数 <code>{JSON.stringify(state.verification)}</code></p>}
      {state.operations?.length > 0 && <ol>{state.operations.map(operation =>
        <li key={operation.id}>{operation.description || operation.tool}</li>)}</ol>}
    </details>}
  </li>;
}

export default function SolidWorksParallelProgress({ task, showPlan = false }) {
  const build = task.plan.parallelBuild;
  const progress = task.parallelProgress || {};
  const finished = build.parts.filter(part => progress[part.id]?.status === "completed").length;
  const modeling = build.parts.filter(part => progress[part.id]?.status === "modeling").length;
  const planning = build.parts.filter(part => progress[part.id]?.status === "planning").length;
  const repairing = build.parts.filter(part => progress[part.id]?.status === "repairing").length;
  return <section className="sw-parallel-progress" aria-label="SolidWorks 并行建模进度">
    <div className="sw-parallel-summary" role="status">
      <strong>零件 {finished} / {build.parts.length} 已保存</strong>
      {(planning > 0 || modeling > 0 || repairing > 0) && <span>{[
        planning && `${planning} 项规划中`, modeling && `${modeling} 项建模中`, repairing && `${repairing} 项修复中`,
      ].filter(Boolean).join(" · ")}</span>}
    </div>
    {showPlan && <details><summary>共享设计要求</summary><p>{build.shared_requirements}</p></details>}
    <ul className="sw-parallel-units">
      {build.parts.map(part => <ParallelUnit key={part.id} job={{ ...part, icon: "block" }}
        state={progress[part.id] || {}} task={task} showPlan={showPlan} />)}
      {build.assembly && <ParallelUnit job={{ ...build.assembly, label: "总装", completedLabel: "已验收", dependent: true, icon: "block" }}
        state={progress._assembly || {}} task={task} showPlan={showPlan} />}
      {build.assembly?.drawing && <ParallelUnit job={{ label: "装配工程图和 PDF", completedLabel: "已出图", dependent: true, icon: "drawing" }}
        state={progress._drawing || {}} task={task} showPlan={showPlan} />}
    </ul>
  </section>;
}
