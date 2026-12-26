import { useState } from "react";
import { rowSources } from "../lib/solidworks-requirements.mjs";
import dynamic from "next/dynamic";
import { useOpenPartPreview } from "../lib/chat-context";
import Icon from "./ui-icon";
import Button from "./ui/button";
import ToolCallList, { toolLabel } from "./tool-call-card";
import WorkflowStepList from "./workflow-step-list";
import SolidWorksRetry from "./solidworks-retry";
import { hasNativeMotion, isStaticAssembly, nativeMotionRuns, replanningUnit, visibleParallelProgress } from "../lib/task-progress.mjs";

const PlannedMotion = dynamic(() => import("./solidworks-motion").then(m => m.PlannedMotion), { ssr: false });
const MotionPlayback = dynamic(() => import("./solidworks-motion"), { ssr: false });

const statuses = {
  pending: "待规划", waiting: "等待前置成果", planning: "准备参数和建模方案", queued: "等待执行器",
  modeling: "执行中", repairing: "修复中", verifying: "检查中", drawing: "装配出图中",
  completed: "已保存", failed: "失败", interrupted: "已停止", blocked: "未执行", retryPending: "等待其他零件完成",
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

const motionMethods = {
  position: "驱动读数", size: "整机长度", bounds: "整机边界", travel: "驱动行程", limits: "原生限位",
  driver_angle: "累计转角", follower_travel: "从动行程", lead: "每转位移", ratio: "传动比",
  interference: "总装干涉", clearance: "最近表面距离", plane_position: "总装端面坐标",
  plane_distance: "端面距离", axial_overlap: "孔轴区间交集", diametral_clearance: "直径间隙", radial_clearance: "径向间隙",
  coaxial: "同轴", coplanar: "共面", parallel: "平行", perpendicular: "垂直",
};

export function MotionRequirements({ rows = [], motion }) {
  const deferred = motion?.deferred || {};
  const count = Object.keys(deferred).length;
  return <>
    {rows.length > 0 && <details className="task-timeline-details sw-motion-requirements">
      <summary><Icon name="chevron" />已整理的运动需求<span>{rows.length} 项{count > 0 && " · " + count + " 项待复核"}</span></summary>
      {rows.map(row => {
        const unit = row.comparison?.unit;
        return <div key={row.id} className="sw-motion-binding">
          <span><b>{row.id}</b>　{row.target && row.target + " · "}{row.parameter}</span>
          <strong>{row.specification}{unit && !String(row.specification).includes(unit) && !/°/.test(row.specification) ? " " + unit : ""}</strong>
          {row.source && <small>{[rowSources(row), row.original].filter(Boolean).join(" · ")}</small>}
          {deferred[row.id] && <small>待复核 · {deferred[row.id]}</small>}
        </div>;
      })}
    </details>}
    {motion?.issues?.map((text, i) => <p key={i} className="task-warning">{text}</p>)}
    {motion?.notes && <details className="task-timeline-details">
      <summary><Icon name="chevron" />运动说明</summary><p>{motion.notes}</p>
    </details>}
  </>;
}

function MotionViews({ task }) {
  const [view, setView] = useState("");
  const runs = (task.status === "verifying" ? task.acceptanceProgress : task.result)?.motionStudies || [];
  const available = runs.some(run => !run.invalidVersion && run.frames?.some(f => f.reached));
  const preview = task.plan.motionTask.preview;
  return <>
    <div className="sw-project-actions">
      {preview?.studies?.length > 0 && <Button size="sm" aria-expanded={view === "plan"}
        onClick={() => setView(view === "plan" ? "" : "plan")}>{view === "plan" ? "收起预览" : "预览目标运动"}</Button>}
      {available && <Button size="sm" variant="primary" aria-expanded={view === "measured"}
        onClick={() => setView(view === "measured" ? "" : "measured")}>{view === "measured" ? "收起运动视图" : "运动交互与回放"}</Button>}
    </div>
    {view === "plan" && <PlannedMotion task={task} />}
    {view === "measured" && available && <MotionPlayback task={task} compact />}
  </>;
}

function ProjectProgress({ task, build, progress, finished }) {
  const project = task.plan.mechanicalProject || {};
  const assembly = progress._assembly || {};
  const receipt = replanningUnit(task) ? {} : task.result || task.acceptanceProgress || {};
  const isStatic = isStaticAssembly(task);
  const runs = receipt.motionStudies || [];
  const inputs = project.inputs || {};
  const reused = build.parts.filter(part => inputs[part.id]).length;
  const changed = build.parts.filter(part => inputs[part.id]?.changed).length;
  const motions = build.assembly.motions || [];
  const reached = runs.reduce((n, r) => n + r.frames.filter(f => f.reached).length, 0);
  const total = motions.reduce((n, m, i) => n + (runs[i]?.total ?? m.samples), 0);
  const blocked = !replanningUnit(task) && ["failed", "interrupted"].includes(task.status);
  const saved = finished === build.parts.length;
  const checked = assembly.verifiedReferences || receipt.assemblyReference;
  const delivered = receipt.modelDelivery?.status === "delivered" || !!receipt.assemblyReference;
  const staticOnly = receipt.modelDelivery?.staticOnly || assembly.assemblyPlacement?.staticOnly;
  const manual = receipt.acceptancePending && (task.backgroundReview === "running" ? "active" : "waiting");
  const motionState = manual || receipt.motionAcceptance?.status || (runs.some(r => r.status === "failed") ? "failed"
    : runs.length && runs.length === motions.length && runs.every(r => r.status === "passed") ? "passed"
    : task.status === "completed" || staticOnly ? "incomplete" : runs.length ? "active" : "waiting");
  const active = replanningUnit(task) || ["queued", "executing", "verifying"].includes(task.status);
  const terminal = manual || receipt.projectAcceptance?.status || (!isStatic && task.status === "completed" ? "incomplete" : null);
  const staticComplete = isStatic && !terminal && !blocked && (delivered || task.status === "completed");
  const state = (done, ready) => done ? "passed" : !ready ? "waiting" : blocked ? "failed" : active ? "active" : "waiting";
  const motionTask = task.plan.motionTask;
  const stages = [
    [motionTask ? "复用零件" : "零件", state(saved, true)],
    [motionTask ? "运动总装" : isStatic ? "静态总装" : "总装", state(checked, saved)],
    ["3D 交付", state(delivered, !!checked)],
    ...(!isStatic && motions.length ? [["运动验收", motionState]] : []),
    ...(!isStatic || task.plan.modelRequirements || terminal ? [[isStatic ? "静态验收" : motionTask ? "结果汇总" : "工程验收", terminal || state(false, delivered)]] : []),
  ];
  const faults = [...(project.failures || []), ...(assembly.faults || [])];
  const history = project.history || [];
  const status = { passed: "通过", failed: "未通过", active: "执行中", incomplete: "待复核", waiting: "等待" };
  const mode = { motion: "运动任务", repair: "静态修复", resume: "工程续建", inspect: "总装复测", revise: "设计变更", build: isStatic ? "静态建模" : "机械工程" };
  return <div className="sw-project">
    <div className="sw-project-title">
      <strong>{mode[project.mode] || "机械工程"} · 第 {project.generation || 1} 次</strong>
      <span data-state={terminal || (blocked ? "failed" : staticComplete ? "passed" : "active")}>
        {replanningUnit(task) ? task.status === "executing" ? "已安排重试" : "重新规划中" :
          manual ? (manual === "active" ? "验收中" : "已交付 · 未验收") :
          staticComplete ? (delivered ? "已交付" : "已完成") :
          terminal ? "验收" + status[terminal] : blocked ? "等待恢复" :
          (!isStatic && receipt.stage) || (task.status === "queued" ? "排队中" : active ? "执行中" : "待确认")}
      </span>
    </div>
    <ol className="sw-project-stages" aria-label="机械工程阶段">
      {stages.map(([title, value]) => <li key={title} data-state={value} title={status[value]}>
        <span aria-hidden="true" />{title}<small>{status[value]}</small>
      </li>)}
    </ol>
    {delivered && <div className="sw-delivery-note" role="status">
      <strong>{motionTask ? "运动总装" : isStatic ? "静态总装" : "3D 总装"}已交付</strong>
      <span>{staticOnly ? "固定布局 · 需补建运动配合" :
        motions.length && ["failed", "incomplete"].includes(motionState)
          ? "运动验收需复核，已保存的总装可独立打开和复测" : "已核对总装文件与零件引用"}</span>
    </div>}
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
    {blocked && <p className="sw-project-block">
      {assembly.faults?.length > 1 && <>首次失败 · {assembly.faults[0].node} · <FaultDetail fault={assembly.faults[0]} /><br />重试结果 · </>}
      {task.projectBlock?.detail || task.error || "执行中断"}
      {!checked && (isStatic ? " 已保存的零件仍可复用。" : " 已保存的零件仍可复用，总装相关验收尚未执行。")}</p>}
    {(history.length > 0 || faults.length > 0 || project.revision) && <details>
      <summary>工程版本与修复记录{faults.length > 0 && " · " + faults.length + " 条"}</summary>
      {project.revision && <p>设计版本 {project.revision.slice(0, 10)} · 参数版本 {task.parameterVersion}</p>}
      {history.map(h => <p key={h.taskId}>任务 {h.taskId.slice(0, 8)} · 保留 {h.saved} 种零件 · {h.reason || "已归档"}</p>)}
      {faults.map((f, index) => <div className="sw-project-fault" key={index}>
        <strong>{f.node} · {f.mate || f.tool} · {f.field || f.code}</strong>
        <p><FaultDetail fault={f} /></p>
        {f.rollback && <p>{f.rollback === "restored" ? "已核实回滚" :
          f.rollback === "not_needed" ? "选面阶段停止，尚未写入该配合" : "回滚未确认"}</p>}
        <p>{f.action}</p>
      </div>)}
    </details>}
  </div>;
}

function FaultDetail({ fault }) {
  if (fault.code === "MATE_FACE_NOT_FOUND") {
    return <>{fault.component} 的局部点 [{fault.partPointMm?.join(", ")}] mm 无法唯一定位配合面。{fault.reason}</>;
  }
  if (fault.mate === "gear" && fault.requestedPair && fault.readPair) {
    return <>齿轮配合要求 {fault.components.join(" / ")} 为 {fault.requestedPair.join(" ∶ ")}，
      回读 {fault.readComponents.join(" / ")} 为 {fault.readPair.join(" ∶ ")}，按原顺序换算后不符。</>;
  }
  if (fault.field) return <>{fault.mate} · {fault.field} 期望 {String(fault.expected)} {fault.unit}，
    实测 {String(fault.actual ?? "未读取")} {fault.unit}</>;
  return fault.detail;
}

function ProbeProgress({ probe, diagnosing }) {
  if (!probe) return null;
  const last = probe.steps?.at(-1);
  const state = diagnosing ? "checking" : probe.status;
  return <div className="sw-probe" data-state={state}>
    <div className="sw-motion-heading" role="status">
      <strong>历史装配预检 · {diagnosing ? "正在诊断配合" : probe.phase}</strong>
      {probe.total > 0 && <span>{state === "passed" ? "已复位" : probe.step + " / " + probe.total}</span>}
    </div>
    {probe.study && <span>{probe.study}{probe.target != null && " · 目标 " + Number(probe.target.toFixed(5)) + " " + probe.unit}</span>}
    {!!probe.steps?.length && <details>
      <summary>试驱动 {probe.steps.length} 次 · 最近实测 {last.actual} {last.unit}</summary>
      {probe.steps.map((s,i) => <div key={i} data-state={s.reached && !s.interference && s.transmission?.passed !== false ? "passed" : "failed"}>
        {s.study} · {Number(s.target.toFixed(5))} → {s.actual} {s.unit} · {s.interference || (s.reached ? "主动到位" : "偏离")}
        {s.transmission && <small> · 从动 {s.transmission.actual} {s.transmission.unit}
          {s.transmission.passed ? " · 随动一致" : " · 随动异常"}</small>}
        {s.drive?.angular?.passiveLimit?.restored && <small> · 已恢复限位</small>}
      </div>)}
    </details>}
    {probe.transmissions?.map((plan,i) => <div className="sw-transmission" key={i}>
      <strong>{plan.input} → {plan.output}</strong>
      <small>{plan.mate} · 预计行程 {Number(plan.requiredSpan.toFixed(5))} {plan.outputUnit}</small>
      {plan.passiveLimit && <small>分步求解 · 恢复 {plan.passiveLimit.name} 后取证</small>}
    </div>)}
    {probe.capabilities?.map((c, i) => <small key={i}>{c.study} · {c.method === "temporary_angle" ? "临时角度驱动" :
      c.mode === "solver" ? "求解器驱动" : "配合参数驱动"}</small>)}
    {probe.detail && <span>{probe.detail}</span>}
    {probe.repairs?.length > 0 && <details><summary>装配修复记录 · {probe.repairs.length}</summary>
      {probe.repairs.map(item => <p key={item.attempt}>第 {item.attempt} 次 · {item.detail} {item.action}</p>)}
    </details>}
  </div>;
}

function ParallelUnit({ job, state, task, showPlan, onPreview, events = [] }) {
  let status = state.status || (job.dependent ? "waiting" : "pending");
  if (!replanningUnit(task) && ["failed", "interrupted", "superseded"].includes(task.status) && !["completed", "failed"].includes(status)) {
    status = ["modeling", "planning", "repairing", "verifying", "drawing", "interrupted"].includes(status) ? "interrupted" : "blocked";
  }
  const active = ["planning", "modeling", "repairing", "verifying", "drawing"].includes(status);
  const current = state.operations?.find(operation => operation.id === state.operation);
  const calls = events.filter(event => event.kind === "tool" || event.kind === "mcp");
  const model = events.findLast(event => event.kind === "model");
  const activeCall = calls.findLast(event => event.status === "running");
  const activeModel = events.findLast(event => event.kind === "model" && event.status === "running");
  const retry = events.findLast(event => event.name === "retry_model" && event.status === "running");
  const steps = showPlan ? operationSteps(state, status) : [];
  const label = status === "completed" ? job.completedLabel || statuses.completed : statuses[status];
  return <li className="sw-parallel-unit" data-status={status}>
    <div className="sw-parallel-unit-head">
      <Icon name={status === "completed" ? "check" : status === "failed" ? "alert" : job.icon} />
      <strong title={job.filename}>{job.label || job.filename}</strong>
      <span>{state.worker && active ? `执行器 ${state.worker} · ` : ""}{label}</span>
    </div>
    {state.reused && <small>复用已保存文件 · {state.evidenceReused ? "已核对原始证据" :
      state.versionOnly ? "仅核对文件版本" : "重新核验"}</small>}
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
        active && (retry?.detail || (activeCall ? toolLabel(activeCall) : activeModel ? "模型正在处理" : null))]
        .filter(Boolean).join(" · ")}
    </small>}
    {state.error && <p className="task-warning">{state.error}</p>}
    {job.id && <SolidWorksRetry task={task} unit={job.id} name={job.filename} />}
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

const jointNames = { prismatic: "移动副", revolute: "转动副", cylindrical: "圆柱副" };

function NativeMotionPlan({ task, progress, showPlan, events, open }) {
  const { motionTask: motion, parallelBuild: build, mechanicalProject } = task.plan;
  const state = progress._assembly || {};
  const groups = motion.mechanism?.rigid_groups || [];
  const fixed = motion.mechanism?.fixed_group || [];
  const passive = motion.mechanism?.passive_joints || [];
  const stage = state.motionStage;
  const runs = nativeMotionRuns(task);
  const native = task.result?.nativePreview;
  const refresh = mechanicalProject?.mode === "inspect";
  const saved = build.parts.filter(p => progress[p.id]?.status === "completed").length;
  const active = !["awaiting_confirmation", "completed"].includes(task.status);
  const retrying = replanningUnit(task);
  const problems = build.parts.filter(p => ["failed", "interrupted"].includes(progress[p.id]?.status));
  return <section className="sw-parallel-progress sw-native-plan" aria-label="原生运动任务单">
    <header>
      <strong>{refresh ? "重新读取运动轨迹" : motion.sourceAssembly.split(/[\\/]/).at(-1)}</strong>
      <span>{motion.initialInstances.length} 个实例 · {build.assembly.motions.length} 个驱动工况</span>
    </header>
    {(fixed.length > 0 || groups.length > 0) && <details className="sw-native-groups">
      <summary>{[fixed.length > 0 && `固定 ${fixed.length} 件`,
        groups.length > 0 && `${groups.length} 个刚性组 · 随动 ${groups.reduce((n, g) => n + g.members.length, 0)} 件`
      ].filter(Boolean).join(" · ")}</summary>
      {fixed.length > 0 && <p>固定组　{fixed.join("、")}</p>}
      {groups.map(g => <p key={g.anchor}>{g.anchor}　{g.members.join("、")}</p>)}
    </details>}
    {passive.length > 0 && <details className="sw-native-groups">
      <summary>{passive.length} 个被动运动副</summary>
      {passive.map(p => <p key={p.component}>{p.component} 相对 {p.reference} · {p.axis} 轴{jointNames[p.joint]}</p>)}
    </details>}
    {build.assembly.motions.map((m, i) => {
      const run = runs[i];
      const unit = m.kind === "linear" ? "mm" : "°";
      const type = jointNames[m.joint] || (m.kind === "linear" ? "移动副" : "转动副");
      const transmission = { gear: "定比", screw: "螺旋", rack_pinion: "齿轮齿条" }[m.coupling];
      return <details key={i} className="sw-native-axis">
        <summary>
          <b>{m.direction < 0 ? "−" : ""}{m.axis}</b>
          <span>{m.name}<small>{type} · 初态 {m.initial} {unit}</small></span>
          <span>{m.start} ～ {m.end} {unit}
            {run && <small>{run.frames.length < 2 ? "未能试动" :
              run.frames.length < run.total ? "部分可动" : "已读取轨迹"}</small>}</span>
        </summary>
        <p>{m.instance || m.driver} 相对 {m.reference_instance || m.reference}
          {m.limit ? " · 原生限位" : m.drive_mode === "dimension" ? " · 尺寸驱动" : ""}
          {m.follower && ` · ${transmission || ""}传动 → ${m.follower_instance || m.follower}`}</p>
        {!groups.length && !!m.rigid_group?.length && <p>随动　{motion.initialInstances.filter(item => m.rigid_group.includes(item.part))
          .map(item => item.name).join("、")}</p>}
        {run?.warnings?.length > 0 && <p className="task-warning">{run.warnings[0]}</p>}
      </details>;
    })}
    {showPlan && <small>输出　{build.assembly.filename} · 复用 {build.parts.length} 种零件</small>}
    {active && <small role="status">{task.status === "verifying" ? task.acceptanceProgress?.stage || "正在读取原生运动" :
      saved < build.parts.length ? `核对零件版本 ${saved} / ${build.parts.length}` :
      [state.status === "modeling" && stage ? (stage.completed ? `${stage.name}已完成` : stage.name) : statuses[state.status],
        state.restoredSteps > 0 && `已恢复 ${state.restoredSteps} 步`].filter(Boolean).join(" · ")}</small>}
    {active && state.total > 0 && state.status === "modeling" &&
      <progress max={state.total} value={state.done || 0} aria-label="运动总装建模进度" />}
    {!retrying && hasNativeMotion(task) && open &&
      <Button variant="primary" size="sm" icon="eye" onClick={() => open("_motion")}>预览运动</Button>}
    {native && !hasNativeMotion(task) && <p className="task-warning">
      {native.error || "总装已保存，暂无可拖动的原生轨迹。展开运动副查看原因。"}</p>}
    <MotionRequirements rows={task.plan.modelRequirements?.parameters} motion={motion} />
    {!!(state.error || task.error) && !retrying && <p className="task-warning">{state.error || task.error}</p>}
    {problems.map(p => <p key={p.id} className="task-warning">{p.filename} · {progress[p.id].error}</p>)}
    {showPlan && <details>
      <summary>装配与操作详情</summary>
      {motion.note && <p>{motion.note}</p>}
      <ul className="sw-parallel-units">
        <ParallelUnit job={{ ...build.assembly, id: "_assembly", label: "运动总装", dependent: true, icon: "block" }}
          state={state} events={events.get("_assembly")} task={task} showPlan onPreview={open && (() => open("_assembly"))} />
        {build.parts.map(p => <ParallelUnit key={p.id} job={{ ...p, icon: "block" }} state={progress[p.id] || {}}
          events={events.get(p.id)} task={task} showPlan onPreview={open && (() => open(p.id))} />)}
      </ul>
    </details>}
    {!showPlan && <SolidWorksRetry task={task} unit="_assembly" name={build.assembly.filename} />}
  </section>;
}

export default function SolidWorksParallelProgress({ task, showPlan = false, beforePreview }) {
  const openPartPreview = useOpenPartPreview();
  const build = task.plan.parallelBuild;
  const progress = visibleParallelProgress(task);
  const unitEvents = new Map();
  for (const run of Object.values(task.activityRuns || {})) {
    for (const event of run.events || []) {
      if (!event.unit || event.unit === replanningUnit(task)) continue;
      if (event.name !== "retry_model" && !["model", "tool", "mcp"].includes(event.kind)) continue;
      if (!unitEvents.has(event.unit)) unitEvents.set(event.unit, []);
      unitEvents.get(event.unit).push(event);
    }
  }
  if (task.plan.motionTask && build.assembly?.motions?.length && !task.result?.motionStudies?.length) {
    return <NativeMotionPlan task={task} progress={progress} showPlan={showPlan} events={unitEvents}
      open={openPartPreview && (id => { beforePreview?.(); openPartPreview(task.id, id); })} />;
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
    {task.plan.motionTask && <>
      <MotionRequirements rows={task.plan.modelRequirements?.parameters} motion={task.plan.motionTask} />
      {!replanningUnit(task) && <MotionViews task={task} />}
    </>}
    <div className="sw-parallel-summary" role="status">
      {!build.assembly && <strong>零件 {finished} / {build.parts.length} 已保存</strong>}
      {(planning > 0 || modeling > 0 || repairing > 0) && <span>{[
        planning && `${planning} 项规划中`, modeling && `${modeling} 项建模中`, repairing && `${repairing} 项修复中`,
      ].filter(Boolean).join(" · ")}</span>}
    </div>
    {!build.assembly && task.error && !replanningUnit(task) && <p className="task-warning">{task.error}</p>}
    {task.solidworksRetryTargets?.length > 0 && !task.dependencyPending && !replanningUnit(task) &&
      <small>重试会重新规划并执行所选项，复用其他已完成的零件。{build.assembly && "零件齐备后继续总装。"}</small>}
    {showPlan && build.shared_requirements && <details><summary>共享设计要求</summary><p>{build.shared_requirements}</p></details>}
    {showPlan && build.staticDeferred && <details className="sw-motion-plan">
      <summary>静态验收待复核</summary>
      {Object.entries(build.staticDeferred).map(([id, reason]) => <p key={id}>{id} · {reason}</p>)}
    </details>}
    {showPlan && isStaticAssembly(task) && task.plan.motionIntent?.parameters?.length > 0 && <details className="sw-motion-plan">
      <summary>静态总装交付后可选运动任务</summary>
      {task.plan.motionIntent?.parameters?.map(row => <p key={row.id}>{row.id} · {row.parameter}　{row.specification}</p>)}
      <p>运动要求仅作为静态建模的设计依据。</p>
    </details>}
    {build.assembly?.motions?.length > 0 && <details className="sw-motion-plan" open={showPlan && !!task.plan.motionTask}>
      <summary>运动任务单 · {build.assembly.motions.length} 个工况</summary>
      {task.plan.motionTask && <p>源总装　{task.plan.motionTask.sourceAssembly.split(/[\\/]/).at(-1)} · 复用 {build.parts.length} 种零件
        {task.plan.motionTask.note && <><br />补充要求　{task.plan.motionTask.note}</>}</p>}
      {build.assembly.motions.map((m, i) => {
        const unit = m.kind === "linear" ? "mm" : "°";
        return <article className="sw-motion-case" key={i}>
          <strong>{i + 1}　{m.name}</strong>
          <p>{m.instance || m.driver} 相对 {m.reference_instance || m.reference} · {m.direction < 0 ? "−" : "+"}{m.axis} 轴
            {m.kind === "linear" ? "平移" : "旋转"}</p>
          <div className="sw-project-metrics">
            <span>范围 <b>{m.start} ～ {m.end} {unit}</b></span>
            <span>初态 <b>{m.initial} {unit}</b></span>
            <span>{m.limit ? "原生限位" : "采样范围"} · 至少 {m.samples} 个姿态</span>
          </div>
          {m.limit && <p>原生限位　{m.start + (m.datum_offset || 0)} ～ {m.end + (m.datum_offset || 0)} {unit} · 初值 {m.initial + (m.datum_offset || 0)} {unit}</p>}
          {!!m.rigid_group?.length && <p>刚性随动　{m.rigid_group.join("、")}</p>}
          {!!m.stationary?.length && <p>保持静止　{m.stationary.join("、")}</p>}
          {m.follower && <p>从动件　{m.follower} · {m.follower_axis} 轴</p>}
          {m.checks?.map(c => {
            const row = task.plan.modelRequirements?.parameters?.find(r => r.id === c.requirement);
            const binding = build.assembly.interfaces?.find(item => item.requirement === c.requirement);
            const method = motionMethods[binding?.operation || c.operation] || "装配接口";
            const pair = [binding?.left, binding?.right].filter(Boolean).map(s => s.instance || s.part);
            return <div className="sw-motion-binding" key={c.requirement}>
              <span>{c.requirement} · {row?.parameter || method}　{row?.specification}
                <small>{method}{pair.length > 0 && " · " + pair.join(" / ")}{row?.axis && " · " + row.axis + " 轴"}</small>
              </span>
              <b>{c.at?.length ? "驱动值 " + c.at.join("、") + " " + unit : "全工况"}</b>
            </div>;
          })}
        </article>;
      })}
    </details>}
    <ul className="sw-parallel-units">
      {build.parts.map(part => <ParallelUnit key={part.id} job={{ ...part, icon: "block" }}
        state={progress[part.id] || {}} events={unitEvents.get(part.id)} task={task} showPlan={showPlan} onPreview={openPartPreview && (() => {
          beforePreview?.();
          openPartPreview(task.id, part.id);
        })} />)}
      {build.assembly && <ParallelUnit job={{ ...build.assembly, id: "_assembly",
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
