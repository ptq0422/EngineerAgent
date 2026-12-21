import { useOpenPartPreview } from "../lib/chat-context";
import Icon from "./ui-icon";
import Button from "./ui/button";
import ToolCallList, { toolLabel } from "./tool-call-card";
import WorkflowStepList from "./workflow-step-list";

const statuses = {
  pending: "待规划", waiting: "等待前置成果", planning: "准备参数和建模方案", queued: "等待执行器",
  modeling: "执行中", repairing: "修复中", verifying: "检查中", drawing: "装配出图中",
  completed: "已保存", failed: "失败", interrupted: "已停止", blocked: "未执行",
};

function operationSteps(state, status) {
  const operations = state.operations || [];
  const currentIndex = operations.findIndex(operation => operation.id === state.operation);
  return operations.map((operation, index) => {
    const node = state.nodeStates?.[operation.id];
    const native = node?.status || (currentIndex === index ? state.operationStatus : undefined);
    const done = native === "completed" || status === "completed" ||
      (!state.nodeStates && index < (state.done || 0) && (currentIndex === -1 || index < currentIndex));
    let stepStatus = "waiting";
    if (done) stepStatus = "done";
    else if (native === "failed") stepStatus = "failed";
    else if (native === "running" || native === "repairing") {
      stepStatus = status === "interrupted" ? "stopped" : status === "failed" ? "failed" : native;
    }
    const label = toolLabel({ name: operation.tool });
    return {
      id: operation.id, label, detail: operation.description !== label ? operation.description : null,
      status: stepStatus, repair: node?.detail, attempts: node?.attempts,
      dependencies: state.taskGraph?.[operation.id],
    };
  });
}

function ProjectProgress({ task, build, progress, finished }) {
  const project = task.plan.mechanicalProject || {};
  const assembly = progress._assembly || {};
  const receipt = task.result || task.acceptanceProgress || {};
  const acceptance = receipt.projectAcceptance;
  const runs = receipt.motionStudies || [];
  const inputs = project.inputs || {};
  const reused = build.parts.filter(part => inputs[part.id]).length;
  const changed = build.parts.filter(part => inputs[part.id]?.changed).length;
  const motions = build.assembly.motions || [];
  const reached = runs.reduce((n, r) => n + r.frames.filter(f => f.reached).length, 0);
  const total = motions.reduce((n, m, i) => n + (runs[i]?.total ?? m.samples), 0);
  const blocked = ["failed", "interrupted"].includes(task.status);
  const saved = finished === build.parts.length;
  const checked = assembly.verifiedReferences || task.result?.assemblyReference;
  const active = ["executing", "verifying"].includes(task.status);
  const terminal = acceptance?.status || (task.status === "completed" ? "incomplete" : null);
  const state = (done, ready) => done ? "passed" : !ready ? "waiting" : blocked ? "failed" : active ? "active" : "waiting";
  const stages = [
    ["零件", state(saved, true)],
    ["总装", state(checked, saved)],
    ...(motions.length ? [["运动预检", state(assembly.preflight?.status === "passed",
      saved && !!assembly.preflight)], ["姿态采样", state(total > 0 && reached === total, !!checked)]] : []),
    ["工程验收", terminal || state(false, !!checked && (!motions.length || reached === total))],
  ];
  const faults = [...(project.failures || []), ...(assembly.faults || [])];
  const history = project.history || [];
  const status = { passed: "通过", failed: "未通过", active: "执行中", incomplete: "待复核", waiting: "等待" };
  const mode = { resume: "工程续建", inspect: "总装复测", revise: "设计变更", build: "机械工程" };
  return <div className="sw-project">
    <div className="sw-project-title">
      <strong>{mode[project.mode] || "机械工程"} · 第 {project.generation || 1} 次</strong>
      <span data-state={terminal || (blocked ? "failed" : "active")}>
        {terminal ? "验收" + status[terminal] : blocked ? "等待恢复" : receipt.stage || (active ? "执行中" : "待确认")}
      </span>
    </div>
    <ol className="sw-project-stages" aria-label="机械工程阶段">
      {stages.map(([title, value]) => <li key={title} data-state={value} title={status[value]}>
        <span aria-hidden="true" />{title}<small>{status[value]}</small>
      </li>)}
    </ol>
    <div className="sw-project-metrics" role="status">
      <span>零件 <b>{finished} / {build.parts.length}</b></span>
      {reused > 0 && <span>复用 <b>{reused}</b></span>}
      <span>装配接口 <b>{build.assembly.interfaces?.length || 0}</b></span>
      {motions.length > 0 && <span>到位 <b>{reached} / {total}</b></span>}
    </div>
    {project.migration && <details>
      <summary>规格变更 · 沿用 {Object.keys(project.migration.matched).length} 项 · 需核对 {project.migration.review.length} 项</summary>
      <p>新增或变化 {project.migration.review.join("、") || "无"}</p>
      <p>停用原编号 {project.migration.retired.join("、") || "无"}</p>
    </details>}
    {changed > 0 && <p>{changed} 种零件的文件已变化，需重新取证。</p>}
    {blocked && <p className="sw-project-block">{task.projectBlock?.detail || task.error || "执行中断"}
      {!checked && " 已保存的零件仍可复用，总装相关验收尚未执行。"}</p>}
    {(history.length > 0 || faults.length > 0 || project.revision) && <details>
      <summary>工程版本与修复记录{faults.length > 0 && " · " + faults.length + " 条"}</summary>
      {project.revision && <p>设计版本 {project.revision.slice(0, 10)} · 参数版本 {task.parameterVersion}</p>}
      {history.map(h => <p key={h.taskId}>任务 {h.taskId.slice(0, 8)} · 保留 {h.saved} 种零件 · {h.reason || "已归档"}</p>)}
      {faults.map((f, index) => <div className="sw-project-fault" key={index}>
        <strong>{f.node} · {f.mate || f.tool} · {f.field || f.code}</strong>
        {f.field ? <p>期望 {String(f.expected)} {f.unit}，实测 {String(f.actual ?? "未读取")} {f.unit}</p> : <p>{f.detail}</p>}
        {f.rollback && <p>{f.rollback === "restored" ? "已核实回滚" : "回滚未确认"}</p>}
        <p>{f.action}</p>
      </div>)}
    </details>}
  </div>;
}

function ProbeProgress({ probe, diagnosing }) {
  if (!probe) return null;
  const last = probe.steps?.at(-1);
  const state = diagnosing ? "checking" : probe.status;
  return <div className="sw-probe" data-state={state}>
    <div className="sw-motion-heading" role="status">
      <strong>装配预检 · {diagnosing ? "正在诊断配合" : probe.phase}</strong>
      {probe.total > 0 && <span>{state === "passed" ? "已复位" : probe.step + " / " + probe.total}</span>}
    </div>
    {probe.study && <span>{probe.study}{probe.target != null && " · 目标 " + Number(probe.target.toFixed(5)) + " " + probe.unit}</span>}
    {!!probe.steps?.length && <details>
      <summary>试驱动 {probe.steps.length} 次 · 最近实测 {last.actual} {last.unit}</summary>
      {probe.steps.map((s,i) => <div key={i} data-state={s.reached && !s.interference ? "passed" : "failed"}>
        {s.study} · {Number(s.target.toFixed(5))} → {s.actual} {s.unit} · {s.interference || (s.reached ? "到位" : "偏离")}
      </div>)}
    </details>}
    {probe.capabilities?.map((c, i) => <small key={i}>{c.study} · {c.mode === "solver" ? "求解器驱动" : "配合参数驱动"} · {c.method}</small>)}
    {probe.detail && <span>{probe.detail}</span>}
    {probe.repairs?.length > 0 && <details><summary>装配修复记录 · {probe.repairs.length}</summary>
      {probe.repairs.map(item => <p key={item.attempt}>第 {item.attempt} 次 · {item.detail} {item.action}</p>)}
    </details>}
  </div>;
}

function ParallelUnit({ job, state, task, showPlan, onPreview, events = [] }) {
  let status = state.status || (job.dependent ? "waiting" : "pending");
  if (["failed", "interrupted", "superseded"].includes(task.status) && !["completed", "failed"].includes(status)) {
    status = ["modeling", "planning", "repairing", "verifying", "drawing", "interrupted"].includes(status) ? "interrupted" : "blocked";
  }
  const active = ["planning", "modeling", "repairing", "verifying", "drawing"].includes(status);
  const current = state.operations?.find(operation => operation.id === state.operation);
  const calls = events.filter(event => event.kind === "tool" || event.kind === "mcp");
  const model = events.findLast(event => event.kind === "model");
  const activeCall = calls.findLast(event => event.status === "running");
  const activeModel = events.findLast(event => event.kind === "model" && event.status === "running");
  const steps = showPlan ? operationSteps(state, status) : [];
  const label = status === "completed" ? job.completedLabel || statuses.completed : statuses[status];
  return <li className="sw-parallel-unit" data-status={status}>
    <div className="sw-parallel-unit-head">
      <Icon name={status === "completed" ? "check" : status === "failed" ? "alert" : job.icon} />
      <strong title={job.filename}>{job.label || job.filename}</strong>
      <span>{state.worker && active ? `执行器 ${state.worker} · ` : ""}{label}</span>
    </div>
    {state.reused && <small>复用已保存文件 · {state.evidenceReused ? "已核对原始证据" : "重新核验"}</small>}
    <ProbeProgress probe={state.preflight} diagnosing={state.operationStatus === "diagnosing"} />
    {(state.total > 0 || (state.preview && onPreview)) && <div className="sw-parallel-unit-progress">
      {state.total > 0 && <progress aria-label={`${job.label || job.filename}建模进度`} max={state.total}
        value={Math.min(state.done || 0, state.total)} />}
      {state.preview && onPreview && <Button size="sm" className="sw-live-preview-button" aria-controls="workbench-preview"
        aria-label={job.previewLabel || (job.label || job.filename) + "建模预览"} onClick={onPreview}>
          {job.previewLabel || "建模预览"}
        </Button>}
    </div>}
    {state.total > 0 && <small>{state.done || 0} / {state.total} 步{active && current ? ` · ${current.description || current.tool}` : ""}</small>}
    {state.inspection?.total > 0 && <small>
      装配前初检 · {state.inspection.passed} 项通过
      {state.inspection.failed > 0 && " · " + state.inspection.failed + " 项不符"}
      {state.inspection.total > state.inspection.passed + state.inspection.failed &&
        " · " + (state.inspection.total - state.inspection.passed - state.inspection.failed) + " 项待终检"}
    </small>}
    {state.inspection?.retry && <small>零件取证未完成，交付时重新测量</small>}
    {state.attempt > 1 && <small>自动续建 · 第 {state.attempt} 次执行</small>}
    {events.length > 0 && <small className="sw-unit-call-summary">
      {[model?.name, calls.length > 0 ? `工具调用 ${calls.length} 次` : null,
        active && (activeCall ? toolLabel(activeCall) : activeModel ? "模型正在处理" : null)]
        .filter(Boolean).join(" · ")}
    </small>}
    {state.error && <p className="task-warning">{state.error}</p>}
    {showPlan && (job.requirements || job.quantity > 1 || state.verification || steps.length > 0 || events.length > 0) &&
      <details className="task-plan-details sw-unit-plan">
      <summary>查看要求和操作</summary>
      {(job.requirements || job.quantity > 1 || state.verification) && <section className="sw-unit-requirements">
        <h4>建模要求</h4>
        {job.requirements && <p>{job.requirements}</p>}
        {job.quantity > 1 && <p>总装用量 {job.quantity}</p>}
        {state.verification && <p>检查参数 <code>{JSON.stringify(state.verification)}</code></p>}
      </section>}
      {steps.length > 0 && <section aria-label="工作流步骤">
        <h4>建模任务图</h4>
        <WorkflowStepList steps={steps} />
      </section>}
      {events.length > 0 && <ToolCallList label="模型和工具调用" run={{
        id: `${task.id}:${job.id || job.label}`, events,
        status: active ? "running" : status === "failed" ? "failed" : status === "interrupted" ? "stopped" : "done",
      }} />}
    </details>}
  </li>;
}

export default function SolidWorksParallelProgress({ task, showPlan = false, beforePreview }) {
  const openPartPreview = useOpenPartPreview();
  const build = task.plan.parallelBuild;
  const progress = task.parallelProgress || {};
  const unitEvents = new Map();
  for (const run of Object.values(task.activityRuns || {})) {
    for (const event of run.events || []) {
      if (!event.unit || !["model", "tool", "mcp"].includes(event.kind)) continue;
      if (!unitEvents.has(event.unit)) unitEvents.set(event.unit, []);
      unitEvents.get(event.unit).push(event);
    }
  }
  const openAssembly = openPartPreview && (() => {
    beforePreview?.();
    openPartPreview(task.id, "_assembly");
  });
  const finished = build.parts.filter(part => progress[part.id]?.status === "completed").length;
  const modeling = build.parts.filter(part => progress[part.id]?.status === "modeling").length;
  const planning = build.parts.filter(part => progress[part.id]?.status === "planning").length;
  const repairing = build.parts.filter(part => progress[part.id]?.status === "repairing").length;
  return <section className={`sw-parallel-progress${showPlan ? " sw-parallel-progress--detail" : ""}`} aria-label="SolidWorks 并行建模进度">
    {build.assembly && <ProjectProgress task={task} build={build} progress={progress} finished={finished} />}
    <div className="sw-parallel-summary" role="status">
      {!build.assembly && <strong>零件 {finished} / {build.parts.length} 已保存</strong>}
      {(planning > 0 || modeling > 0 || repairing > 0) && <span>{[
        planning && `${planning} 项规划中`, modeling && `${modeling} 项建模中`, repairing && `${repairing} 项修复中`,
      ].filter(Boolean).join(" · ")}</span>}
    </div>
    {showPlan && <details><summary>共享设计要求</summary><p>{build.shared_requirements}</p></details>}
    {build.assembly?.motions?.length > 0 && <details className="sw-motion-plan">
      <summary>机构运动计划 · {build.assembly.motions.length} 项</summary>
      {build.assembly.motions.map((m, i) => <p key={i}>{m.name} · {m.driver} 相对 {m.reference} · {m.direction < 0 ? "−" : "+"}{m.axis} 轴
        {m.kind === "linear" ? "平移" : "旋转"} {m.start} ～ {m.end} {m.kind === "linear" ? "mm" : "°"}
        {m.limit ? " · 原生限位" : " · 指定采样范围"} · 至少 {m.samples} 个姿态
        {m.rigid_group?.length > 0 && " · 刚性随动 " + m.rigid_group.join("、")}
        {m.stationary?.length > 0 && " · 静止 " + m.stationary.join("、")}</p>)}
    </details>}
    <ul className="sw-parallel-units">
      {build.parts.map(part => <ParallelUnit key={part.id} job={{ ...part, icon: "block" }}
        state={progress[part.id] || {}} events={unitEvents.get(part.id)} task={task} showPlan={showPlan} onPreview={openPartPreview && (() => {
          beforePreview?.();
          openPartPreview(task.id, part.id);
        })} />)}
      {build.assembly && <ParallelUnit job={{ ...build.assembly,
        label: build.assembly.drawing && !progress._drawing ? "总装、装配工程图和 PDF" : "总装",
        dependent: true, icon: "block" }}
        state={progress._assembly || {}} events={unitEvents.get("_assembly")} task={task} showPlan={showPlan}
        onPreview={openAssembly} />}
      {progress._drawing && <ParallelUnit job={{ label: "装配工程图和 PDF", previewLabel: "查看源模型", completedLabel: "已出图", dependent: true, icon: "drawing" }}
        state={{ ...progress._drawing, preview: progress._assembly?.preview }} events={unitEvents.get("_drawing")}
        task={task} showPlan={showPlan} onPreview={openAssembly} />}
    </ul>
  </section>;
}
