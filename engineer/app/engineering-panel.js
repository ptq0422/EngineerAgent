"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import DwgPreview from "./dwg-preview";
import Icon from "./ui-icon";
import OpenOutput from "./open-output";
import ChatActivity from "./chat-activity";
import { DocumentRecommendation, WebReferences } from "./web-reference";

const states = { superseded: "已由新任务接续", awaiting_input: "待补充", awaiting_confirmation: "待确认", queued: "排队中", executing: "执行中", verifying: "校验中", completed: "已完成", failed: "失败", interrupted: "中断待核对" };
const kinds = { create: "生成图纸", modify: "修改图纸", wps: "生成文档", solidworks: "SolidWorks 零件" };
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

function WorkflowSteps({ task }) {
  const stages = task.plan.geometry?.stages || [];
  const operation = {
    create: [["prepare", "准备图纸"], ...(stages.length ? stages.map((stage, index) =>
      [`draw_${index + 1}`, stage.title, `${stage.entity_count} 个图元`]) : [["draw_1", "绘制图元"]])],
    modify: [["prepare", "核对原图副本"], ["apply", "修改图元"]],
    solidworks: [
      ...(task.status === "completed" && !task.result?.measuredProfile ? [] : [["connect", "连接 SolidWorks MCP"]]),
      ["prepare", "创建零件"], ["sketch", "批量绘制草图"], ["extrude", "拉伸实体"],
    ],
    wps: [["replace", "写入设计章节"]],
  }[task.kind];
  const planned = task.kind === "wps" ? [
    ["project_sources", "检索项目资料", task.plan.projectScoped ? `${task.plan.projectSources?.length || 0} 个资料片段` : "无绑定目录"],
    ["read_template", "读取模板"], ["draft", "编制章节"],
  ] : [];
  const execution = [...operation, ["save", "保存"], ["validate", "校验"], ["deliver", "交付"]];
  const latest = Object.values(task.activityRuns ?? {}).filter(run => run.id !== "planning").at(-1);
  const events = new Map((latest?.events ?? []).filter(event => event.kind === "step").map(event => [event.name, event.status]));
  const statusLabel = { done: "完成", running: "进行中", failed: "失败", stopped: "中断", waiting: "待执行" };
  const statusFor = id => {
    if (task.status === "completed") return id === "deliver" && (task.result?.saveError || task.error) ? "failed" : "done";
    return task.status === "queued" ? "waiting" : events.get(id) || "waiting";
  };
  return <section aria-label="工作流步骤">
    <h4>工作流步骤</h4>
    <ol className="workflow-steps">
      {[...planned, ...execution].map(([id, label, detail]) => {
        const status = planned.some(([key]) => key === id) ? "done" : statusFor(id);
        return <li key={id} className={`workflow-step ${status}`}>
          <span>{label}{detail && <small>{detail}</small>}</span>
          <span>{status === "running" && <span className="progress-spinner" aria-hidden="true" />}{statusLabel[status]}</span>
        </li>;
      })}
    </ol>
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

function PartDimensions({ part }) {
  const bolt = part.bolt_pattern;
  return <dl className="shape-spec">
    <div><dt>外径</dt><dd>{part.outer_diameter} mm</dd></div>
    <div><dt>厚度</dt><dd>{part.thickness} mm</dd></div>
    {part.bore_diameter > 0 && <div><dt>中心通孔</dt><dd>⌀{part.bore_diameter} mm</dd></div>}
    {bolt && <div><dt>安装通孔</dt><dd>{bolt.count} × ⌀{bolt.hole_diameter} mm · PCD {bolt.pitch_diameter} mm</dd></div>}
  </dl>;
}

function SolidWorksPreview({ task, name, threadId, caption }) {
  const dialog = useRef(null);
  const part = task.plan.radialPart;
  const bolt = part.bolt_pattern;
  const dimension = part.outer_diameter;
  const measured = task.result?.measuredProfile;
  const circles = measured ?? [
    { x: 0, y: 0, radius: dimension / 2 },
    ...(part.bore_diameter > 0 ? [{ x: 0, y: 0, radius: part.bore_diameter / 2 }] : []),
    ...(bolt ? Array.from({ length: bolt.count }, (_, index) => {
      const angle = index * 2 * Math.PI / bolt.count;
      return { x: bolt.pitch_diameter / 2 * Math.cos(angle),
        y: bolt.pitch_diameter / 2 * Math.sin(angle), radius: bolt.hole_diameter / 2 };
    }) : []),
  ];
  const bounds = circles[0].radius * 1.1;
  const previewLabel = measured ? "从已保存模型读取的正视轮廓" : "任务参数正视示意";
  return <>
    <button className="result-preview icon-label" type="button" aria-label={`预览 ${name}`}
      onClick={() => dialog.current.showModal()}>{caption}</button>
    <dialog ref={dialog} className="settings-dialog" aria-label={`预览 ${name}`}>
      <h3>{name}</h3>
      <p>{previewLabel}</p>
      <svg role="img" aria-label={previewLabel}
        viewBox={`${circles[0].x - bounds} ${-circles[0].y - bounds} ${bounds * 2} ${bounds * 2}`}
        width="100%" height="220" fill="#f2f6f8" stroke="#36616e" strokeWidth={dimension / 180}>
        {circles.map(({ x, y, radius }, index) => <circle key={index} cx={x} cy={-y}
          r={radius} fill={index === 0 ? undefined : "white"} />)}
      </svg>
      <PartDimensions part={part} />
      {task.result?.verified && <p>复验 · {task.result.bodies} 个实体 · {task.result.volumeMm3.toLocaleString(undefined, { maximumFractionDigits: 2 })} mm³</p>}
      {task.result?.boundingBoxMm && <p>外形尺寸 {task.result.boundingBoxMm.join(" × ")} mm</p>}
      {task.result?.savedPath && <details><summary>已保存到工作区</summary><p>{task.result.savedPath}</p></details>}
      {task.result?.saveError && <p role="status" className="task-warning">{task.result.saveError}</p>}
      <form method="dialog" className="settings-actions">
        <a href={`/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id })}`}>下载 SLDPRT</a>
        <button>关闭</button>
      </form>
        <OpenOutput receipt={task.result?.outputReceipt} />
    </dialog>
  </>;
}

function ResultRow({ task, threadId }) {
  const wps = task.kind === "wps";
  const solidworks = task.kind === "solidworks";
  const name = task.result?.filename || task.result?.savedPath?.split(/[\\/]/).at(-1) ||
    task.plan.outputTitle || (wps ? "Word 文档" : solidworks ? "SolidWorks 零件" : "DWG 图纸");
  const caption = <><Icon name="eye" />预览</>;
  return <li className="result-row">
    <span className="result-icon"><Icon name={wps ? "file" : solidworks ? "block" : "drawing"} /></span>
    <span className="result-name" title={name}>{name}</span>
    {solidworks ? <SolidWorksPreview task={task} name={name} threadId={threadId} caption={caption} /> : wps && task.result?.preview
      ? <a className="result-preview icon-label" href={`/api/wps-library?preview=${task.plan.documentId}`} target="_blank" rel="noreferrer" aria-label={`预览 ${name}`}>{caption}</a>
      : <button className="result-preview icon-label" type="button" disabled={wps} title={wps ? "此文档尚无 PDF 预览" : undefined}
          aria-label={`预览 ${name}`} onClick={() => window.dispatchEvent(new CustomEvent("engineering-artifact-open",
            { detail: { threadId, cadId: task.result?.cadId || task.id, name } }))}>{caption}</button>}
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
    <WorkflowSteps task={task} />
    {plan.geometry?.assumptions?.length > 0 && <section aria-label="建议默认参数">
      <h4>建议默认参数</h4>
      <ul>{plan.geometry.assumptions.map((value, index) => <li key={index}>{value}</li>)}</ul>
    </section>}
    <WebReferences sources={plan.webSources} />
    {task.pendingWebRecommendation && <details>
      <summary>先确认是否收录推荐文档</summary>
      <DocumentRecommendation reference={plan.webRecommendation} threadId={threadId} />
    </details>}
    {task.kind === "create" && <GeometryTable entities={plan.geometry.entities} unit={plan.unit} />}
    {task.kind === "solidworks" && <section aria-label="SolidWorks 建模参数">
      <h4>SolidWorks 建模参数</h4><PartDimensions part={plan.radialPart} />
    </section>}
    {task.kind === "modify" && <>
      <p>影响 {new Set(plan.rows.map(row => row.handle)).size} 个实体；新增 {plan.calls.length} 个实体。范围：{{ selected: "选中实体", same_radius: "模型空间内全部同半径圆", current_block: "仅当前图块参照整体属性" }[plan.scope]}</p>
      {canConfirm && <div className="scope-controls"><label>作用范围<select disabled={busy} value={plan.scope} onChange={e => void run({ action: "scope", scope: e.target.value })}>
        <option value="selected">仅选中实体</option>
        <option value="same_radius" disabled={plan.seedEdits.length !== 1 || plan.seedEdits[0].operation !== "radius"}>全部同规格孔（同半径圆）</option>
        <option value="current_block" disabled={plan.seedRows.length !== 1 || plan.seedRows[0].original.type !== "AcDbBlockReference"}>仅当前图块参照</option>
      </select></label>
      {plan.scope === "selected" && plan.seedRows.length > 1 && <fieldset><legend>核对选中实体</legend>{[...new Set(plan.seedRows.map(row => row.handle))].map(handle => <label key={handle}><input type="checkbox" checked={selected.includes(handle)} onChange={e => setSelected(old => e.target.checked ? [...old, handle] : old.filter(value => value !== handle))} />#{handle}</label>)}<button disabled={busy || !selected.length} onClick={() => void run({ action: "scope", scope: "selected", handles: selected })}>更新范围并重新确认</button></fieldset>}
      </div>}
      {plan.scope === "same_radius" && <p>按几何半径匹配模型空间圆，可能包含不同用途的孔，请逐项核对位置。块内部实体不包含在此范围。</p>}
      {plan.rows.some(row => row.original.type === "AcDbBlockReference") && <p>同名引用数：{Math.max(...plan.rows.map(row => row.original.reference_count || 0))}。此任务修改图块参照的整体属性，不修改共享块定义；其他引用保持原状。</p>}
      <div className="confirmation-scroll"><table><caption>目标与修改前后值</caption><thead><tr><th>句柄 / 图层 / 位置</th><th>原值</th><th>目标值</th></tr></thead><tbody>{plan.rows.map((row, index) => <tr key={index}><th>#{row.handle} · {row.original.layer}<small>{show(row.original.center || row.original.insertion_point || row.original.start)}</small></th><td>{properties(row.before)}{row.operation === "radius" && <small>原直径 {row.before.radius * 2}</small>}</td><td>{properties(row.after)}{row.operation === "radius" && <small>新直径 {row.after.radius * 2}</small>}</td></tr>)}</tbody></table></div>
      <button onClick={() => setPreviewOpen(value => !value)}>{previewOpen ? "收起定位预览" : "在原图高亮修改目标"}</button>
      {previewOpen && <div className="task-dwg-preview"><DwgPreview file={preview} highlights={plan.rows.map(row => row.original)} /></div>}
    </>}
    {task.kind === "wps" && <>
      {plan.projectSources?.length > 0 && <details><summary>项目资料 · {plan.projectSources.length}</summary>
        <ul>{plan.projectSources.map(source => <li key={source.id}>{source.path} · {source.section}</li>)}</ul>
      </details>}
      <section aria-label="设计文档章节"><h4>设计文档章节</h4>
        {plan.replacements.map((row, index) => <details className="wps-section" key={index}>
          <summary>{row.section || row.old_text}{row.source_ids?.length > 0 && <small>{row.source_ids.join(" · ")}</small>}</summary>
          <small>{row.old_text ? `模板位置 · ${row.old_text}` : "追加到模板末尾"}</small>
          <p>{row.new_text || "（清空）"}</p>
        </details>)}
      </section>
    </>}
    {task.parameters.length > 0 && <details><summary>本任务使用的工程参数快照</summary><ul>{task.parameters.map(row => <li key={row.name}>{row.name}：{row.value} {row.unit} · 来源：{row.source || "用户录入"}</li>)}</ul></details>}
    {canConfirm && <div className="task-confirm"><label><input type="checkbox" checked={agreed} disabled={busy} onChange={e => setAgreed(e.target.checked)} />我已核对本版本参数、目标及影响范围</label><button className="primary" disabled={!agreed || busy} onClick={() => void run({ action: "confirm" })}>{busy ? "提交中…" : "确认并执行此版本"}</button></div>}
    {task.nextAttempt === "automatic" && <p role="status">首次执行失败，已安排自动重试（1/1）。</p>}
    {task.attempt > 1 && <small>已启动 {task.attempt} 次执行</small>}
    {task.error && <p role="status" className="task-warning">{task.error}</p>}
    {canRetry && <button className="primary" disabled={busy}
      onClick={() => void run({ action: "retry", version: task.attempt ?? 0 })}>{busy ? "提交中…" : "重试"}</button>}
    <details className="task-history"><summary>执行记录</summary>
      <p>任务版本 {task.revision} · 参数版本 {task.parameterVersion}</p>
      <ol>{task.events.map((event, i) => <li key={i}>{states[event.status]} · {new Date(event.at).toLocaleString()}</li>)}</ol>
    </details>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export default function EngineeringPanel({ threadId, kind, refreshKey, onDelivered = null }) {
  const [tasks, setTasks] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [parameters, setParameters] = useState({ version: 0, rows: [] });
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [opened, setOpened] = useState(false);
  const [tab, setTab] = useState("tasks");
  const panelId = useId();
  const delivered = useRef(new Set());
  const previousStatuses = useRef(new Map());
  const initializedStatuses = useRef(false);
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
  const refresh = useCallback(async () => {
    const response = await fetch(`/api/tasks?${new URLSearchParams({ thread: threadId })}`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "任务列表读取失败。");
    setTasks(data.tasks); setParameters(data.parameters); setLoaded(true);
  }, [threadId]);
  useEffect(() => {
    let active = true;
    const load = () => { if (active) refresh().catch(e => active && setError(e.message)); };
    const updated = event => { if (event.detail === threadId) { setOpened(true); load(); } };
    load();
    const timer = pending ? setInterval(load, 1000) : null;
    window.addEventListener("engineering-task-updated", updated);
    return () => { active = false; if (timer) clearInterval(timer); window.removeEventListener("engineering-task-updated", updated); };
  }, [refresh, threadId, refreshKey, Boolean(pending)]);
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
      {tabs.map(({ id, label, icon }) => <button key={id} type="button" className="icon-label" role="tab" id={`${panelId}-tab-${id}`}
        aria-selected={tab === id} aria-controls={`${panelId}-${id}`} tabIndex={tab === id ? 0 : -1} onClick={() => setTab(id)}>
        <Icon name={icon} />{label}{id === "results" && results.length > 0 && <span className="tab-count">{results.length}</span>}
      </button>)}
    </div>
    <div className="engineering-content">
    <section {...region("tasks")}>
      {!visible.length && <p className="task-empty">暂无任务</p>}
      {visible.map(task => <details className="engineering-task" key={task.id}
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
      <div className="confirmation-scroll"><table><thead><tr><th>参数</th><th>值</th><th>单位</th><th>来源</th>{draft && <th>操作</th>}</tr></thead><tbody>{(draft?.rows || parameters.rows).map((row, index) => <tr key={index}>{["name", "value", "unit", "source"].map(key => <td key={key}>{draft ? <input aria-label={`${{name:"参数名称",value:"参数值",unit:"单位",source:"来源"}[key]} ${index + 1}`} value={row[key]} maxLength={key === "value" ? 1000 : key === "source" ? 500 : key === "unit" ? 40 : 100} onChange={e => edit(index, key, e.target.value)} /> : row[key]}</td>)}{draft && <td><button onClick={() => setDraft(old => ({ ...old, rows: old.rows.filter((_, i) => i !== index) }))}>移除</button></td>}</tr>)}</tbody></table></div>
      {!parameters.rows.length && !draft && <p className="task-empty">暂无共享参数</p>}
      {draft ? <div className="scope-controls"><button disabled={saving} onClick={() => setDraft(old => ({ ...old, rows: [...old.rows, { name: "", value: "", unit: "", source: "用户录入" }] }))}>添加参数</button><button disabled={saving} className="primary" onClick={async () => { setSaving(true); setError(""); try { await action(threadId, { action: "save_parameters", version: draft.version, rows: draft.rows }); setDraft(null); await refresh(); } catch (e) { setError(e.message); } finally { setSaving(false); } }}>保存为新版本</button><button disabled={saving} onClick={() => setDraft(null)}>取消</button></div> : <button onClick={() => setDraft({ version: parameters.version, rows: parameters.rows.map(row => ({ ...row })) })}>编辑共享参数</button>}
    </section>
    <section {...region("results")}>
      {results.length ? <ul className="result-list">{results.map(task => <ResultRow task={task} threadId={threadId} key={task.id} />)}</ul>
        : <p className="task-empty">暂无成果</p>}
    </section>
    {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
