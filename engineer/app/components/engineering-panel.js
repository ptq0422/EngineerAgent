"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import DwgPreview from "./dwg-preview";
import Icon from "./ui-icon";
import EmptyState from "./ui/empty-state";
import Button from "./ui/button";
import ChatActivity from "./chat-activity";
import { readThreadTasks } from "../hooks/use-thread-tasks";
import { DocumentRecommendation, WebReferences } from "./web-reference";

const states = { superseded: "已由新任务接续", awaiting_input: "待补充", awaiting_confirmation: "待确认", queued: "排队中", executing: "执行中", verifying: "校验中", completed: "已完成", failed: "失败", interrupted: "中断待核对" };
const kinds = { create: "生成图纸", modify: "修改图纸", wps: "生成文档" };
const propertyNames = { radius: "半径", center: "圆心", start: "起点", insertion_point: "插入点", layer: "图层", color_index: "颜色索引", text: "文字" };
const properties = value => Object.entries(value || {}).map(([key, item]) => `${propertyNames[key] || key}：${Array.isArray(item) ? item.join(", ") : item}`).join("；");
const show = value => typeof value === "object" ? JSON.stringify(value) : String(value ?? "—");
const shapeNames = { circle: "圆", line: "直线", polyline: "多段线", block: "图块" };
const tabs = [
  { id: "tasks", label: "任务单", icon: "task" },
  { id: "parameters", label: "共享参数", icon: "sliders" },
  { id: "results", label: "成果", icon: "folder" },
];
const activeStatuses = ["queued", "executing", "verifying"];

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

function CadPlanTable({ plan, requirements = plan?.requirements ?? [] }) {
  if (!plan) return null;
  const entries = [
    ...plan.features.map(item => ({ id: item.id, group: "特征", kind: item.kind, inputs: { view: item.view, geometry: item.geometry }, outputs: item.properties })),
    ...plan.views.map(item => ({ id: item.id, group: "视图", kind: item.name ? `${item.kind} · ${item.name}` : item.kind, inputs: { parent_view: item.parent_view, origin: item.origin, direction: item.direction, scale: item.scale, coordinate_space: item.coordinate_space, section: item.section }, outputs: {} })),
    ...plan.operations.map(item => ({ id: item.id, group: "操作", kind: item.kind, inputs: item.inputs, outputs: { outputs: item.outputs, parameters: item.parameters, depends_on: item.depends_on } })),
    ...plan.annotations.map(item => ({ id: item.id, group: "标注", kind: item.kind, inputs: item.inputs, outputs: { outputs: item.outputs, parameters: item.parameters, depends_on: item.depends_on } })),
    ...requirements.filter(item => item.kind !== "request_coverage").map(item => ({ id: item.id || item.kind, group: `验收 · ${item.severity}`, kind: item.kind, inputs: { target: item.target, view: item.view }, outputs: item.expected })),
  ];
  return <section className="confirmation-scroll" aria-label="v2 工程图计划">
    <table className="geometry-table">
      <caption>工程图计划 · v{plan.plan_version} · {plan.unit}</caption>
      <thead><tr><th scope="col">类别 / ID</th><th scope="col">类型</th><th scope="col">输入 / 参数</th><th scope="col">输出</th></tr></thead>
      <tbody>{entries.map((item, index) => <tr key={`${item.group}-${item.id}-${index}`}>
        <th scope="row">{item.group}<small>{item.id}</small></th>
        <td>{item.kind}</td>
        <td><code>{JSON.stringify(item.inputs)}</code></td>
        <td><code>{JSON.stringify(item.outputs)}</code></td>
      </tr>)}</tbody>
    </table>
    {Object.keys(plan.coordinate_system || {}).length > 0 && <p>坐标系：<code>{JSON.stringify(plan.coordinate_system)}</code></p>}
    {Object.keys(plan.presentation || {}).length > 0 && <p>呈现设置：<code>{JSON.stringify(plan.presentation)}</code></p>}
  </section>;
}

function DrawingCoverage({ checklist, results }) {
  if (!checklist?.length) return null;
  const savedCounts = new Map((results || []).filter(item => item.kind === "request_coverage")
    .map(item => [item.id, item.actual]));
  return <div className="confirmation-scroll">
    <table className="geometry-table">
      <caption>需求完整性</caption>
      <thead><tr><th scope="col">验收要求</th><th scope="col">预期</th><th scope="col">任务单</th>
        {savedCounts.size > 0 && <th scope="col">DWG 实测</th>}</tr></thead>
      <tbody>{checklist.map(item => <tr key={item.id}>
        <th scope="row">{item.source}</th><td>{item.minimum ? `至少 ${item.expected}` : item.expected}</td><td>{item.planned}</td>
        {savedCounts.size > 0 && <td>{savedCounts.get(item.id) ?? "—"}</td>}
      </tr>)}</tbody>
    </table>
  </div>;
}

function ResultRow({ task, threadId }) {
  const wps = task.kind === "wps";
  const name = task.result?.filename || task.result?.savedPath?.split(/[\\/]/).at(-1) ||
    task.plan.outputTitle || (wps ? "Word 文档" : "DWG 图纸");
  const fileUrl = `/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id })}`;
  const caption = <><Icon name="eye" />预览</>;
  return <li className="result-row">
    <span className="result-icon"><Icon name={wps ? "file" : "drawing"} /></span>
    <span className="result-name" title={name}>{name}</span>
    {wps && task.result?.preview
      ? <a className="result-preview icon-label" href={fileUrl + "&preview=1"} target="_blank" rel="noreferrer" aria-label={`预览 ${name}`}>{caption}</a>
      : <Button variant="ghost" size="sm" type="button" disabled={wps} title={wps ? "此文档尚无 PDF 预览" : undefined}
          aria-label={`预览 ${name}`} onClick={() => window.dispatchEvent(new CustomEvent("engineering-artifact-open",
            { detail: { threadId, cadId: task.result?.cadId || task.id, name } }))}>{caption}</Button>}
    {wps && <a className="result-preview icon-label" href={fileUrl} aria-label={`下载 ${name}`}>下载 DOCX</a>}
  </li>;
}

async function action(threadId, body) {
  const response = await fetch("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...body, thread_id: threadId }) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "任务操作失败。");
  return data;
}

function Plan({ task, threadId, refresh }) {
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [selected, setSelected] = useState((task.plan.seedRows || []).map(row => row.handle));
  const plan = task.plan;
  const hatchCount = plan.runtimeOperations?.filter(operation => operation.kind === "hatch").length ?? 0;
  const linetypes = task.result?.requirements?.filter(item => item.kind === "drawing_linetype") ?? [];
  const fileUrl = `/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id })}`;
  const canConfirm = task.status === "awaiting_confirmation" && !task.outdated && !task.pendingWebRecommendation;
  const canRetry = task.status === "failed" && task.retryable !== false &&
    task.confirmedRevision === task.revision && !task.outdated;
  async function run(body) {
    setBusy(true); setError(""); setAgreed(false);
    try { await action(threadId, { task_id: task.id, revision: task.revision, ...body }); await refresh(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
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
  return <div className="engineering-plan">
    {Object.values(task.activityRuns ?? {}).map(activity =>
      <ChatActivity key={activity.id} run={activity} model={activity.model} label={activity.model} />)}
    {task.outdated && <p className="task-warning">工程参数已更新。此成果或计划使用旧参数；请重新规划，确认后生成新版本。</p>}
    {plan.template && <section className="task-resources" aria-label="模板来源">
      <h4>模板来源</h4>
      <p>{plan.template.name} · SHA-256 <code title={plan.template.digest}>{plan.template.digest.slice(0, 12)}</code></p>
      {plan.template.profile && <p>档案：{[plan.template.profile.title, plan.template.profile.page_size,
        plan.template.profile.unit].filter(Boolean).join(" · ") || "已固定"}
        {plan.template.profileDigest && <> · 档案 SHA-256 <code title={plan.template.profileDigest}>{plan.template.profileDigest.slice(0, 12)}</code></>}
      </p>}
    </section>}
    {plan.unit && task.kind !== "create" && <p>单位：{plan.unit}</p>}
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
    <WebReferences sources={plan.webSources} />
    {task.pendingWebRecommendation && <details>
      <summary>先确认是否收录推荐文档</summary>
      <DocumentRecommendation reference={plan.webRecommendation} threadId={threadId} />
    </details>}
    {task.kind === "create" && <>{plan.planV2
      ? <CadPlanTable plan={plan.planV2} requirements={plan.requirements} />
      : <><GeometryTable entities={plan.geometry.entities} unit={plan.unit} /><AnnotationTable geometry={plan.geometry} /></>}
      <DrawingCoverage checklist={plan.coverage} results={task.result?.requirements} />
      {linetypes.length > 0 && <p>DWG 线型验收通过 · {linetypes.map(item => `${item.id} ${item.actual}`).join(" · ")}</p>}
    </>}
    {task.kind === "modify" && <>
      <p>影响 {new Set(plan.rows.map(row => row.handle)).size} 个实体；新增 {plan.calls.length} 个实体。范围：{{ selected: "选中实体", same_radius: "模型空间内全部同半径圆", current_block: "仅当前图块参照整体属性" }[plan.scope]}</p>
      {canConfirm && <div className="scope-controls"><label>作用范围<select disabled={busy} value={plan.scope} onChange={e => void run({ action: "scope", scope: e.target.value })}>
        <option value="selected">仅选中实体</option>
        <option value="same_radius" disabled={plan.seedEdits.length !== 1 || plan.seedEdits[0].operation !== "radius"}>全部同规格孔（同半径圆）</option>
        <option value="current_block" disabled={plan.seedRows.length !== 1 || plan.seedRows[0].original.type !== "AcDbBlockReference"}>仅当前图块参照</option>
      </select></label>
      {plan.scope === "selected" && plan.seedRows.length > 1 && <fieldset><legend>核对选中实体</legend>{[...new Set(plan.seedRows.map(row => row.handle))].map(handle => <label key={handle}><input type="checkbox" checked={selected.includes(handle)} onChange={e => setSelected(old => e.target.checked ? [...old, handle] : old.filter(value => value !== handle))} />#{handle}</label>)}<Button variant="secondary" size="sm" disabled={busy || !selected.length} onClick={() => void run({ action: "scope", scope: "selected", handles: selected })}>更新范围并重新确认</Button></fieldset>}
      </div>}
      {plan.scope === "same_radius" && <p>按几何半径匹配模型空间圆，可能包含不同用途的孔，请逐项核对位置。块内部实体不包含在此范围。</p>}
      {plan.rows.some(row => row.original.type === "AcDbBlockReference") && <p>同名引用数：{Math.max(...plan.rows.map(row => row.original.reference_count || 0))}。此任务修改图块参照的整体属性，不修改共享块定义；其他引用保持原状。</p>}
      <div className="confirmation-scroll"><table><caption>目标与修改前后值</caption><thead><tr><th>句柄 / 图层 / 位置</th><th>原值</th><th>目标值</th></tr></thead><tbody>{plan.rows.map((row, index) => <tr key={index}><th>#{row.handle} · {row.original.layer}<small>{show(row.original.center || row.original.insertion_point || row.original.start)}</small></th><td>{properties(row.before)}{row.operation === "radius" && <small>原直径 {row.before.radius * 2}</small>}</td><td>{properties(row.after)}{row.operation === "radius" && <small>新直径 {row.after.radius * 2}</small>}</td></tr>)}</tbody></table></div>
      <Button variant="secondary" size="sm" icon="entity" onClick={() => setPreviewOpen(value => !value)}>{previewOpen ? "收起定位预览" : "在原图高亮修改目标"}</Button>
      {previewOpen && <div className="task-dwg-preview"><DwgPreview file={preview} highlights={plan.rows.map(row => row.original)} /></div>}
    </>}
    {task.kind === "wps" && (plan.reportRows
      ? <div className="confirmation-scroll"><table><caption>{plan.outputTitle}</caption><thead><tr><th>核对项</th><th>识读结果</th><th>来源</th><th>状态</th></tr></thead><tbody>{plan.reportRows.map((row, index) => <tr key={index}><th>{row.item}</th><td>{row.finding}</td><td>{row.source}</td><td>{row.status}</td></tr>)}</tbody></table></div>
      : <div className="confirmation-scroll"><table><caption>文档任务副本 · 正文替换计划</caption><thead><tr><th>原文</th><th>新文本</th><th>范围</th></tr></thead><tbody>{plan.replacements.map((row, index) => <tr key={index}><td>{row.old_text}</td><td>{row.new_text || "（清空）"}</td><td>{row.replace_all ? "全部匹配" : "首个匹配"}</td></tr>)}</tbody></table></div>)}
    {task.parameters.length > 0 && <details><summary>本任务使用的工程参数快照</summary><ul>{task.parameters.map(row => <li key={row.name}>{row.name}：{row.value} {row.unit} · 来源：{row.source || "用户录入"}</li>)}</ul></details>}
    {canConfirm && <div className="task-confirm"><label><input type="checkbox" checked={agreed} disabled={busy} onChange={e => setAgreed(e.target.checked)} />我已核对本版本参数、目标及影响范围</label><Button variant="primary" icon="check" disabled={!agreed || busy} onClick={() => void run({ action: "confirm" })}>{busy ? "提交中…" : "确认并执行此版本"}</Button></div>}
    {task.nextAttempt === "automatic" && <p role="status">首次执行失败，已安排自动重试（1/1）。</p>}
    {task.attempt > 1 && <small>已启动 {task.attempt} 次执行</small>}
    {task.error && <p role="status" className="task-warning">{task.error}</p>}
    {canRetry && <Button variant="primary" icon="refresh" disabled={busy}
      onClick={() => void run({ action: "retry", version: task.attempt ?? 0 })}>{busy ? "提交中…" : "重试"}</Button>}
    <details className="task-history"><summary>执行记录</summary>
      <p>任务版本 {task.revision} · 参数版本 {task.parameterVersion}</p>
      <ol>{task.events.map((event, i) => <li key={i}>{states[event.status]} · {new Date(event.at).toLocaleString()}</li>)}</ol>
    </details>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export default function EngineeringPanel({ threadId, kind, refreshKey, onDelivered = null, tasks: provided = null }) {
  const [localTasks, setLocalTasks] = useState([]);
  const [localLoaded, setLocalLoaded] = useState(false);
  const [localParameters, setLocalParameters] = useState({ version: 0, rows: [] });
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [opened, setOpened] = useState(false);
  const [tab, setTab] = useState("tasks");
  const panelId = useId();
  const [focusRequest, setFocusRequest] = useState(null);
  const [highlightedTask, setHighlightedTask] = useState(null);
  const taskRefs = useRef(new Map());
  const delivered = useRef(new Set());
  const previousStatuses = useRef(new Map());
  const initializedStatuses = useRef(false);

  // 由 AgentPanel 传入时共用同一份任务数据，避免两个面板各自轮询。
  const tasks = provided?.tasks ?? localTasks;
  const parameters = provided?.parameters ?? localParameters;
  const loaded = provided ? true : localLoaded;
  const errorMessage = error || provided?.error || "";

  const localRefresh = useCallback(async () => {
    const data = await readThreadTasks(threadId);
    setLocalTasks(data.tasks ?? []);
    setLocalParameters(data.parameters ?? { version: 0, rows: [] });
    setLocalLoaded(true);
    return data;
  }, [threadId]);
  const refresh = provided?.refresh ?? localRefresh;

  useEffect(() => {
    if (!onDelivered) return;
    const newFiles = tasks.filter(task => task.status === "completed" && task.result?.savedPath && !delivered.current.has(task.id));
    if (newFiles.length) {
      newFiles.forEach(task => delivered.current.add(task.id));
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
  const visible = tasks.filter(task => task.kind in kinds && (!kind || task.kind === kind));
  const pending = visible.filter(task => ["awaiting_confirmation", "queued", "executing", "verifying"].includes(task.status)).length;
  const results = visible.filter(task => task.status === "completed");
  useEffect(() => { if (pending) setOpened(true); }, [Boolean(pending)]);
  // 任务卡片上的"任务单"按钮：展开面板、切到任务单页并定位到对应任务。
  useEffect(() => {
    const handler = event => {
      const detail = event.detail;
      if (detail?.threadId !== threadId || !detail?.taskId) return;
      setOpened(true);
      setTab("tasks");
      setFocusRequest({ taskId: detail.taskId });
    };
    window.addEventListener("engineering-task-focus", handler);
    return () => window.removeEventListener("engineering-task-focus", handler);
  }, [threadId]);
  useEffect(() => {
    if (!focusRequest || !opened || tab !== "tasks") return;
    const element = taskRefs.current.get(focusRequest.taskId);
    if (!element) return; // 任务列表尚未渲染，等下一次更新再试
    element.open = true;
    // 只滚动内容区：scrollIntoView 会连面板标题和标签页一起滚走。
    const content = element.closest(".engineering-content");
    if (content) {
      const delta = element.getBoundingClientRect().top - content.getBoundingClientRect().top;
      content.scrollTo({ top: Math.max(0, content.scrollTop + delta - 8), behavior: "smooth" });
    }
    setHighlightedTask(focusRequest);
    setFocusRequest(null);
  }, [focusRequest, opened, tab, tasks]);
  useEffect(() => {
    if (!highlightedTask) return;
    const timer = setTimeout(() => setHighlightedTask(null), 1800);
    return () => clearTimeout(timer);
  }, [highlightedTask]);
  useEffect(() => {
    if (provided) return;
    let active = true;
    const load = () => { if (active) localRefresh().catch(e => active && setError(e.message)); };
    // detail 既可能是线程 id（旧格式），也可能是 { threadId, task }。
    const updated = event => {
      const detail = event.detail;
      const target = typeof detail === "string" ? detail : detail?.threadId;
      if (target !== threadId) return;
      setOpened(true);
      if (detail?.task?.id) setLocalTasks(previous => [detail.task, ...previous.filter(task => task.id !== detail.task.id)]);
      load();
    };
    load();
    const timer = pending ? setInterval(load, 1000) : null;
    window.addEventListener("engineering-task-updated", updated);
    return () => { active = false; if (timer) clearInterval(timer); window.removeEventListener("engineering-task-updated", updated); };
  }, [provided, localRefresh, threadId, refreshKey, Boolean(pending)]);
  function edit(index, key, value) { setDraft(old => ({ ...old, rows: old.rows.map((row, i) => i === index ? { ...row, [key]: value } : row) })); }
  const region = id => ({ id: `${panelId}-${id}`, role: "tabpanel", "aria-labelledby": `${panelId}-tab-${id}`, hidden: tab !== id, tabIndex: 0 });
  return <details className="engineering-panel" open={opened || Boolean(kind)} onToggle={e => setOpened(e.currentTarget.open)}>
    <summary><span className="task-panel-icon"><Icon name="task" /></span><strong>工程任务</strong>
      {pending > 0 && <span className="task-count">{pending} 待处理</span>}
      <Icon name="chevron" />
    </summary>
    <div className="engineering-tabs" role="tablist" aria-label="工程任务"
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
        aria-selected={tab === id} aria-controls={`${panelId}-${id}`} tabIndex={tab === id ? 0 : -1} onClick={() => setTab(id)}>
        {label}{id === "results" && results.length > 0 && <span className="tab-count">{results.length}</span>}
      </Button>)}
    </div>
    <div className="engineering-content">
    <section {...region("tasks")}>
      {!visible.length && <EmptyState icon="task" title="暂无任务" description="在对话里描述工程需求，任务单会显示在这里。" />}
      {visible.map(task => <details className={`engineering-task${highlightedTask?.taskId === task.id ? " task-focused" : ""}`} key={task.id}
        ref={element => {
          if (element) taskRefs.current.set(task.id, element);
          else taskRefs.current.delete(task.id);
        }}
        open={["awaiting_confirmation", ...activeStatuses].includes(task.status) || undefined}>
        <summary>
          <Icon name={task.kind === "wps" ? "file" : "drawing"} />
          <strong title={task.plan.outputTitle || kinds[task.kind]}>{task.plan.outputTitle || kinds[task.kind]}</strong>
          <span className={`task-status ${task.status}`}>{activeStatuses.includes(task.status) && <span className="progress-spinner" aria-hidden="true" />}{states[task.status]}</span>
          <Icon name="chevron" />
        </summary>
        <Plan key={`${task.id}:${task.revision}`} task={task} threadId={threadId} refresh={refresh} />
      </details>)}
    </section>
    <section {...region("parameters")}>
      <h3>共享参数 <small>版本 {parameters.version}</small></h3>
      <div className="confirmation-scroll"><table><thead><tr><th>参数</th><th>值</th><th>单位</th><th>来源</th>{draft && <th>操作</th>}</tr></thead><tbody>{(draft?.rows || parameters.rows).map((row, index) => <tr key={index}>{["name", "value", "unit", "source"].map(key => <td key={key}>{draft ? <input aria-label={`${{name:"参数名称",value:"参数值",unit:"单位",source:"来源"}[key]} ${index + 1}`} value={row[key]} maxLength={key === "value" ? 1000 : key === "source" ? 500 : key === "unit" ? 40 : 100} onChange={e => edit(index, key, e.target.value)} /> : row[key]}</td>)}{draft && <td><Button variant="danger" size="sm" onClick={() => setDraft(old => ({ ...old, rows: old.rows.filter((_, i) => i !== index) }))}>移除</Button></td>}</tr>)}</tbody></table></div>
      {!parameters.rows.length && !draft && <EmptyState icon="sliders" title="暂无共享参数" description="确认任务时用到的参数会记录在这里。" />}
      {draft ? <div className="scope-controls"><Button variant="secondary" size="sm" icon="plus" disabled={saving} onClick={() => setDraft(old => ({ ...old, rows: [...old.rows, { name: "", value: "", unit: "", source: "用户录入" }] }))}>添加参数</Button><Button variant="primary" size="sm" disabled={saving} onClick={async () => { setSaving(true); setError(""); try { await action(threadId, { action: "save_parameters", version: draft.version, rows: draft.rows }); setDraft(null); await refresh(); } catch (e) { setError(e.message); } finally { setSaving(false); } }}>保存为新版本</Button><Button variant="ghost" size="sm" disabled={saving} onClick={() => setDraft(null)}>取消</Button></div> : <Button variant="secondary" size="sm" icon="sliders" onClick={() => setDraft({ version: parameters.version, rows: parameters.rows.map(row => ({ ...row })) })}>编辑共享参数</Button>}
    </section>
    <section {...region("results")}>
      {results.length ? <ul className="result-list">{results.map(task => <ResultRow task={task} threadId={threadId} key={task.id} />)}</ul>
        : <EmptyState icon="folder" title="暂无成果" description="任务执行完成后，生成的图纸与文档会列在这里。" />}
    </section>
    {errorMessage && <p role="alert">{errorMessage}</p>}
    </div>
  </details>;
}
