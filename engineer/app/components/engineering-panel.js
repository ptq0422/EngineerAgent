"use client";

import { Fragment, useEffect, useId, useRef, useState } from "react";
import CadVisualReview from "./cad-visual-review";
import { requirementView } from "../lib/solidworks-requirements.mjs";
import SolidWorksToolDirectory from "./solidworks-tool-directory";
import SolidWorksParallelProgress from "./solidworks-parallel-progress";
import SolidWorksRetry from "./solidworks-retry";
import TaskTimeline from "./task-timeline";
import WorkflowStepList from "./workflow-step-list";
import { WorkbenchPreviewButton } from "./file-preview";
import DwgPreview from "./dwg-preview";
import Icon from "./ui-icon";
import SolidWorksResult, { AcceptanceButton, isBuildInspection, SolidWorksLiveButton, SolidWorksFilePreview, solidWorksResultFiles } from "./solidworks-result";
import EmptyState from "./ui/empty-state";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";
import ToolCallList from "./tool-call-card";
import { solidWorksFirstFailure, solidWorksReviewSteps, solidWorksToolLabel } from "../lib/solidworks-review";
import useThreadTasks, { activeTaskStatuses } from "../hooks/use-thread-tasks";
import { WebReferences } from "./web-reference";
import TaskAcceptance, { AcceptanceProgress, CadDeliveryStatus, hasTaskAcceptance, RequirementSourceCell, SolidWorksConditions, TaskVersion, taskValue } from "./task-acceptance";
import TaskReviewSummary, { modificationScopes } from "./task-review-summary";
import { templateProfileSummary } from "../lib/cad-template-profile";
import { TaskExecutionTime } from "./engineering-time";
import TaskStatus from "./task-status";
import { currentTask, replanningUnit, taskLabels } from "../lib/task-progress.mjs";
const kinds = { create: "生成图纸", modify: "修改图纸", wps: "生成文档", solidworks: "SolidWorks 零件", solidworks_mcp: "SolidWorks MCP", cad_component: "创建项目组件" };
const propertyNames = { radius: "半径", center: "圆心", start: "起点", end: "终点", insertion_point: "插入点",
  layer: "图层", color_index: "颜色索引", text: "文字", vertices: "顶点", bulges: "凸度", closed: "闭合",
  witnesses: "测量点", dimension_point: "尺寸线位置", measurement: "实测尺寸", text_override: "尺寸文字覆盖", rotation_angle: "方向角" };
const properties = value => Object.entries(value || {}).map(([key, item]) => `${propertyNames[key] || key} ${taskValue(item)}`).join(" · ");
const show = value => typeof value === "object" ? JSON.stringify(value) : String(value ?? "—");
const shapeNames = { circle: "圆", line: "直线", polyline: "多段线", block: "图块" };
const tabs = [
  { id: "tasks", label: "任务单", icon: "task" },
  { id: "results", label: "成果", icon: "folder" },
];

function WorkflowSteps({ task }) {
  const stages = task.plan.geometry?.stages || [];
  const stagedModel = Boolean(task.plan.modelingStage);
  const runs = Object.values(task.activityRuns ?? {}).filter(run => !run.id.startsWith("continuation:"));
  const recoveryEvents = runs.at(-1)?.events ?? [];
  const hasStep = name => recoveryEvents.some(event => event.kind === "step" && event.name === name);
  const operation = {
    create: [["prepare", "准备图纸"], ...(stages.length ? stages.map((stage, index) =>
      [`draw_${index + 1}`, stage.title, `${stage.entity_count} 个图元`]) : [["draw_1", "绘制图元"]]),
      ...(Object.keys(task.plan.geometry?.title_fields ?? {}).length ? [["fill_title", "填写标题栏"]] : [])],
    modify: [["prepare", "核对原图副本"], ["apply", "修改图元"]],
    solidworks: [
      ...(task.status === "completed" && !task.result?.measuredProfile ? [] : [["connect", "连接 SolidWorks MCP"]]),
      ["prepare", "创建零件"], ["sketch", "批量绘制草图"], ["extrude", "拉伸实体"],
    ],
    cad_component: [],
    solidworks_mcp: stagedModel ? solidWorksReviewSteps(task.plan) : [
      ...(task.plan.inputCheckpoint ? [["_open_checkpoint", "打开上一阶段模型副本"]] : []),
      ...(hasStep("reconnect") ? [["reconnect", "重新连接 SolidWorks"]] : []),
      ...(hasStep("repair_plane") ? [["repair_plane", "核对并修复草图基准面"]] : []),
      ...(task.plan.geometryGuard || task.partBatch ? solidWorksReviewSteps(task.plan) :
        (task.plan.operations?.map(step => [step.id, solidWorksToolLabel(step.tool) || step.tool]) ?? [])),
    ],
    wps: [["replace", "写入设计章节"]],
  }[task.kind];
  const planned = task.kind === "wps" && !task.plan.documentSections ? [
    ["project_sources", "检索项目资料", task.plan.projectScoped ? `${task.plan.projectSources?.length || 0} 个资料片段` : "无绑定目录"],
    ["read_template", "读取模板"], ["draft", "编制章节"],
  ] : [];
  const componentSteps = (task.plan.projectComponents || []).map(component =>
    ["component_" + component.component_id, "保存 " + component.name]);
  const execution = task.kind === "cad_component" ? [...componentSteps, ["deliver", "登记组件库"]]
    : task.kind === "solidworks_mcp" ? (stagedModel ? [...operation, ["_verify_checkpoint", "保存并复验本阶段模型"]]
      : [...operation, ["deliver", task.partBatch ? "交付本批零件" : "保存执行报告"]])
    : [...componentSteps, ...operation, ["save", "保存"], ["validate", "校验"], ["deliver", "交付"]];
  const latest = runs.filter(run => run.id !== "planning").at(-1);
  const events = new Map((latest?.events ?? []).filter(event => event.kind === "step").map(event => [event.name, event.status]));
  const savedCount = task.progressCheckpoint?.completed ?? task.plan.resumeCheckpoint?.completed ?? 0;
  const savedSteps = new Set((task.plan.operations ?? []).slice(0, savedCount).map(step => step.id));
  const statusFor = id => {
    if (task.status === "completed") return id === "deliver" && (task.result?.saveError || task.error) ? "failed" : "done";
    const node = task.nodeStates?.[id]?.status;
    if (node === "completed") return "done";
    if (task.status === "failed" && node === "repairing") return "failed";
    if (task.status !== "queued" && ["running", "repairing", "failed"].includes(node)) return node;
    if (savedSteps.has(id)) return "done";
    return task.status === "queued" ? "waiting" : events.get(id) || "waiting";
  };
  return <section aria-label="工作流步骤">
    <h4>{task.plan.taskGraph ? "建模任务图" : stagedModel ? "建模步骤" : "工作流步骤"}</h4>
    {stagedModel && !operation.length ? <p>这张旧任务单只包含核对操作。可在对话中继续规划实际建模步骤。</p> :
    <WorkflowStepList steps={[...planned, ...execution].map(([id, label, detail]) => ({
      id, label, detail, status: planned.some(([key]) => key === id) ? "done" : statusFor(id),
      dependencies: task.plan.taskGraph?.[id], repair: task.nodeStates?.[id]?.repair,
    }))} />}
  </section>;
}

function GeometryTable({ entities, unit }) {
  return <div className="confirmation-scroll"><table className="geometry-table">
    <caption>生成参数{unit && <small>{unit}</small>}</caption>
    <thead><tr><th scope="col">图形</th><th scope="col">尺寸、位置与规格</th></tr></thead>
    <tbody>{entities.map((entity, index) => {
      const points = entity.points ?? [];
      const pointLabel = { circle: "圆心", block: "插入点", line: "端点", polyline: "顶点" }[entity.kind];
      const coordinates = points.map(point => `(${point.join(", ")})`).join(" → ");
      return <tr key={index}>
        <th scope="row"><span className="shape-badge"><Icon name={entity.kind} />{shapeNames[entity.kind] || entity.kind}</span></th>
        <td><dl className="shape-spec">
          {entity.radius != null && <div><dt>直径</dt><dd>⌀ {entity.radius * 2}</dd></div>}
          {entity.closed && <div><dt>轮廓</dt><dd>闭合</dd></div>}
          {entity.component_id && <div><dt>组件</dt><dd>{entity.component_id}</dd></div>}
          <div className="shape-points"><dt>{pointLabel}</dt><dd>{points.length > 3
            ? <details><summary>{points.length} 个坐标</summary><code>{coordinates}</code></details>
            : <code>{coordinates}</code>}</dd></div>
        </dl></td>
      </tr>;
    })}</tbody>
  </table></div>;
}

function AnnotationTable({ geometry }) {
  const dimensions = geometry?.dimensions || [];
  const texts = geometry?.texts || [];
  if (!dimensions.length && !texts.length) return null;
  return <div className="confirmation-scroll"><table className="geometry-table">
    <caption>工程图表达设置</caption>
    <thead><tr><th scope="col">类型</th><th scope="col">内容与位置</th></tr></thead>
    <tbody>
      {dimensions.map((item, index) => <tr key={`dimension-${index}`}><th>尺寸标注</th>
        <td>{item.kind} · {item.points.map(point => `(${point.join(", ")})`).join(" → ")} · 图层 {item.layer || "当前图层"}</td></tr>)}
      {texts.map((item, index) => <tr key={`text-${index}`}><th>{item.role === "view" ? "视图名称" : item.role === "title" ? "标题栏" : "技术说明"}</th>
        <td>{item.content} · 插入点 ({item.insertion_point.join(", ")}) · 字高 {item.height} · 图层 {item.layer || "当前图层"}</td></tr>)}
    </tbody>
  </table></div>;
}

export function SolidWorksRequirements({ requirements, title = "必要建模参数" }) {
  const { parameters, notice } = requirements;
  const { rows, target, source, unit } = requirementView(parameters);
  const summary = [target && "对象 " + target, unit && "尺寸单位 " + unit, source && "来源 " + source].filter(Boolean);
  return <section aria-label={title}>
    <h4>{title}</h4>
    {notice && <p>{notice}</p>}
    {summary.length > 0 && <p>{summary.join("　·　")}</p>}
    <SolidWorksConditions conditions={requirements.conditions} commonTarget={target} />
    {requirements.issues?.map((issue, i) => <p role="alert" key={i}>待澄清 · {issue}</p>)}
    {requirements.rejected?.map((item, i) => <p key={i}>来源待核对 · {item.parameter} · {item.reason}</p>)}
    {parameters.length ? <div className="confirmation-scroll" role="region" tabIndex={0} aria-label="必要建模参数表">
      <table>
        <thead><tr>{!target && <th scope="col">对象</th>}<th scope="col">参数</th><th scope="col">规格</th>
          <th scope="col">{requirements.format === "checklist-v1" ? "来源与原文依据" : "来源与规格原文"}</th></tr></thead>
        <tbody>{rows.map(({ id, target: owner, parameter, specification, criteria, comparison, rule }, index) =>
          <tr key={id || index}>
            {!target && <td>{owner || "—"}</td>}
            <th scope="row">{parameter}{id && <small>{id}</small>}</th>
            <td>{specification}{rule?.instances > 1 && <small>逐一核对 {rule.instances} 处</small>}{criteria && <small>验收条件</small>}
              {comparison?.unit && comparison.unit !== unit && <small>单位 {comparison.unit === "count"
                ? (rule?.op === "component_type_count" ? "种" : "个") : comparison.unit}</small>}
              {comparison?.tolerance != null && <small>允许偏差 ±{comparison.tolerance}{" "}
                {comparison.toleranceUnit ?? comparison.unit}</small>}</td>
            <RequirementSourceCell row={rows[index]} />
          </tr>
        )}</tbody>
      </table>
    </div> : <p>本轮资料中未整理出明确的必要参数。</p>}
  </section>;
}

function CadPlanTable({ plan, requirements = plan?.requirements ?? [] }) {
  if (!plan) return null;
  const entries = [
    ...plan.features.map(item => ({ id: item.id, group: "特征", kind: item.kind, inputs: { view: item.view, geometry: item.geometry }, outputs: item.properties })),
    ...plan.views.map(item => ({ id: item.id, group: "视图", kind: item.name ? `${item.kind} · ${item.name}` : item.kind, inputs: { parent_view: item.parent_view, origin: item.origin, direction: item.direction, scale: item.scale, coordinate_space: item.coordinate_space, section: item.section }, outputs: {} })),
    ...plan.operations.map(item => ({ id: item.id, group: "操作", kind: item.kind, inputs: item.inputs, outputs: { outputs: item.outputs, parameters: item.parameters, depends_on: item.depends_on } })),
    ...plan.annotations.map(item => ({ id: item.id, group: "标注", kind: item.kind, inputs: item.inputs, outputs: { outputs: item.outputs, parameters: item.parameters, depends_on: item.depends_on } })),
    ...requirements.filter(item => item.kind !== "request_coverage").map(item => ({
      id: item.id || item.kind, group: item.source_sha256 ? "资料验收" : `验收 · ${item.severity}`, kind: item.kind,
      inputs: { target: item.target, view: item.view, ...(item.source && { source: item.source }) },
      outputs: item.source_expected ?? item.expected,
    })),
  ];
  return <section className="confirmation-scroll" aria-label="v2 工程图计划">
    <table className="geometry-table">
      <caption>工程图计划 · v{plan.plan_version} · {plan.unit}</caption>
      <thead><tr><th scope="col">类别 / ID</th><th scope="col">类型</th><th scope="col">输入 / 参数</th><th scope="col">输出</th></tr></thead>
      <tbody>{entries.map((item, index) => <tr key={`${item.group}-${item.id}-${index}`}>
        <th scope="row">{item.group}<small>{item.id}</small></th>
        <td>{item.kind}</td>
        <td>{taskValue(item.inputs)}</td>
        <td>{taskValue(item.outputs)}</td>
      </tr>)}</tbody>
    </table>
    {Object.keys(plan.coordinate_system || {}).length > 0 && <p>坐标系 {taskValue(plan.coordinate_system)}</p>}
    {Object.keys(plan.presentation || {}).length > 0 && <p>呈现设置 {taskValue(plan.presentation)}</p>}
  </section>;
}

function DrawingCoverage({ checklist }) {
  if (!checklist?.length) return null;
  return <div className="confirmation-scroll">
    <table className="geometry-table">
      <caption>需求完整性</caption>
      <thead><tr><th scope="col">验收要求</th><th scope="col">预期</th><th scope="col">任务单</th></tr></thead>
      <tbody>{checklist.map(item => <tr key={item.id}>
        <th scope="row">{item.source}</th><td>{item.minimum ? `至少 ${item.expected}` : item.expected}</td><td>{item.planned}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function openTaskDrawing(task, threadId, name) {
  window.dispatchEvent(new CustomEvent("engineering-artifact-open", {
    detail: { threadId, cadId: task.result?.cadId || task.id, name },
  }));
}

function hasVisibleSuccessor(task, tasks) {
  return task.projectSuccessor && !tasks.find(item => item.id === task.projectSuccessor)?.plan.staticRepair;
}

export function TaskReviewDialog({ task, tasks = [], threadId, currentVersion, view, setView, refresh, onClose, stopButton, stopFeedback }) {
  const dialog = useRef(null);
  const heading = useRef(null);
  const titleId = useId();
  const completed = task.status === "completed";
  const acceptance = view === "acceptance";
  const canViewAcceptance = hasTaskAcceptance(task);
  const solidworks = task.kind.startsWith("solidworks");
  const modelFile = solidworks && completed && solidWorksResultFiles(task, threadId)[0];
  const name = (task.plan.deliveryProgress && task.plan.outputTitle) || task.result?.filename || task.plan.outputTitle || kinds[task.kind];
  useEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);
  useEffect(() => {
    heading.current?.focus();
    dialog.current?.querySelector(".task-review-content")?.scrollTo(0, 0);
  }, [task.id, view]);

  return <dialog data-cad-acceptance={acceptance && ["create", "modify"].includes(task.kind) || undefined}
    data-model-acceptance={acceptance && solidworks || undefined}
    data-cad-review={["create", "modify"].includes(task.kind) || undefined}
    className={`task-review-dialog engineering-review-dialog${task.plan.parallelBuild ? " engineering-review-dialog--parallel" : ""}`}
    ref={dialog} aria-labelledby={titleId} data-tutorial-task={task.id}
    onClose={event => { if (!event.currentTarget.open) onClose(); }}>
    <div className="task-review-frame">
      <header className="task-review-header">
        <div>
          <span className="task-review-context">{acceptance && isBuildInspection(task) ? "建模检查" : task.plan.motionTask ? (acceptance ? "运动验收" : "运动任务单")
            : task.plan.staticRepair ? (acceptance ? "修复验收" : "静态修复工单")
            : task.plan.stageKind === "static" ? "静态建模任务单"
            : acceptance ? (solidworks ? "模型验收" : "图纸验收") : "任务单"}</span>
          <h2 id={titleId} ref={heading} tabIndex={-1}>{name}</h2>
        </div>
        {(!acceptance || !completed || !["create", "modify"].includes(task.kind) || task.reportOutdated || task.result?.saveError) &&
          <TaskStatus task={task} role="status" />}
        <IconButton icon="close" label="关闭任务窗口" onClick={() => dialog.current.close()} />
      </header>
      <div className="task-review-content" data-tutorial-target="task-content">
        {!acceptance && <AcceptanceProgress task={task} />}
        {acceptance ? <>
          <TaskVersion task={task} currentVersion={currentVersion} result={completed} />
          {completed && task.result?.verified && ["create", "modify"].includes(task.kind) &&
            <CadVisualReview task={task} threadId={threadId} refresh={refresh} />}
          <TaskAcceptance task={task} />
        </> : <Plan key={`${task.id}:${task.revision}`} task={task} threadId={threadId} currentVersion={currentVersion} refresh={refresh}
          showSuccessor={hasVisibleSuccessor(task, tasks)}
          closeReview={() => dialog.current?.close()} />}
      </div>
      {(canViewAcceptance || acceptance || modelFile || stopButton || (solidworks && task.parallelProgress?._model?.preview)) && <footer className="task-review-footer">
        {acceptance ? <Button size="sm" onClick={() => setView("plan")}>查看任务单</Button> :
          canViewAcceptance && <AcceptanceButton task={task} threadId={threadId} data-tutorial-target="acceptance-view"
            onView={() => setView("acceptance")} />}
        {completed && ["create", "modify"].includes(task.kind) && <Button size="sm" variant="primary" icon="eye"
          aria-controls="workbench-preview" data-tutorial-target="acceptance-drawing" onClick={() => {
          dialog.current.close();
          openTaskDrawing(task, threadId, name);
        }}>打开图纸</Button>}
        <SolidWorksLiveButton task={task} />
        {modelFile && <SolidWorksFilePreview file={modelFile} variant="primary" />}
        {acceptance && task.kind === "solidworks_mcp" && completed && <a className="icon-label"
          href={"/api/tasks?" + new URLSearchParams({ thread: threadId, file: task.id, report: "1" })} download>下载执行报告</a>}
        {stopFeedback}{stopButton}
      </footer>}
      <div className="workbench-tutorial-slot" data-tutorial-slot />
    </div>
  </dialog>;
}

function PartDimensions({ part }) {
  const bolt = part.bolt_pattern;
  return <dl className="shape-spec">
    <div><dt>外径</dt><dd>{part.outer_diameter} mm</dd></div>
    <div><dt>厚度</dt><dd>{part.thickness} mm</dd></div>
    {part.bore_diameter > 0 && <div><dt>中心通孔</dt><dd>⌀{part.bore_diameter} mm</dd></div>}
    {bolt && <div><dt>安装通孔</dt><dd>{bolt.count} × ⌀{bolt.hole_diameter} mm · PCD {bolt.pitch_diameter} mm</dd></div>}
  </dl>;
}

function focusWorkOrder(threadId, taskId, view = "plan") {
  window.dispatchEvent(new CustomEvent("engineering-task-focus", {
    detail: { threadId, taskId, kind: "solidworks_mcp", view },
  }));
}

export function MotionHistory({ tasks, linked }) {
  const [selected, setSelected] = useState("");
  const projects = new Map();
  for (const item of tasks) {
    const source = item.plan.motionTask?.sourceAssembly;
    if (!source || item.outdated || item.continuation?.taskId) continue;
    if (!projects.has(source)) projects.set(source, []);
    projects.get(source).push(item);
  }
  if (!projects.size) return null;
  const project = projects.has(selected) ? selected : projects.keys().next().value;
  const children = projects.get(project);
  const child = children[0];
  const byId = new Map(tasks.map(row => [row.id, row]));
  const showTimeline = ![...linked].some(id => currentTask(id, byId)?.id === child.id);
  const actions = <div className="sw-motion-history">
    <div className="sw-project-title">
      {projects.size > 1 ? <select aria-label="选择运动源总装" value={project} onChange={e => setSelected(e.target.value)}>
        {Array.from(projects.keys(), path => <option key={path} value={path} title={path}>
          {path.split(/[\\/]/).at(-1)}
        </option>)}
      </select> : <strong title={project}>{project.split(/[\\/]/).at(-1)} · 运动任务</strong>}
    </div>
    {children.length > 1 && <details className="task-timeline-details">
      <summary><Icon name="chevron" />历史运动任务单<span>{children.length - 1} 份</span></summary>
      {children.slice(1).map(item => <Button size="sm" key={item.id}
        onClick={() => focusWorkOrder(child.thread, item.id)}>{item.plan.outputTitle} · {new Date(item.createdAt).toLocaleString()}</Button>)}
    </details>}
  </div>;
  if (showTimeline) return <TaskTimeline task={child} key={child.id} threadId={child.thread}>{actions}</TaskTimeline>;
  if (children.length === 1 && projects.size === 1) return null;
  return <section className="task-timeline" aria-label="历史运动任务单">
    <header className="task-timeline-head"><Icon name="task" /><strong>历史运动任务单</strong></header>
    {actions}
  </section>;
}

function ResultRow({ task, threadId, currentVersion, onAcceptance }) {
  const wps = task.kind === "wps";
  const solidworks = task.kind === "solidworks";
  const name = task.result?.filename || task.result?.savedPath?.split(/[\\/]/).at(-1) ||
    task.plan.outputTitle || (wps ? "Word 文档" : solidworks ? "SolidWorks 零件" : "DWG 图纸");
  const fileUrl = `/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id })}`;
  if (task.kind === "cad_component") return <li className="result-row">
    <span className="result-icon"><Icon name="block" /></span>
    <div className="result-description">
      <strong>项目组件</strong>
      {task.result?.projectComponents?.map(item => <small key={item.component_id} title={item.path}>{item.name}</small>)}
    </div>
    <div className="result-actions"><a className="icon-label" href={fileUrl}>创建记录</a></div>
  </li>;
  if (solidworks || task.kind === "solidworks_mcp") {
    const otherFiles = solidWorksResultFiles(task, threadId).slice(1);
    return <li className="model-result">
      <SolidWorksResult task={task} threadId={threadId}
        onAcceptance={hasTaskAcceptance(task) ? () => onAcceptance(task.id) : undefined} />
      {otherFiles.length > 0 && <details className="task-history">
        <summary>其他成果 ({otherFiles.length})</summary>
        <ul className="result-files" aria-label="其他成果文件">{otherFiles.map(file =>
          <li key={file.url} className="result-file">
            <Icon name={file.kind === "slddrw" ? "drawing" : "file"} />
            <span className="result-file-name" title={file.name}>{file.name}</span>
            <div className="result-file-actions">
              <SolidWorksFilePreview file={file} />
              <a className="icon-label" href={file.url} download aria-label={`下载 ${file.name}`}>下载</a>
            </div>
          </li>)}</ul>
      </details>}
    </li>;
  }
  const cadResult = ["create", "modify"].includes(task.kind);
  return <li className={cadResult ? "result-row cad-result" : "result-row"}>
    <span className="result-icon"><Icon name={wps ? "file" : "drawing"} /></span>
    <div className="result-description">
      <div className="result-name" title={name}>{name}</div>
      {wps && task.result?.draft && <small className="task-warning">草稿 · {task.result.reviewWarnings.length} 项待复核，请查看任务单</small>}
      {!wps && <CadDeliveryStatus task={task} compact />}
      {task.reportOutdated && <small className="task-warning">历史报告，仅适用于修订前的图纸</small>}
      {!wps && <TaskVersion task={task} currentVersion={currentVersion} result showDesktop={cadResult} />}
      {!cadResult && task.result?.desktopOpened && <small>已在 AutoCAD 中打开</small>}
      {task.result?.desktopOpenWarning && <small className="task-warning" role="status">{task.result.desktopOpenWarning}</small>}
    </div>
    <div className="result-actions" data-tutorial-artifact={task.result?.cadId}>
      {wps
        ? (task.plan.planVersion === 2 && !task.result?.preview ? null : <WorkbenchPreviewButton name={name} path={task.result?.savedPath} url={fileUrl + "&preview=1"}
            tutorialTarget="wps-result-open" />)
        : <Button variant={cadResult ? "secondary" : "ghost"} size="sm" icon="eye" aria-label={"预览 " + name}
            aria-controls="workbench-preview" onClick={() => openTaskDrawing(task, threadId, name)}>预览</Button>}
      {!wps && <Button icon="task" size="sm" aria-haspopup="dialog" data-tutorial-target="acceptance-open"
        onClick={() => onAcceptance(task.id)}>查看验收</Button>}
      {wps && <a className="result-preview icon-label" href={fileUrl} aria-label={`下载 ${name}`} data-tutorial-target="wps-download">
        <Icon name="file" />下载 Word
      </a>}
    </div>
  </li>;
}

async function action(threadId, body) {
  const response = await fetch("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...body, thread_id: threadId }) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || (typeof data.detail === "string" && data.detail) || "任务操作失败。");
  return data;
}

function Plan({ task, threadId, refresh, currentVersion, closeReview, showSuccessor }) {
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const plan = task.plan;
  const [motionNote, setMotionNote] = useState(plan.pendingMotion?.note || "");
  const originalTargets = [...new Set((plan.rows ?? []).map(row => row.handle))];
  const scopeOptions = [...new Set((plan.seedRows ?? []).map(row => row.handle))];
  const [selected, setSelected] = useState(originalTargets);
  const scopeChanged = task.kind === "modify" && !plan.geometryEditGroup && plan.scope === "selected" &&
    (originalTargets.length !== selected.length || originalTargets.some(handle => !selected.includes(handle)));
  const hatchCount = plan.runtimeOperations?.filter(operation => operation.kind === "hatch").length ?? 0;
  const fileUrl = `/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id })}`;
  const outdated = task.outdated || (task.parameterVersion != null && currentVersion != null && task.parameterVersion !== currentVersion);
  const waitingForDependency = ["awaiting_confirmation", "queued"].includes(task.status)
    && Boolean(plan.dependsOn) && task.dependencyPending !== false;
  const canConfirm = task.status === "awaiting_confirmation" && !outdated && !task.reportOutdated && !task.pendingWebRecommendation && !waitingForDependency;
  const canRetry = !["solidworks", "solidworks_mcp"].includes(task.kind) && task.status === "failed" && task.retryable !== false &&
    task.confirmedRevision === task.revision && !outdated && !task.reportOutdated;
  async function run(body) {
    setBusy(true); setError(""); setAgreed(false);
    try {
      const updated = await action(threadId, { task_id: task.id, revision: task.revision, ...body });
      if (["resume_project", "inspect_project"].includes(body.action)) {
        await refresh();
        window.dispatchEvent(new CustomEvent("engineering-task-focus", {
          detail: { threadId, taskId: updated.id, kind: updated.kind, view: "plan" },
        }));
      }
      if (body.action === "confirm" || body.action === "retry") {
        window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail: { threadId, task: updated } }));
      }
      if (body.action === "confirm") closeReview();
    }
    catch (e) {
      setError(e.message);
    }
    finally { await refresh().catch(() => {}); setBusy(false); }
  }
  useEffect(() => {
    if (!previewOpen || task.kind !== "modify") return;
    const controller = new AbortController();
    fetch(fileUrl + "&preview=1", { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error((await response.json()).error || "无法加载来源图纸。");
      return new File([await response.blob()], plan.source.split(/[\\/]/).at(-1) + ".dwg");
    }).then(setPreview).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [previewOpen, fileUrl, task.kind, plan.source]);
  const confirm = canConfirm && !plan.pendingMotion && <div className="task-confirm" data-tutorial-target="task-confirm">
    <label><input type="checkbox" checked={agreed} disabled={busy || scopeChanged} onChange={e => setAgreed(e.target.checked)} />我已核对本版本参数、目标及影响范围</label>
    {task.kind === "create" && <Button variant="ghost" disabled={busy} className="cad-return-chat"
      onClick={() => {
        closeReview();
        requestAnimationFrame(() => document.querySelector(".cad-workspace:not([hidden]) .composer-input")?.focus());
      }}>返回调整</Button>}
    <Button variant="primary" icon="check" disabled={!agreed || busy || scopeChanged}
      onClick={() => void run({ action: "confirm" })}>{busy ? "提交中…" : plan.motionTask ? "确认并执行运动任务" : "确认并执行此版本"}</Button>
  </div>;
  const scope = task.kind === "modify" && canConfirm && !plan.geometryEditGroup && <div className="scope-controls">
    <label>作用范围<select disabled={busy} value={plan.scope} onChange={e => void run({ action: "scope", scope: e.target.value })}>
      <option value="selected">{modificationScopes.selected}</option>
      <option value="same_radius" disabled={plan.seedEdits.length !== 1 || plan.seedEdits[0].operation !== "radius"}>{modificationScopes.same_radius}</option>
      <option value="current_block" disabled={plan.seedRows.length !== 1 || plan.seedRows[0].original.type !== "AcDbBlockReference"}>{modificationScopes.current_block}</option>
    </select></label>
    {plan.scope === "selected" && scopeOptions.length > 1 && <fieldset><legend>核对选中实体</legend>
      {scopeOptions.map(handle => <label key={handle}><input type="checkbox" checked={selected.includes(handle)} disabled={busy}
        onChange={e => { setAgreed(false); setSelected(old => e.target.checked ? [...old, handle] : old.filter(value => value !== handle)); }} />#{handle}</label>)}
      <Button variant="secondary" size="sm" disabled={busy || !scopeChanged || !selected.length}
        onClick={() => void run({ action: "scope", scope: "selected", handles: selected })}>更新范围并重新确认</Button>
    </fieldset>}
  </div>;
  const parameterSnapshot = task.parameters?.length > 0 && <details><summary>本任务使用的工程参数快照</summary>
    <ul>{task.parameters.map(row => <li key={row.name}>{row.name}：{row.value} {row.unit} · 来源：{row.source || "用户录入"}</li>)}</ul>
  </details>;
  const resources = <>
    {Object.values(task.activityRuns ?? {}).map(activity =>
      <ToolCallList key={activity.id} run={activity} label={activity.model} />)}
    {plan.template && <section className="task-resources" aria-label="模板来源">
      <h4>模板来源</h4>
      <p>{plan.template.name} · SHA-256 <code title={plan.template.digest}>{plan.template.digest.slice(0, 12)}</code></p>
      {plan.template.profile && <p>模板档案 {templateProfileSummary(plan.template.profile).map(([, value]) => value).join(" · ") || "已固定"}
        {plan.template.profileDigest && <> · 档案 SHA-256 <code title={plan.template.profileDigest}>{plan.template.profileDigest.slice(0, 12)}</code></>}
      </p>}
    </section>}
    {plan.source && <section className="task-resources" aria-label="来源图纸">
      <h4>来源图纸</h4>
      <p>{plan.sourcePath || plan.source} · SHA-256 <code title={plan.sourceDigest}>{plan.sourceDigest?.slice(0, 12) || "—"}</code></p>
    </section>}
    {plan.componentResources?.length > 0 && <section className="task-resources" aria-label="组件来源">
      <h4>组件来源</h4>
      <ul>{plan.componentResources.map(resource => <li key={resource.component_id}>
        {resource.name} · {resource.category} · {resource.library} · {resource.source?.split(/[\\/]/).at(-1)} · SHA-256 <code title={resource.sha256}>{resource.sha256.slice(0, 12)}</code>
      </li>)}</ul>
    </section>}
    {plan.geometry?.stages?.length > 0 && <section aria-label="绘制计划">
      <h4>绘制计划</h4>
      <ol>{plan.geometry.stages.map((stage, index) =>
        <li key={index}>{stage.title} · {stage.entity_count} 个图元</li>)}
        {hatchCount > 0 && <li>图案填充 · {hatchCount} 个图元</li>}
      </ol>
    </section>}
    {plan.geometry?.assumptions?.length > 0 && <section aria-label="建议默认参数">
      <h4>建议默认参数</h4>
      <ul>{plan.geometry.assumptions.map((value, index) => <li key={index}>{value}</li>)}</ul>
    </section>}
    {plan.staticRepair && <section className="sw-motion-case" aria-label="静态修复工单">
      <strong>静态修复工单 · {plan.staticRepair.issues.length} 项</strong>
      <p>{plan.staticRepair.rebuild.length ? "另建 " + plan.staticRepair.rebuild.join("、") : "只重新取证和验收，保留全部模型。"}</p>
      {plan.staticRepair.reuse.length > 0 && <p>复用 {plan.staticRepair.reuse.join("、")}</p>}
      {plan.staticRepair.issues.map((issue, index) => <div className="sw-motion-binding" key={index}>
        <div><b>{issue.action === "rebuild" ? "修复" : "复测"}</b>　{issue.id} · {issue.parameter} · {issue.document || issue.target}
          <small>要求 {show(issue.specification ?? "—")}　原读数 {show(issue.actual ?? "未取得")} {issue.unit}</small>
          {issue.detail && <small>{issue.detail}</small>}
        </div>
      </div>)}
    </section>}
    {showSuccessor && <div className="sw-project-actions"><Button size="sm" onClick={() =>
      window.dispatchEvent(new CustomEvent("engineering-task-focus", {
        detail: { threadId, taskId: task.projectSuccessor, kind: task.kind, view: "plan" },
      }))}>查看后续任务单</Button></div>}
    {!replanningUnit(task) && !task.projectSuccessor && plan.parallelBuild?.assembly && ["failed", "interrupted", "completed"].includes(task.status) && !outdated &&
      <div className="sw-project-actions">
        {task.status !== "completed" && <Button size="sm" disabled={busy} onClick={() => void run({ action: "resume_project" })}>
          复用零件继续工程</Button>}
        {!plan.motionTask && task.parallelProgress?._assembly?.verifiedReferences && <Button size="sm" disabled={busy}
          onClick={() => void run({ action: "inspect_project" })}>重新检查总装</Button>}
      </div>}
    {plan.parallelBuild ? <SolidWorksParallelProgress task={task} showPlan beforePreview={closeReview} /> :
      replanningUnit(task) ? <p role="status">正在重新规划执行任务单…</p> : !plan.reportRows && <WorkflowSteps task={task} />}
    <WebReferences sources={plan.webSources} />
    {plan.projectComponents?.length > 0 && <section className="task-resources" aria-label="待创建的项目组件">
      <h4>待创建的项目组件</h4>
      <ul>{plan.projectComponents.map(component => <li key={component.component_id}>
        {component.name} · compenent/{component.file} · {component.unit}
      </li>)}</ul>
    </section>}
    {task.kind === "solidworks_mcp" && !plan.motionTask && <section className="task-resources" aria-label="SolidWorks 任务目标">
      <h4>SolidWorks 任务目标</h4>
      {plan.modelingStage && <>
        <p>第 {plan.modelingStage.index + 1} / {plan.modelingStage.milestones.length} 阶段</p>
        {plan.modelingStage.goal && <p>{plan.modelingStage.goal}</p>}
        <ol>{plan.modelingStage.milestones.map((name, index) =>
          <li key={name} aria-current={index === plan.modelingStage.index ? "step" : undefined}>{name}</li>)}</ol>
        {plan.modelingStage.nextQuestions.length > 0 && <>
          <p>本阶段完成后，请在对话中回答</p>
          <ul>{plan.modelingStage.nextQuestions.map(question => <li key={question}>{question}</li>)}</ul>
        </>}
      </>}
      {plan.expectedDocument && <p>目标文档 <code>{plan.expectedDocument}</code></p>}
      {plan.outputNames?.length > 0 && <p>工作区输出 {plan.outputNames.join("、")}</p>}
      {plan.resumeCheckpoint && <p>沿用已保存的前 {plan.resumeCheckpoint.completed} 步。</p>}
      {task.progressCheckpoint && task.status === "failed" &&
        <p>已保存前 {task.progressCheckpoint.completed} 步，最后一步为 <code>{task.progressCheckpoint.lastStep}</code>。</p>}
      {task.result?.bodyVerifications?.length > 0 && <ul aria-label="实体范围验收">
        {task.result.bodyVerifications.map(check => <li key={check.step}>
          {check.step} · 目标实体 {check.targets.join("、")} · 已复核 {check.protected_count} 个受保护实体
        </li>)}
      </ul>}
      {task.result?.repairs?.length > 0 && <ul>{task.result.repairs.map(repair =>
        <li key={repair.step}>{repair.step} · {repair.summary || `已改用基准面 ${repair.plane}，重试成功。`}</li>)}</ul>}

    </section>}
    {task.kind === "solidworks" && <section aria-label="SolidWorks 建模参数">
      <h4>SolidWorks 建模参数</h4><PartDimensions part={plan.radialPart} />
    </section>}
    {plan.modelRequirements && !plan.motionTask && !plan.pendingMotion && <SolidWorksRequirements requirements={plan.modelRequirements} />}
    {task.kind === "create" && <>{plan.planV2
      ? <CadPlanTable plan={plan.planV2} requirements={plan.requirements} />
      : <><GeometryTable entities={plan.geometry.entities} unit={plan.unit} /><AnnotationTable geometry={plan.geometry} /></>}
      <DrawingCoverage checklist={plan.coverage} />
      {plan.visualObservations?.length > 0 && <details>
        <summary>原图识读记录 · {plan.visualObservations.length} 项</summary>
        <div className="confirmation-scroll"><table>
          <thead><tr><th>识读结果</th><th>来源位置</th><th>识读状态</th></tr></thead>
          <tbody>{plan.visualObservations.map((row, index) => <tr key={index}>
            <td>{row.detail}</td><td>{row.path} · {row.location} · {row.evidence}</td>
            <td>{row.status === "uncertain" ? "待核对" : "已识读"}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      {!plan.revisionBase && [plan.layoutComparison, plan.plateComparison, plan.equipmentComparison].map((report, i) =>
        report?.requestReview && <details key={i}>
          <summary>选案前核对 · {report.requestReview.checks.length} 条原文</summary>
          <p>{report.requestReview.guidance}</p>
          {report.requestReview.checks.map(check => <div key={check.clause}>
            <strong>{check.source}</strong>
            <ul>{check.results.map(row => <li key={row.token}>
              {row.name} · {row.passed ? "满足" : "不满足"} · {row.detail}
            </li>)}</ul>
          </div>)}
        </details>)}
      {plan.equipmentComparison && <section>
        <h3>{plan.revisionBase ? "原稿设备布置" : "检修通道方案"} · 净宽 {plan.equipmentComparison.site.aisle} mm</h3>
        {plan.equipmentComparison.swapSearch && <p>
          {plan.equipmentComparison.swapSearch.target} · 搜索 {plan.equipmentComparison.swapSearch.tried} 次换位，
          {plan.equipmentComparison.swapSearch.feasible} 次可行，最佳单程 {plan.equipmentComparison.swapSearch.before / 1000} → {plan.equipmentComparison.swapSearch.after / 1000} m
        </p>}
        {plan.equipmentComparison.assessment && <p>{plan.equipmentComparison.assessment}</p>}
        {plan.equipmentComparison.preference && <p>偏好原文 · {plan.equipmentComparison.preference.quote}</p>}
        <div className="confirmation-scroll"><table><thead><tr><th>方案</th><th>单程合计</th><th>最远路线</th><th>入口到各检修中心</th></tr></thead>
          <tbody>{plan.equipmentComparison.candidates.map(row => <tr key={row.token}>
            <th>{row.name}{row.token === plan.equipmentComparison.selected && " · 已选"}</th>
            <td>{row.total == null ? "—" : row.total / 1000 + " m"}</td>
            <td>{row.longest == null ? "—" : row.longest / 1000 + " m"}</td>
            <td>{row.errors.join("、") || row.devices.map(item => item.name + " " + item.distance / 1000 + " m").join("、")}
              {row.shortestFor?.length > 0 && <div>路线最短的设备 · {row.shortestFor.join("、")}</div>}</td>
          </tr>)}</tbody></table></div>
        <p>选择理由 · {plan.equipmentComparison.reason}</p>
        <small>按正方形包络检查平面通行，允许经过空闲检修区。</small>
      </section>}
      {plan.plateComparison && <section>
        <h3>{plan.revisionBase ? "原稿开窗方案" : "安装板开窗方案"}</h3>
        {plan.plateComparison.order && <p>优先顺序 · {plan.plateComparison.order.join(" → ")}</p>}
        <div className="confirmation-scroll"><table><thead><tr><th>方案</th><th>窗口数</th><th>窗口总周长 mm</th><th>最小净距 mm</th><th>剩余体积 cm³</th></tr></thead>
          <tbody>{plan.plateComparison.candidates.map(row => <tr key={row.token}>
            <th>{row.name}{row.token === plan.plateComparison.selected && " · 已选"}
              {row.token === plan.plateComparison.recommended && " · 推荐"}</th>
            <td>{row.windows.length}</td>
            <td>{row.before && row.before.windowPerimeter + " → "}{row.windowPerimeter}</td>
            <td>{row.before && row.before.gap.toFixed(4) + " → "}{row.gap.toFixed(4)}</td>
            <td>{row.before && row.before.volume.toFixed(2) + " → "}{row.errors.join("、") || row.volume?.toFixed(2)}</td>
          </tr>)}</tbody></table></div>
        <p>选择理由 · {plan.plateComparison.reason}</p>
        <small>按理想贯通开口比较，未校核强度。</small>
      </section>}
      {plan.layoutComparison && <section>
        <h3>{plan.revisionBase ? "原稿分区比较" : "候选分区比较"} · 外轮廓目标 {plan.layoutComparison.target} m²</h3>
        <div className="confirmation-scroll"><table><thead><tr><th>方案</th><th>外轮廓面积</th><th>内部分隔线</th><th>分区几何</th></tr></thead>
          <tbody>{plan.layoutComparison.candidates.map((row, i) => <tr key={i}>
            <th>{row.name}{row.token === plan.layoutComparison.selected && !row.errors.length && " · 已选"}</th>
            <td>{row.area} m²</td><td>{row.partitionLength == null ? "—" : row.partitionLength + " m"}</td>
            <td>{row.errors.join("、") || "通过"}
              {row.detail && <div>最远过门数 {row.detail.before.worst} → {row.detail.after.worst}，合计 {row.detail.before.total} → {row.detail.after.total}
                {row.token === plan.layoutComparison.recommended && <strong> · 推荐</strong>}</div>}
            </td>
          </tr>)}</tbody>
        </table></div>
        <p>选择理由 · {plan.layoutComparison.reason}</p>
        {plan.layoutComparison.refinement ? <small>按从入口房间出发的室内过门数比较。仅核对房间连接，未验证家具及通行净宽。</small>
          : <small>概念分区未扣墙厚，未验证通行。</small>}
      </section>}
      {plan.designBasis && <details>
        <summary>{plan.revisionBase ? "原始方案依据（不代表本次修订值）" : "方案依据"}
          {plan.designBasis.grant && " · 整体设计授权 " + plan.designBasis.grant}</summary>
        {plan.designBasis.inputs.length > 0 && <div className="confirmation-scroll">
          <table><thead><tr><th>对象</th><th>条件</th><th>取值</th><th>依据</th></tr></thead>
            <tbody>{plan.designBasis.inputs.map((row, index) => <tr key={index}>
              <th>{row.object}</th><td>{row.label}</td><td>{row.value}</td>
              <td>{row.origin} {[row.parameter, ...row.clauses].filter(Boolean).join("、")}</td>
            </tr>)}</tbody></table>
        </div>}
      </details>}
      {plan.drawingParameters?.length > 0 && <div className="confirmation-scroll">
        <table><caption>图纸资料参数</caption><thead><tr><th>参数</th><th>采用值</th><th>来源</th><th>绑定</th></tr></thead>
          <tbody>{plan.drawingParameters.map(row => <tr key={row.id}><th>{row.label}</th>
            <td>{row.status === "resolved" ? `${row.value} ${row.unit === "count" ? "个" : row.unit}` : row.status === "conflict" ? "来源冲突" : "待确认"}
              {row.originLabel && <small>{row.originLabel}</small>}
              {row.reason && <div>{row.reason}</div>}
            </td>
            <td>{row.evidence.map((source, index) => <div key={index}>
              {source.path} · {source.location}{source.cell ? `!${source.cell}` : ` · ${source.locator}`}
              {source.qualifier !== "unread" && ` · ${source.qualifier === "maximum" ? "上限 " : source.qualifier === "minimum" ? "下限 " : ""}${source.value} ${(source.unit || row.unit) === "count" ? "个" : source.unit || row.unit}`}
            </div>)}</td>
            <td>{!row.bindings.length && <small>仅记录来源，未绑定修订保护</small>}{row.bindings.map(binding => <div key={binding.path}><code>{binding.path}</code>
              {plan.parameterTargets?.[binding.path]?.length > 0 &&
                <small>已核对 {plan.parameterTargets[binding.path].join("、")}</small>}
            </div>)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
    </>}
    {task.kind === "modify" && <>
      {plan.rows.some(row => row.original.type === "AcDbBlockReference") && <p>同名引用数：{Math.max(...plan.rows.map(row => row.original.reference_count || 0))}。此任务修改图块参照的整体属性，不修改共享块定义；其他引用保持原状。</p>}
      <div className="confirmation-scroll"><table><caption>目标与修改前后值</caption><thead><tr><th>句柄 / 图层 / 位置</th><th>原值</th><th>目标值</th></tr></thead><tbody>{plan.rows.map((row, index) => <tr key={index}><th>#{row.handle} · {row.original.layer}<small>{show(row.original.center || row.original.insertion_point || row.original.start)}</small></th><td>{properties(row.before)}{row.operation === "radius" && <small>原直径 {row.before.radius * 2}</small>}</td><td>{properties(row.after)}{row.operation === "radius" && <small>新直径 {row.after.radius * 2}</small>}</td></tr>)}</tbody></table></div>
      <Button variant="secondary" size="sm" icon="entity" onClick={() => setPreviewOpen(value => !value)}>{previewOpen ? "收起定位预览" : "在原图高亮修改目标"}</Button>
      {previewOpen && <div className="task-dwg-preview"><DwgPreview file={preview} highlights={plan.rows.map(row => row.original)}
        componentResources={plan.componentResources} /></div>}
    </>}
    {task.kind === "wps" && (plan.documentSections
      ? <section aria-label="文档大纲">
        <h4>文档大纲</h4>
        <ol>{plan.documentSections.map((section, index) => <li key={index}>{section.heading}</li>)}</ol>
      </section>
      : plan.reportRows
      ? <div className="confirmation-scroll"><table>
        <caption>{plan.outputTitle}</caption>
        <thead><tr><th>核对项</th><th>识读结果</th><th>来源</th><th>状态</th></tr></thead>
        <tbody>{plan.reportRows.map((row, index) => <tr key={index}>
          <th>{row.item}</th><td>{row.finding}</td><td>{row.source}</td><td>{row.status}</td>
        </tr>)}</tbody>
      </table></div>
      : <>
      {plan.planVersion === 2 && <section aria-label="WPS 编制与检查">
        <h4>{plan.mode === "revise" ? "修改底稿" : "编制文档"} · {plan.template?.name}</h4>
        <p>{plan.selectionReason} · {plan.replacements.length} 处编辑</p>
        {task.result?.quality && <p>{task.result.draft ? "草稿已生成，需复核" : "文件校验通过"} · {task.result.quality.tables} 张表 · {task.result.quality.images} 幅图
          {task.result.quality.pages ? " · 预览 " + task.result.quality.pages + " 页" : " · 无可用预览"}</p>}
        {(task.result?.reviewWarnings ?? plan.reviewWarnings)?.length > 0 && <details open>
          <summary>待核对事项</summary>
          <ul>{(task.result?.reviewWarnings ?? plan.reviewWarnings).map((warning, i) => <li key={i}>{warning}</li>)}</ul>
        </details>}
      </section>}
      {plan.projectSources?.length > 0 && <details><summary>项目资料 · {plan.projectSources.length}</summary>
        <ul>{plan.projectSources.map(source => <li key={source.id}>{source.id} · {source.path} · {source.section}</li>)}</ul>
      </details>}
      <section aria-label="设计文档章节"><h4>设计文档章节</h4>
        {plan.replacements.map((row, index) => <details className="wps-section" key={index}>
          <summary>{row.target && row.target + " · "}{row.section || row.old_text || ({text:"段落", rows:"表格", acceptance:"验收表", image:"插图"})[row.op]}{row.source_ids?.length > 0 && <small>{row.source_ids.join(" · ")}</small>}</summary>
          <small>{row.target ? row.style : row.old_text ? `模板位置 · ${row.old_text}` : "追加到模板末尾"}</small>
          {row.rows?.length ? <div className="confirmation-scroll"><table>
            <caption>从第 {row.row} 行起替换 {row.count} 行</caption>
            <tbody>{row.rows.map((cells, i) => <tr key={i}>{cells.map((value, j) => <td key={j}>{value}</td>)}</tr>)}</tbody>
          </table></div> : <p>{row.image_id ? plan.images[row.image_id]?.name : row.new_text || "（清空）"}</p>}
        </details>)}
      </section>
    </>)}
    {parameterSnapshot}
  </>;
  const firstFailure = !replanningUnit(task) && solidWorksFirstFailure(task);
  return <div className="engineering-plan">
    {firstFailure && <p role="status" className="task-warning">{firstFailure}</p>}
    {plan.cadReportSource && <p>来源 DWG 摘要 {plan.cadReportSource.sha256.slice(0, 16)}　复核时间 {plan.cadReportSource.checkedAt}</p>}
    {task.reportOutdated && <p className="task-warning">来源图纸已有修订版。请选择新图，发送“根据当前图纸重新生成 WPS 验收报告”。</p>}
    {outdated && <p className="task-warning">工程参数已更新。请重新规划，再确认新版本。</p>}
    {waitingForDependency && <p role="status">{task.autoExecute ? "等待前置任务完成，随后自动执行。" : "前置任务完成后，可确认执行此任务。"}</p>}
    {["wps", "solidworks", "solidworks_mcp", "cad_component"].includes(task.kind) ? resources : <TaskReviewSummary task={task} currentVersion={currentVersion}>
      {scope}
      {plan.scope === "same_radius" && <p className="task-warning">同半径匹配可能包含不同用途的孔，请逐项核对位置。匹配范围为模型空间。</p>}
      <details className="task-plan-details"><summary>查看详细计划</summary>{resources}</details>
    </TaskReviewSummary>}
    {task.nextAttempt === "automatic" && <p role="status">首次执行失败，已安排自动重试（1/1）。</p>}
    {task.attempt > 1 && <small>已启动 {task.attempt} 次执行</small>}
    {!replanningUnit(task) && task.error && !task.failureNoteInChat && task.error !== firstFailure &&
      <p role="status" className="task-warning">{task.error}</p>}
    {task.repairDraft && <details className="task-plan-details">
      <summary>查看未执行的修复草案</summary>
      <p>{task.repairDraft.reason}</p>
      <p>{task.repairDraft.blocked_on}</p>
      <ul>{task.repairDraft.edits.map(edit => <li key={edit.node}>
        <details>
          <summary>{edit.node}{edit.insert_before?.length ? ` · 新增 ${edit.insert_before.length} 个前置操作` : " · 更新操作"}</summary>
          <pre className="confirmation-scroll">{JSON.stringify(edit, null, 2)}</pre>
        </details>
      </li>)}</ul>
    </details>}
    {task.verificationFailure?.savedModel && <div className="result-actions">
      <WorkbenchPreviewButton name={task.verificationFailure.savedModel.path.split(/[\\/]/).at(-1)}
        path={task.verificationFailure.savedModel.path} label="预览验收副本" url={fileUrl + "&verification=1&preview=1"} />
      <a className="icon-label" href={fileUrl + "&verification=1"} download>下载验收副本</a>
    </div>}
    {task.kind === "solidworks_mcp" && task.progressCheckpoint &&
      ["failed", "interrupted", "superseded"].includes(task.status) && <div className="result-actions">
        <a className="icon-label" href={`/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id, partial: "1" })}`}>
          下载部分模型
        </a>
      </div>}
    {!plan.parallelBuild && <SolidWorksRetry task={task} />}
    {canRetry && <Button variant="primary" icon="refresh" disabled={busy}
      onClick={() => void run({ action: "retry", version: task.attempt ?? 0 })}>{busy ? "提交中…" : "重试"}</Button>}
    <details className="task-history"><summary>执行记录</summary>
      <p>任务版本 {task.revision} · 参数版本 {task.parameterVersion}</p>
      <ol>{task.events.map((event, i) => <li key={i}>{taskLabels[event.status] || event.status} · {new Date(event.at).toLocaleString()}</li>)}</ol>
    </details>
    {error && <p role="alert">{error}</p>}
    {plan.pendingMotion && <section className="task-confirm">
      <label>运动工况<textarea value={motionNote} maxLength={2000} disabled={busy || !canConfirm}
        onChange={e => setMotionNote(e.target.value)} /></label>
      {plan.pendingMotion.question && <p role="status">{plan.pendingMotion.question}</p>}
      {canConfirm && <Button variant="primary" disabled={busy}
        onClick={() => void run({ action: "prepare_motion", motion_note: motionNote })}>
        {busy ? "正在规划…" : "生成运动任务单"}
      </Button>}
    </section>}
    {confirm}
  </div>;
}

export function WpsTaskReview({ threadId, taskId }) {
  const { tasks, parameters, refresh, loaded, error } = useThreadTasks(threadId, { kind: "wps" });
  const task = tasks.find(item => item.id === taskId && item.kind === "wps");
  const [view, setView] = useState(null);
  if (!task) return <p role="status">{error || (loaded ? "未找到任务单，请返回对话查看。" : "正在读取任务单…")}</p>;
  return <>
    <div className="resource-actions">
      <TaskStatus task={task} />
      <Button size="sm" icon="task" data-tutorial-target="wps-review" aria-haspopup="dialog"
        onClick={() => setView("plan")}>{task.status === "awaiting_confirmation" ? "核对任务单" : "查看任务单"}</Button>
    </div>
    {error && <p role="alert">{error}</p>}
    {task.status === "completed" && <ul className="result-list"><ResultRow task={task} threadId={threadId} /></ul>}
    {view && <TaskReviewDialog task={task} tasks={tasks} threadId={threadId} currentVersion={parameters.version}
      view={view} setView={setView} refresh={refresh} onClose={() => setView(null)} />}
  </>;
}

export default function EngineeringPanel({ threadId, onDelivered, tasks: threadTasks, stopButton, stopFeedback }) {
  const [opened, setOpened] = useState(false);
  const [tab, setTab] = useState("tasks");
  const [review, setReview] = useState(null);
  const panelId = useId();
  const delivered = useRef(new Set());
  const previousStatuses = useRef(new Map());
  const initializedStatuses = useRef(false);

  const { tasks, parameters, refresh, loaded, error } = threadTasks;
  const reviewTask = review && tasks.find(task => task.id === review.taskId);

  useEffect(() => {
    if (!onDelivered) return;
    const savedPaths = tasks.flatMap(task => [
      task.status === "completed" && task.result?.savedPath,
      ...Object.values(task.parallelProgress || {}).map(unit => unit.savedPath),
    ]).filter(Boolean);
    const newFiles = savedPaths.filter(path => !delivered.current.has(path));
    if (newFiles.length) {
      newFiles.forEach(path => delivered.current.add(path));
      void onDelivered();
    }
  }, [tasks, onDelivered]);
  useEffect(() => {
    if (!loaded) return;
    if (!initializedStatuses.current) {
      for (const task of tasks) previousStatuses.current.set(task.id, task.status);
      initializedStatuses.current = true;
      return;
    }
    for (const task of tasks) {
      const previous = previousStatuses.current.get(task.id);
      if (previous && previous !== "completed" && task.status === "completed" && task.kind !== "wps" && task.result?.cadId) {
        window.dispatchEvent(new CustomEvent("engineering-artifact-completed", { detail: {
          threadId, source: task.plan.source || null, cadId: task.result.cadId, name: task.result.filename,
        } }));
      }
      previousStatuses.current.set(task.id, task.status);
    }
  }, [tasks, loaded, threadId]);
  const replaced = new Set(tasks.filter(task => !task.plan?.deliveryId).map(task => task.manualRetry?.sourceId).filter(Boolean));
  const visible = tasks.filter(task => task.kind in kinds && !replaced.has(task.id));
  const pending = visible.filter(task => !task.reportOutdated && (activeTaskStatuses.includes(task.status) || replanningUnit(task)));
  const results = tasks.filter(task => task.kind in kinds && task.status === "completed");
  const waiting = pending.filter(task => task.status === "awaiting_confirmation").length;
  const requiresAttention = waiting > 0;
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => { if (!requiresAttention) setDismissed(false); }, [requiresAttention]);
  const expanded = opened || (requiresAttention && !dismissed);
  useEffect(() => {
    const handler = event => {
      const detail = event.detail;
      if (detail?.threadId !== threadId || !detail?.taskId) return;
      setReview({ taskId: detail.taskId, view: detail.view === "acceptance" ? "acceptance" : "plan" });
    };
    window.addEventListener("engineering-task-focus", handler);
    return () => window.removeEventListener("engineering-task-focus", handler);
  }, [threadId]);
  const region = id => ({ id: `${panelId}-${id}`, role: "tabpanel", "aria-labelledby": `${panelId}-tab-${id}`, hidden: tab !== id, tabIndex: 0 });
  return <>
    <details className="engineering-panel" open={expanded}>
    <summary onClick={event => {
      event.preventDefault();
      setOpened(!expanded);
      setDismissed(expanded && requiresAttention);
    }} data-tutorial-target="task-overview"><span className="task-panel-icon"><Icon name="task" /></span><strong>工程任务</strong>
      {requiresAttention && <span className="task-count" data-attention="true">{waiting} 待确认</span>}
      {pending.length > waiting && <span className="task-count">{pending.length - waiting} 进行中</span>}
      <Icon name="chevron" />
    </summary>
    <div className="engineering-tabs" role="tablist" aria-label="任务总览"
      onKeyDown={event => {
        const index = tabs.findIndex(item => item.id === tab);
        const next = { ArrowLeft: (index + tabs.length - 1) % tabs.length, ArrowRight: (index + 1) % tabs.length,
          Home: 0, End: tabs.length - 1 }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        setTab(tabs[next].id);
        document.getElementById(`${panelId}-tab-${tabs[next].id}`)?.focus();
      }}>
      {tabs.map(({ id, label, icon }) => <Button key={id} variant="ghost" size="sm" icon={icon} role="tab" id={`${panelId}-tab-${id}`}
        data-tutorial-target={id === "results" ? "task-results-tab" : undefined}
        aria-selected={tab === id} aria-controls={`${panelId}-${id}`} tabIndex={tab === id ? 0 : -1} onClick={() => setTab(id)}>
        {label}{id === "results" && results.length > 0 && <span className="tab-count">{results.length}</span>}
      </Button>)}
    </div>
    <div className="engineering-content">
    <section {...region("tasks")}>
      {!visible.length && <EmptyState icon="task" title="暂无任务" description="在对话里描述工程需求，任务单会显示在这里。" />}
      {visible.map(task => <Fragment key={task.id}>
        <button type="button" className="engineering-task task-review-trigger" data-tutorial-task={task.id}
          aria-haspopup="dialog" onClick={() => setReview({ taskId: task.id, view: "plan" })}>
          <Icon name={task.kind === "wps" ? "file" : task.kind.startsWith("solidworks") ? "block" : "drawing"} />
          <span className="task-list-title">
            <strong title={task.plan.outputTitle || kinds[task.kind]}>{task.plan.outputTitle || kinds[task.kind]}</strong>
            <TaskExecutionTime task={task} />
          </span>
          <TaskStatus task={task} />
          <Icon name="chevron" />
        </button>
        {task.kind.startsWith("solidworks") && (task.status === "verifying" || task.backgroundReview === "running" ||
          (task.status === "executing" && task.parallelProgress?._model?.preview)) &&
          <div className="sw-task-list-actions">
            <SolidWorksLiveButton task={task} />
            {hasTaskAcceptance(task) && <AcceptanceButton task={task} threadId={threadId} aria-haspopup="dialog"
              onView={() => setReview({ taskId: task.id, view: "acceptance" })} />}
          </div>}
      </Fragment>)}
      <SolidWorksToolDirectory />
    </section>
    <section {...region("results")}>
      {results.length ? <ul className="result-list">{results.map(task => <ResultRow task={task} threadId={threadId} key={task.id} currentVersion={parameters.version}
        onAcceptance={taskId => setReview({ taskId, view: "acceptance" })} />)}</ul>
        : <EmptyState icon="folder" title="暂无成果" description="任务执行完成后，生成的图纸与文档会列在这里。" />}
    </section>
    {error && <p role="alert">{error}</p>}
    </div>
    </details>
    {reviewTask && <TaskReviewDialog key={review.taskId} task={reviewTask} tasks={tasks} threadId={threadId} currentVersion={parameters.version}
      view={review.view === "acceptance" && hasTaskAcceptance(reviewTask) ? "acceptance" : "plan"}
      setView={view => setReview(request => ({ ...request, view }))} refresh={refresh} onClose={() => setReview(null)}
      stopButton={stopButton} stopFeedback={stopFeedback} />}
  </>;
}
