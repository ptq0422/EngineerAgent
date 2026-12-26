"use client";

import dynamic from "next/dynamic";
import Icon from "./ui-icon";
import { sourceReference, specificationQuote } from "../lib/solidworks-requirements.mjs";
import Badge from "./ui/badge";
import Button from "./ui/button";
import { useState } from "react";
import { reviewed, solidWorksAcceptanceState, solidWorksAssemblyChecks } from "../lib/task-progress.mjs";
import EmptyState from "./ui/empty-state";
import { cadDelivery } from "./cad-delivery.mjs";

const SolidWorksMotion = dynamic(() => import("./solidworks-motion"), { ssr: false });

const labels = {
  entity_exists: "图元数量", text: "图纸文字", dimension: "尺寸标注",
  feature_geometry: "特征几何", layer_exists: "图层", view_exists: "视图",
  feature_count: "成员数量", feature_diameter: "圆直径", feature_dimension: "特征外廓尺寸",
  hole_pattern_relation: "孔组位置与间距", hole_location_relation: "孔位尺寸", diameter_relation: "直径标注", detail_diameter_relation: "详图与主图孔径",
  drawing_linetype: "图层线型", projection_alignment: "投影对齐",
  linear_dimension_relation: "尺寸测量点", feature_presence_relation: "必画图元",
  anchor_containment_relation: "区域归属",
  native_linear_dimension: "原生线性尺寸", geometry_check: "几何检查", annotation_check: "标注检查", generated_geometry: "关联视图几何", concentric_relation: "圆心一致性",
  section_hatch_relation: "剖面填充边界",
  line_endpoints: "直线端点", polyline_vertices: "多段线几何", dimension_witnesses: "线性尺寸测量点",
  section_check: "剖视检查", linework_check: "线条检查", hatch: "图案填充",
  centerline: "中心线", hidden_line: "隐藏线", deferred: "待检查项",
};
const fields = {
  description: "说明",
  count: "数量", minimum: "最少数量", layer: "图层", name: "名称", entity_type: "图元类型",
  content: "文字", value: "尺寸", diameter: "直径", tolerance: "容差", center: "圆心",
  length: "长度", width: "宽度", height: "高度", depth: "深度", thickness: "厚度",
  radius: "半径", quantity: "数量", spacing: "间距", target: "目标", view: "视图",
  length_mm: "长度（mm）", width_mm: "宽度（mm）", diameter_mm: "直径（mm）",
  anchors: "测量点", anchor: "核对点", boundary: "所属区域", axis: "方向", unit: "单位", source: "来源",
  members: "成员", holes: "圆孔", outline: "轮廓", circle: "关联圆", datum: "基准点",
  pitch_x: "X 向孔距", pitch_y: "Y 向孔距", view_scale: "视图比例", view_origin: "视图原点",
};
const statuses = {
  passed: ["通过", "success"], failed: ["未通过", "danger"], pending: ["未检查", "neutral"],
};

export function taskRequirements(plan) {
  return plan.requirements ?? plan.planV2?.requirements ?? [];
}

export function taskValue(value) {
  if (value == null || value === "") return "—";
  if (Array.isArray(value)) return value.map(taskValue).join("、") || "—";
  if (typeof value === "object") return Object.entries(value)
    .map(([key, entry]) => `${fields[key] || key} ${taskValue(entry)}`).join(" · ") || "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value);
}

export function measurementSummary(rule) {
  const { value, diameter, axis, unit, members, tolerance } = rule.expected ?? {};
  const label = rule.kind === "feature_diameter" ? "直径" : `${axis?.toUpperCase()} 向外廓`;
  const scope = members?.length ? `共 ${members.length} 个，逐个核对` : "";
  return `${scope}${label} ${value ?? diameter} ${unit ?? ""}${tolerance == null ? "" : `，容差 ${tolerance}`}`;
}

function validationFailed(task) {
  if (task.status !== "failed") return false;
  const events = task.events ?? [];
  const start = events.findLastIndex(event => event.status === "queued");
  return events.slice(Math.max(start, 0)).some(event => event.status === "verifying");
}

function checkStatus(kind, result) {
  if (typeof result?.passed !== "boolean") return "pending";
  return result.passed ? "passed" : "failed";
}

export function hasTaskAcceptance(task) {
  if (task.plan?.motionTask && !task.result?.motionStudies?.length && !task.result?.requirementAcceptance?.length) return false;
  if (task.kind === "solidworks" || task.kind === "solidworks_mcp") {
    if (task.result?.acceptancePending || task.result?.acceptanceCompleted || task.projectBlock?.rows?.length) return true;
    if (task.result?.diagnosticOnly) return false;
    return task.status === "verifying" || task.status === "completed" &&
      (task.result?.requirementAcceptance?.length > 0 || solidWorksAssemblyChecks(task).length > 0);
  }
  return ["create", "modify"].includes(task.kind) && (task.status === "completed" || validationFailed(task));
}

function reportRows(task) {
  const coverage = new Map((task.plan.coverage ?? []).map(item => [item.id, item]));
  const results = task.result?.requirements ?? [];
  const remaining = new Set(results);
  const byRule = new Map();
  for (const result of results) {
    const key = JSON.stringify([result.kind, result.id ?? ""]);
    if (!byRule.has(key)) byRule.set(key, []);
    byRule.get(key).push(result);
  }
  const rows = taskRequirements(task.plan).map(rule => {
    const result = byRule.get(JSON.stringify([rule.kind, rule.id ?? ""]))?.shift();
    remaining.delete(result);
    const criterion = rule.kind === "request_coverage" ? coverage.get(rule.id) : undefined;
    if (criterion) coverage.delete(rule.id);
    const { deferred_check: deferredCheck, ...expected } = rule.source_expected ?? rule.expected ?? {};
    return {
      title: criterion?.source || rule.source || labels[deferredCheck] ||
        (rule.kind === "generated_geometry" && rule.id?.startsWith("pattern:") ? "阵列成员位置与形状" :
          rule.kind === "generated_geometry" && rule.id?.startsWith("design:") ? "设计图元位置与形状" :
          rule.kind === "generated_geometry" && rule.id?.startsWith("projection:") ? "板件投影轮廓与边线" : labels[rule.kind] || rule.kind),
      subject: rule.kind === "deferred" && rule.request_quote ? rule.request_quote :
        criterion || rule.source ? "" : [rule.view, rule.target || expected.name, rule.id].filter(Boolean).join(" · "),
      expected: criterion ? `${criterion.minimum ? "至少 " : ""}${criterion.expected}`
        : rule.kind === "deferred" && typeof expected.description === "string" && Object.keys(expected).length === 1 ? expected.description
        : rule.kind === "native_linear_dimension" ? `核对两个测量点、方向及实测值 ${expected.value} ${expected.unit}`
        : rule.kind === "detail_diameter_relation" ? `按视图比例折算后与 ${expected.source} 直径相同`
        : rule.kind === "concentric_relation" && expected.circles ? `最大圆心距 ≤ ${expected.tolerance}（${expected.circles.join("、")}）`
        : rule.kind === "annotation_check" && expected.layout ? expected.layout
        : ["feature_dimension", "feature_diameter"].includes(rule.kind) ? measurementSummary(rule)
        : rule.kind === "generated_geometry" ? `核对 ${expected.entities?.length ?? 0} 个图元的位置和形状` : taskValue(expected),
      actual: result?.actual,
      status: checkStatus(rule.kind, result),
    };
  });
  for (const criterion of coverage.values()) {
    const result = byRule.get(JSON.stringify(["request_coverage", criterion.id]))?.shift();
    remaining.delete(result);
    rows.push({ title: criterion.source, expected: `${criterion.minimum ? "至少 " : ""}${criterion.expected}`,
      actual: result?.actual, status: checkStatus("request_coverage", result) });
  }
  for (const result of remaining) {
    rows.push({ title: labels[result.kind] || result.kind, subject: result.id,
      expected: taskValue(result.expected), actual: result.actual,
      status: checkStatus(result.kind, result) });
  }
  return rows;
}

const origins = { request: "原始要求", document: "资料要求", model: "模型关联", manual: "人工核对" };

function EvidenceReview({ evidence }) {
  const counts = Object.entries(evidence.counts).map(([name, count]) => name + " " + count).join(" · ");
  return <details open={evidence.rows.length <= 3}>
    <summary>逐条需求核对 · {counts}</summary>
    <p>依据独立规则、DWG 回读和确认记录核对。部分关联只证明列出的事实，缺少证据仍需复核。</p>
    <ul>{evidence.rows.map(item => <li key={item.id}>
      <small>{item.id} · {item.category} · {item.status}</small>
      {item.text}
      {item.records?.map(record => <small key={record}>{record}</small>)}
      {item.subject && <small>绘制对象描述 · {item.subject}</small>}
      {item.parts?.filter(part => part.rules.length > 0).map(part => <small key={"part-" + part.offset}>
        {part.status} · {part.text}
      </small>)}
      {item.uncovered && <small>尚待核对 · {item.uncovered}</small>}
      {item.proposalNotes?.map((reason, index) => <small key={"proposal-" + index}>候选未采纳 · {reason}</small>)}
      {item.readings?.map((text, index) => <small key={"reading-" + index}>{item.decision ? "设计依据与图纸复核" : "DWG 实测"} · {text}</small>)}
      {item.measurements?.map((field, index) => <small key={index}>
        {field.name}{field.kind === "balance" && "（左右孔心边距）"} · {item.measured ? "实测" : "计划"} {field.passed == null ? "缺少读数" :
          [field.before, field.after].map(group => group.map(x => Number(x.toPrecision(10))).join(" / ")).join(" → ") + " " + field.unit}
        {" · "}{field.ids.join("、")}
      </small>)}
      {item.rules.length > 0 && <small>{item.rules.join("、")}</small>}
    </li>)}</ul>
    {evidence.assumptions.length > 0 && <>
      <strong>设计假设（模型提出）</strong>
      <ul>{evidence.assumptions.map((text, i) => <li key={i}>{text}</li>)}</ul>
    </>}
  </details>;
}

export function RequestTrace({ task, rows }) {
  const trace = task.plan.requestTrace;
  if (!trace) return null;
  const evidence = rows ?? reportRows(task);
  const handles = new Map(task.result?.geometryHandles ?? []);
  const linked = trace.links.map(link => {
    const matches = (task.result?.requirements ?? []).filter(r => r.kind === link.kind && (r.id ?? "") === (link.id ?? ""));
    const row = evidence[link.index];
    const status = link.ambiguous || matches.length !== 1 ? "pending" : row?.status ?? "pending";
    return { ...link, row, status };
  });
  const review = task.result?.requestEvidence ?? task.plan.requestEvidence;
  const independent = linked.filter(item => ["request", "document"].includes(item.origin));
  const passed = independent.filter(item => item.status === "passed").length;
  return <section className="cad-request-trace" aria-label="需求追踪">
    <div className="task-report-heading">
      <strong>需求追踪</strong>
      <Badge tone="neutral">独立规则 {independent.length} 项{rows && ` · 通过 ${passed} 项`}</Badge>
    </div>
    {review && <EvidenceReview evidence={review} />}
    {(task.result?.requirements ?? []).filter(item => item.kind === "dimension_chain_relation").map(item =>
      <p key={item.id}>图内尺寸链 · {item.id} · {item.passed === true ? "通过" : "未通过"} · {item.actual}</p>
    )}
    {task.plan.requestContract && <details>
      <summary>规划前需求契约 · {task.plan.requestContract.requests.length} 次请求</summary>
      <p>分类用于核对原意。历史要求以最新修订为准，实测结果见下方验收项目。</p>
      {task.plan.requestContract.inheritedMissing && <p>早期版本未记录需求契约。</p>}
      {task.plan.requestContract.requests.map((request, index) => <div key={index}>
        <strong>请求 {index + 1} · 资料规则 {request.documents.length} 项</strong>
        <ul>{request.clauses.map(row => <li key={row.id}>
          <small>第 {row.turn} 轮 · {row.withdrawnBy ? "已撤销" : row.needsReview ? "撤销对象待确认" : row.kind}</small>
          {row.withdrawnBy ? <del>{row.text}</del> : row.text}
        </li>)}</ul>
      </div>)}
    </details>}
    {trace.inheritedMissing && <p>来源版本缺少原文记录，仅显示本次可追踪的内容。</p>}
    {trace.review.length > 0 && <details open={trace.review.length <= 3}>
      <summary>未独立核对的原文 · {trace.review.length} 段</summary>
      <p>请核对这些原文中的工程要求。模型关联只说明规则出处，不能证明整段要求已满足。</p>
      <ul>{trace.review.map((item, i) => <li key={i}>
        {trace.messages.length > 1 && <small>请求 {item.message} · </small>}{item.text}
      </li>)}</ul>
    </details>}
    {linked.length > 0 && <details>
      <summary>查看规则和图元 · {linked.length} 项</summary>
      <ul className="task-report-list">{linked.map(({ origin, source, id, kind, outputs, row, status, index }) =>
        <li className="task-report-item" key={index}>
          <div className="task-report-heading"><div>{origins[origin]} · {source}<small>{id || kind}</small></div>
            {rows && <Badge tone={statuses[status][1]}>规则{statuses[status][0]}</Badge>}
          </div>
          <div>预期 · {row?.expected ?? "未记录"}</div>
          {outputs.length > 0 && <div>对象 · {outputs.map(key => handles.has(key) ? `${key} #${handles.get(key)}` : key).join("、")}</div>}
          {rows && status !== "pending" && row?.actual != null && <div>实测 · {taskValue(row.actual)}</div>}
        </li>)}</ul>
    </details>}
  </section>;
}

export function TaskVersion({ task, currentVersion, result = false, showDesktop = false }) {
  const parameterVersion = (result ? task.result?.parameterVersion : undefined) ?? task.parameterVersion;
  const revision = (result ? task.confirmedRevision : undefined) ?? task.revision;
  const outdated = parameterVersion != null && currentVersion != null
    ? parameterVersion !== currentVersion : task.outdated;
  return <div className="task-version">
    <span>任务版本 {revision ?? "—"}</span>
    <span>{result ? "成果参数版本" : "参数版本"} {parameterVersion ?? "—"}</span>
    {showDesktop && task.result?.desktopOpened && <span>已在 AutoCAD 中打开</span>}
    {outdated && <Badge tone="warning">旧参数版本{currentVersion != null ? ` · 当前 ${currentVersion}` : ""}</Badge>}
  </div>;
}

export function RevisionComparison({ check, result }) {
  const names = { opening: "起侧边距 / 洞宽 / 终侧边距", columns: "左边距 / 右边距 / 孔距",
    diameter: "孔径", move: "孔心位移 X / Y", span: "轮廓跨度", slot: "槽长 / 槽宽" };
  const format = value => Array.isArray(value) ? value.map(format).join(" / ")
    : typeof value === "number" ? Number(value.toPrecision(10)).toString() : String(value);
  const changed = Object.entries(result?.changed ?? check.change);
  const kept = result?.kept ?? check.keep;
  const added = result?.added ?? check.add;
  return <section className="task-review-checks" style={{ overflowWrap: "anywhere" }}>
    <h4>{result ? "两版 DWG 实测对照" : "修订验收目标"}</h4>
    <p>{result ? "已回读" : "预计"} · 变化 {changed.length} 项 · 保持 {kept.length} 项 · 新增 {added.length} 项</p>
    {check.intent.map((rule, i) => <div key={i}>
      {rule.ids[0]} · {names[rule.kind]} · 目标 {format(rule.target)} {check.unit}
      {result && <> · 实测 {format(result.measures[i].actual)} {check.unit}</>}
    </div>)}
    {result?.status === "partial" && <p className="task-warning">仅完成部分对照，请人工核对缺证据或移除项。</p>}
    <details><summary>可比几何明细（含排版引起的坐标变化）</summary>
      {result && changed.length > 0 ? <div className="cad-revision-data" tabIndex={0} aria-label="两版几何对照">
        <table><thead><tr><th>图元 · 属性</th><th>修订前</th><th>修订后</th></tr></thead>
          <tbody>{changed.flatMap(([id, fields]) => Object.entries(fields).map(([key, pair]) =>
            <tr key={JSON.stringify([id,key])}><th scope="row">{id} · {names[key] || key}</th>
              <td>{format(pair[0])}</td><td>{format(pair[1])}</td></tr>))}</tbody></table>
      </div> : changed.map(([id, fields]) => <div key={id}>{id} · {fields.join("、")}</div>)}
      {kept.length > 0 && <div>保持 · {kept.join("、")}</div>}
      {added.length > 0 && <div>新增 · {added.join("、")}</div>}
      {check.remove.length > 0 && <div>移除待核对 · {check.remove.join("、")}</div>}
      {result?.missing.length > 0 && <div>旧版缺证据 · {result.missing.join("、")}</div>}
      <small>按命名图元核对几何和尺寸，未覆盖自由文字、样式及未命名对象。</small>
    </details>
  </section>;
}

export function CadDeliveryStatus({ task, compact = false, rows = reportRows(task) }) {
  const state = cadDelivery(task, rows);
  if (!state) return null;
  const warning = state.conflict || !task.result?.verified || task.result?.saveError;
  const tone = warning ? "warning" : reviewed(task) ? "brand" : state.incomplete ? "neutral" : "success";
  const status = <Badge tone={tone} icon={<Icon name={warning ? "alert" : tone === "neutral" ? "clock" : "check"} />}>
    {task.result?.saveError ? "保存异常" : state.title}
  </Badge>;
  const layout = <span className="cad-layout-verdict" data-issue={state.layoutIssues.length > 0}>排版{state.layout === "无记录" ? "暂无记录" : state.layoutIssues.length ? "冲突 " + state.layoutIssues.length + " 条" : state.layout}</span>;
  if (compact) return <div className="cad-result-status">{status}{layout}</div>;
  return <section className="task-review-checks cad-verdict">
    <div className="cad-result-status" role="status">{status}{layout}
      <span>{task.result?.verified ? "DWG 已保存并回读" : "DWG 回读未确认"}</span>
    </div>
    {task.result?.template && task.kind === "create" && <p>
      {task.result.sheetAreaVerified ? "新增图元已核对模板绘图区" : "未核实模板绘图区，请检查图框和标题栏。"}
      {task.result.nominalDimensionsVerified ? " · 已核对新增标注无附加公差" :
        task.plan.calls?.some(([name]) => name === "dimension_create") && " · 请核对模板是否附加了公差。"}
    </p>}
    <p>{state.failed || state.pending ? [state.failed && `${state.failed} 项检查未通过`, state.pending && `${state.pending} 项尚未判定`].filter(Boolean).join("，") + "。" :
      rows.length ? `${rows.length} 项自动检查均通过。` : "暂无自动检查记录。"}
      {state.total ? state.open ? `仍有 ${state.open} 条需求缺少完整证据。` : "暂无待补证的需求。" : "未记录逐条需求证据。"}</p>
    {state.layoutIssues.length > 0 && <details><summary>查看排版冲突</summary>
      <ul>{state.layoutIssues.map((text, i) => <li key={i}>{taskValue(text)}</li>)}</ul></details>}
    {state.layoutPending.length > 0 && <details><summary>待核对的标注（{state.layoutPending.length} 条）</summary>
      <ul>{state.layoutPending.map((text, i) => <li key={i}>{taskValue(text)}</li>)}</ul></details>}
    <ReviewAction task={task} rows={rows} state={state} />
  </section>;
}

function ReviewAction({ task, rows, state }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  if (!state || !task.result?.verified || !task.result.cadId || task.result.saveError) return null;
  const done = reviewed(task);
  async function save() {
    setSaving(true);
    setError("");
    try {
      const res = await fetch("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: done ? "reopen_cad" : "acknowledge_cad", thread_id: task.thread,
          task_id: task.id, revision: task.revision, review_snapshot: task.updatedAt }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "复核未保存，请刷新重试。");
    } catch (err) {
      setError(err.message);
    } finally {
      window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail: task.thread }));
      setSaving(false);
    }
  }
  const issues = rows.filter(row => row.status !== "passed");
  return <section className="cad-review-action">
    {!done && issues.length > 0 && <details>
      <summary>待核对的检查项（{issues.length}）</summary>
      <ul>{issues.map((row, i) => <li key={i}>{row.subject || row.title} · {taskValue(row.actual ?? row.expected)}</li>)}</ul>
    </details>}
    <div className="cad-review-controls">
      {done ? <p><Icon name="clock" />复核时间 <time dateTime={task.cadReviewReceipt.at}>
        {new Date(task.cadReviewReceipt.at).toLocaleString("zh-CN", { hour12: false })}</time></p> :
        <p>请先核对下方记录。确认仅关闭本版提醒，原始检查结果会保留。</p>}
      <Button icon={saving ? "clock" : done ? "undo" : "check"} disabled={saving}
        variant={done ? "secondary" : "primary"} onClick={save}>
        {saving ? "保存中…" : done ? "撤销复核" : state.conflict ? "已知悉问题，关闭提醒" : "确认已复核"}
      </Button>
    </div>
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function RequirementSourceCell({ row }) {
  const quote = specificationQuote(row);
  return <td className="requirement-source">
    {row.source && <small>{sourceReference(row.source)}</small>}
    {(quote !== "—" || !row.source) && <span>{quote}</span>}
  </td>;
}

export function SolidWorksConditions({ conditions = [], commonTarget }) {
  if (!conditions.length) return null;
  return <section aria-label="公共设计约定">
    <h4>公共设计约定</h4>
    <p>以下约定用于建模和解释相关规格，不单独计入验收。</p>
    <ul>{conditions.map(({ target, parameter, specification, source, quote, original }, index) =>
      <li key={index}>{target && target !== commonTarget && target + " · "}{parameter} <strong>{specification}</strong>
        {source && <small> · {sourceReference(source)}</small>}
        {(original || (quote && quote !== specification)) && <small>原文　{original || quote}</small>}
      </li>)}</ul>
  </section>;
}

function liveRows(task) {
  return task.acceptanceProgress?.rows ?? (task.plan?.modelRequirements?.parameters || [])
    .map(row => ({ ...row, status: row.criteria ? "criteria" : "pending" }));
}

export function AcceptanceProgress({ task }) {
  if (task.plan?.motionTask) return null;
  if ((task.status !== "verifying" && task.backgroundReview !== "running") || !["solidworks", "solidworks_mcp"].includes(task.kind)) return null;
  const rows = liveRows(task).filter(row => row.status !== "criteria");
  const done = rows.filter(row => !["pending", "checking"].includes(row.status)).length;
  return <div className="sw-acceptance-progress" role="status">
    <strong>{task.acceptanceProgress?.stage || "正在核对保存的模型"}</strong>
    {rows.length > 0 && <span>已核对 {done} / {rows.length} 项参数</span>}
    <progress aria-label="参数验收进度" max={rows.length || 1} value={rows.length ? done : undefined} />
  </div>;
}

function SolidWorksTaskAcceptance({ task }) {
  const [filter, setFilter] = useState(null);
  const requirementsById = new Map((task.plan?.modelRequirements?.parameters || []).filter(row => row.id).map(row => [row.id, row]));
  const live = task.status === "verifying" || task.backgroundReview === "running";
  const checkLabels = {
    component_count: "总装实例数量", no_interference: "总装无干涉", bounding_box_mm: "包围盒", volume_mm3: "体积", mass_kg: "质量",
    solid_body_count: "实体数量", mate_count: "配合数量",
  };
  const checks = solidWorksAssemblyChecks(live ? { ...task, result: task.acceptanceProgress } : task);
  const nativeRows = checks.flatMap(({ document, step, result }) => {
    if (!result) return [];
    const target = document?.toLowerCase().endsWith(".sldprt") ? "零件" :
      (task.plan?.parallelBuild || document?.toLowerCase().endsWith(".sldasm") ? "总装" : "模型");
    if (!result.checks?.length) return [{
      target, document, parameter: step, detail: result.message,
      status: result.verdict === "pass" ? "passed" : ["fail", "failed"].includes(result.verdict) ? "failed" : "missing",
    }];
    return result.checks.map(check => ({
      target, document, parameter: check.basis?.label || checkLabels[check.name] || check.name,
      specification: taskValue(check.expected), actual: check.actual, unit: check.unit,
      source: check.basis?.source, detail: check.detail || check.note,
      status: check.passed === true ? "passed" : check.passed === false ? "failed" : "missing",
    }));
  });
  const rows = [...nativeRows, ...(live ? liveRows(task) : task.result?.requirementAcceptance ?? task.projectBlock?.rows ?? [])];
  const methods = new Map(), issues = new Map();
  for (const { inspection } of rows) {
    if (!inspection) continue;
    methods.set(inspection.name, (methods.get(inspection.name) ?? 0) + 1);
    if (inspection.issue) issues.set(inspection.issue, (issues.get(inspection.issue) ?? 0) + 1);
  }
  const active = !live && filter?.task === task.id && filter;
  const subset = active ? rows.filter(row => row.inspection?.[active.field] === active.label) : [];
  const visible = subset.length ? subset : rows;
  const verdicts = {
    passed: ["通过", "success"], failed: ["实测不符", "danger"],
    missing: ["待复核", "warning"], criteria: ["验收条件", "neutral"],
    ...(live && { checking: ["核对中", "neutral"], pending: ["待核对", "neutral"] }),
  };
  const counts = Object.fromEntries(Object.keys(verdicts).map(key => [key, 0]));
  for (const row of rows) counts[solidWorksAcceptanceState(row)]++;
  const formatReading = reading => taskValue(typeof reading === "number" ? Number(reading.toFixed(6)) : reading);
  return <div className="task-acceptance" aria-label="必要参数验收">
    <AcceptanceProgress task={task} />
    {task.plan?.motionTask && task.result?.nativePreview && <p>运动采样验收仅覆盖已回读的姿态。全程干涉、间隙和原生限位需另行取证。</p>}
    <SolidWorksConditions conditions={task.plan?.modelRequirements?.conditions} />
    {task.projectBlock && <p className="task-warning">仅展示版本核对通过的零件初检记录。
      本次工程尚未完成，{task.projectBlock.interfaces} 项装配接口与 {task.projectBlock.studies} 项运动工况等待核验。</p>}
    {(live ? task.acceptanceProgress : task.result)?.motionStudies?.length > 0 &&
      <SolidWorksMotion task={task} />}
    {rows.length ? <>
      <div className="task-report-counts" aria-label="验收统计">
        {Object.entries(verdicts).filter(([key]) => (!live && key !== "criteria") || counts[key]).map(([key, [label, tone]]) => <Badge key={key} tone={tone}>{label} {counts[key]}</Badge>)}
      </div>
      {!live && methods.size > 0 && <section className="sw-inspection-methods" aria-label="参数验收分析">
        {[["name", "验收方法", methods], ["issue", "待复核原因", issues]].map(([field, title, items]) =>
          items.size > 0 && <div key={field} role="group" aria-label={title}>
            <strong>{title}</strong>
            {[...items].sort((a, b) => b[1] - a[1]).map(([label, count]) => {
              const selected = active?.field === field && active.label === label;
              return <button key={label} type="button" aria-pressed={!!selected}
                onClick={() => setFilter(selected ? null : { task: task.id, field, label })}>
                {label} <b>{count}</b>
              </button>;
            })}
          </div>)}
        {subset.length > 0 && <div role="status">
          正在查看 {active.label} · {subset.length} 项
          <button type="button" onClick={() => setFilter(null)}>显示全部</button>
        </div>}
      </section>}
      <div className="confirmation-scroll model-acceptance-table" tabIndex={0} role="region" aria-label="必要参数对比">
        <table>
          <thead><tr>{["对象", "必要参数", "要求规格", "模型实测", "判定", task.plan?.modelRequirements?.format === "checklist-v1" ? "来源与原文依据" : "来源与规格原文", "实测依据"].map(text =>
            <th scope="col" key={text}>{text}</th>)}</tr></thead>
          <tbody>{visible.map((row, index) => {
            const requirement = requirementsById.get(row.id) || row;
            const state = solidWorksAcceptanceState(row);
            const [label, tone] = verdicts[state];
            const acceptedByAgent = state === "passed" && row.reviewCorrection?.action === "accept";
            const original = row.reviewCorrection?.before;
            const countUnit = row.rule?.op === "component_type_count" ? "种" : "个";
            return <tr key={row.id ?? index}>
              <td>{row.target || "—"}{row.document && <small>{row.document}</small>}</td>
              <th scope="row">{row.parameter}{row.id && <small>{[row.id, row.inspection?.name].filter(Boolean).join(" · ")}</small>}</th>
              <td>{row.specification}{row.comparison?.unit && <small>
                单位 {row.comparison.unit === "count" ? countUnit : row.comparison.unit}
              </small>}{row.comparison?.tolerance != null && <small>
                允许偏差 ±{row.comparison.tolerance} {row.comparison.toleranceUnit ?? row.comparison.unit}
              </small>}</td>
              <td>{acceptedByAgent && <small>原始测量记录</small>}
                {row.actual == null ? "—" : [formatReading(row.actual), row.unit === "count" ? countUnit : row.unit]
                .filter(Boolean).join(" ")}{row.measurement && <small>{row.measurement}</small>}
                {row.instancesChecked?.map((item, i) => <small key={i}>
                  {item.measurement} · {formatReading(item.actual)} · {item.passed == null ? "待复核" : item.passed ? "通过" : "不符"}
                </small>)}
                {row.observations && <small>取样 {row.observations.map(formatReading).join("、")}</small>}</td>
              <td><Badge tone={tone}>{acceptedByAgent ? "智能体复核通过" :
                state === "failed" && typeof row.actual === "number" ? "实测超差" : label}</Badge>
                {row.detail && <small>{row.detail}</small>}
                {row.reviewCorrection && row.reviewCorrection.action !== "accept" && <small>已按复核后的绑定重新计算</small>}
                {row.agentReview && <small>{acceptedByAgent ? "判定理由" : "智能体复核"} · {row.agentReview}</small>}
                {acceptedByAgent && original && <small>原判定 · {verdicts[original.status]?.[0]}</small>}
                {acceptedByAgent && (original?.detail || original?.inspectionErrors?.length > 0) && <details>
                  <summary>查看原判定依据</summary>
                  {original.detail && <small>{original.detail}</small>}
                  {original.inspectionErrors?.map((error, i) => <small key={i}>{error}</small>)}
                </details>}
                {row.reviewError && <small>{row.reviewError}</small>}
                {row.inspection?.nextStep && <small>建议补测 · {row.inspection.nextStep}</small>}
                {row.inspectionErrors?.map((error, i) => <small key={i}>{error}</small>)}</td>
              <RequirementSourceCell row={requirement} />
              <td>{!row.evidence?.length && "—"}
                {row.evidence?.length > 0 && <details>
                  <summary>查看 {row.evidence.length} 条模型读数</summary>
                  {row.evidence.map((item, i) => <small key={item.id ?? i}>
                    {item.id && <strong>#{item.id} · </strong>}
                    {item.configuration && <span>配置 {item.configuration} · </span>}
                    {item.instance && <strong>{item.instance} · </strong>}
                    {item.supportingRims?.length > 0 && <span>相邻柱面 {item.supportingRims.join("、")} · </span>}
                    {item.measurement} · {formatReading(item.actual)} {item.unit === "count" ? countUnit : item.unit}
                  </small>)}
                </details>}
              </td>
            </tr>;
          })}</tbody>
        </table>
      </div>
    </> : !live && <EmptyState icon="task" title="暂无必要参数验收记录" />}
  </div>;
}

export default function TaskAcceptance({ task }) {
  if (task.kind === "solidworks" || task.kind === "solidworks_mcp") return <SolidWorksTaskAcceptance task={task} />;
  return <DrawingTaskAcceptance task={task} />;
}

function DrawingTaskAcceptance({ task }) {
  const rows = reportRows(task);
  const [filter,setFilter] = useState("");
  const cad = ["create","modify"].includes(task.kind);
  const failed = validationFailed(task);
  const counts = { passed: 0, failed: 0, pending: 0 };
  for (const row of rows) counts[row.status]++;
  const activeFilter = cad && counts[filter] ? filter : "";
  return <div className="task-acceptance" data-tutorial-target="acceptance-report">
    <CadDeliveryStatus task={task} rows={rows} />
    {task.plan.revisionCheck && <RevisionComparison check={task.plan.revisionCheck} result={task.result?.revisionComparison} />}
    <RequestTrace task={task} rows={rows} />
    {failed && <div className="task-review-error" role="status">
      <strong>验收阶段失败</strong>
      {task.error && <p>{task.error}</p>}
      {!task.result?.requirements?.length && <p>本次执行未保存逐项验收结果。</p>}
    </div>}
    {rows.length ? <>
      <div className="task-report-counts" aria-label="验收统计" data-tutorial-target="acceptance-counts">{Object.entries(statuses).map(([key, [label, tone]]) =>
        cad ? <button key={key} type="button" disabled={!counts[key]} aria-pressed={activeFilter === key}
          title={activeFilter === key ? "显示全部验收项" : "只看" + label} onClick={() => setFilter(activeFilter === key ? "" : key)}>
          <span className="cad-count-dot" data-status={key} />{label} <strong>{counts[key]}</strong></button> :
          <Badge key={key} tone={tone}>{label} {counts[key]}</Badge>)}
          {activeFilter && <button type="button" onClick={() => setFilter("")}>显示全部</button>}</div>
      <ul className="task-report-list" aria-label="验收项目">{rows.map((row, index) => {
        if (activeFilter && row.status !== activeFilter) return null;
        const [label, tone] = statuses[row.status];
        return <li key={index} data-status={row.status} className="task-report-item" data-tutorial-target="acceptance-item">
          <div className="task-report-heading"><div><strong>{row.title}</strong>{row.subject && <small>{row.subject}</small>}</div>
            <Badge tone={tone}>{label}</Badge></div>
          <dl className="task-report-values">
            <div><dt>预期</dt><dd>{row.expected === "—" ? "未记录" : row.expected}</dd></div>
            <div><dt>实测</dt><dd>{row.actual == null ? "未记录" : taskValue(row.actual)}</dd></div>
          </dl>
        </li>;
      })}</ul>
    </> : <EmptyState icon="task" title="暂无逐项验收记录" />}
  </div>;
}
