"use client";

import Badge from "./ui/badge";
import Button from "./ui/button";
import { useState } from "react";
import { reviewed } from "../lib/task-progress.mjs";
import EmptyState from "./ui/empty-state";
import { cadDelivery } from "./cad-delivery.mjs";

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
  return ["create", "modify", "solidworks", "solidworks_mcp"].includes(task.kind) &&
    (task.status === "completed" || validationFailed(task));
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
    const specification = task.plan.sharedSpecifications?.[rule.specification];
    return {
      title: specification?.label || criterion?.source || rule.source || labels[deferredCheck] ||
        (rule.kind === "generated_geometry" && rule.id?.startsWith("pattern:") ? "阵列成员位置与形状" :
          rule.kind === "generated_geometry" && rule.id?.startsWith("design:") ? "设计图元位置与形状" :
          rule.kind === "generated_geometry" && rule.id?.startsWith("projection:") ? "板件投影轮廓与边线" : labels[rule.kind] || rule.kind),
      subject: specification ? [specification.id, rule.view, rule.target, labels[rule.kind]].filter(Boolean).join(" · ") :
        rule.kind === "deferred" && rule.request_quote ? rule.request_quote :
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
  const boundSpecifications = new Set(taskRequirements(task.plan).map(rule => rule.specification));
  for (const spec of Object.values(task.plan.sharedSpecifications ?? {})) {
    if (boundSpecifications.has(spec.id)) continue;
    rows.push({ title: spec.label, subject: `${spec.id} · ${spec.source}`, status: "pending",
      expected: `${spec.expected} ${spec.unit}（±${spec.tolerance}）` });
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

export function TaskVersion({ task, currentVersion, result = false }) {
  const parameterVersion = (result ? task.result?.parameterVersion : undefined) ?? task.parameterVersion;
  const revision = (result ? task.confirmedRevision : undefined) ?? task.revision;
  const outdated = parameterVersion != null && currentVersion != null
    ? parameterVersion !== currentVersion : task.outdated;
  return <div className="task-version">
    <span>任务版本 {revision ?? "—"}</span>
    <span>{result ? "成果参数版本" : "参数版本"} {parameterVersion ?? "—"}</span>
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
      {changed.map(([id, fields]) => <div key={id}>{id} · {result
        ? Object.entries(fields).map(([key, pair]) => key + " " + pair.map(format).join(" → ")).join("、")
        : fields.join("、")}</div>)}
      {kept.length > 0 && <div>保持 · {kept.join("、")}</div>}
      {added.length > 0 && <div>新增 · {added.join("、")}</div>}
      {check.remove.length > 0 && <div>移除待核对 · {check.remove.join("、")}</div>}
      {result?.missing.length > 0 && <div>旧版缺证据 · {result.missing.join("、")}</div>}
      <small>按命名图元核对几何和尺寸，未覆盖自由文字、样式及未命名对象。</small>
    </details>
  </section>;
}

export function CadDeliveryStatus({ task, compact = false }) {
  const state = cadDelivery(task, reportRows(task));
  if (!state) return null;
  if (compact) return <small className="task-warning">{state.title} · 排版 {state.layout}</small>;
  return <section className="task-review-checks" role="status">
    <strong>{state.title}</strong>
    <p>{task.result?.verified ? "DWG 已保存并回读" : "DWG 回读未确认"} · 排版 {state.layout}</p>
    <p>自动检查 {state.failed} 项未通过，{state.pending} 项未判定。{state.total
      ? `需求记录中有 ${state.open} 条缺少完整证据。` : "未记录逐条需求证据。"}</p>
    {state.layoutIssues.length > 0 && <details><summary>查看排版冲突</summary>
      <ul>{state.layoutIssues.map((text, i) => <li key={i}>{taskValue(text)}</li>)}</ul></details>}
  </section>;
}

function ReviewAction({ task, rows }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const state = cadDelivery(task, rows);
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
  return <section className="task-review-checks">
    {!done && rows.some(row => row.status !== "passed") && <ul>{rows.filter(row => row.status !== "passed").map((row, i) =>
      <li key={i}>{row.subject || row.title} · {taskValue(row.actual ?? row.expected)}</li>)}</ul>}
    <p>{done ? "本版复核时间 " + new Date(task.cadReviewReceipt.at).toLocaleString() :
      "核对下方记录后，可关闭本版提醒。原始检查结果保留，修订版需单独复核。"}</p>
    <Button size="sm" disabled={saving} variant={done ? "secondary" : "primary"} onClick={save}>
      {saving ? "保存中…" : done ? "撤销复核" : state.conflict ? "已知悉问题，关闭提醒" : "确认已复核"}</Button>
    {error && <p role="alert">{error}</p>}
  </section>;
}

const modelLabels = {
  bounding_box_mm: "包围盒", mass_kg: "质量", volume_mm3: "体积", surface_area_mm2: "表面积",
  bbox_x: "包围盒 X 向", bbox_y: "包围盒 Y 向", bbox_z: "包围盒 Z 向", dimension: "模型尺寸",
  feature_count: "特征数量", solid_body_count: "实体数量", component_count: "组件实例数",
  mate_count: "配合数量", no_interference: "无装配干涉",
};
const modelUnits = {
  bounding_box_mm: "mm", mass_kg: "kg", volume_mm3: "mm³", surface_area_mm2: "mm²",
  solid_body_count: "个", component_count: "个", feature_count: "个", mate_count: "个",
  count: "个", components: "个", bodies: "个", features: "个", mates: "个", "mm^3": "mm³", deg: "°",
};

function modelCheckRows(task) {
  const result = task.result || {};
  const entries = result.modelChecks?.length ? result.modelChecks : [{ result: {
    requested: task.plan.finalVerification,
    ...(task.kind === "solidworks" && result.verified ? { measured: {
      solid_body_count: result.bodies, volume_mm3: result.volumeMm3,
      bounding_box_mm: { size: result.boundingBoxMm },
    }} : {}),
  }}];
  const rows = entries.flatMap(({ document, step, result: reading = {} }) => {
    const checks = reading.checks || [];
    const measured = reading.measured || {};
    const requested = Object.entries(reading.requested || {}).flatMap(([name, expected]) =>
      modelLabels[name] && !checks.some(check => check.name === name) ? [{ name, expected }] : []);
    const rows = [...checks, ...requested];
    if (!rows.length) {
      for (const [name, actual] of Object.entries(measured)) {
        if (modelLabels[name] && actual != null) rows.push({
          name, actual: name === "bounding_box_mm" ? actual.size : actual,
        });
      }
    }
    if (!rows.length && reading.message && (step || reading.verdict)) rows.push({
      name: step || "模型验收", note: reading.message,
      passed: reading.verdict === "pass" ? true : reading.verdict === "fail" ? false : null,
    });
    return rows.flatMap(row => {
      const title = row.basis?.label || modelLabels[row.name] || row.name;
      const unit = modelUnits[row.unit] || row.unit || modelUnits[row.name];
      const base = { ...row, document: document || task.result?.filename || "模型成果", title, unit,
        status: typeof row.passed === "boolean" ? checkStatus(null, row) : row.expected == null && row.actual != null ? "observed" : "pending" };
      if (row.name !== "bounding_box_mm" || (!Array.isArray(row.expected) && !Array.isArray(row.actual))) return [base];
      return ["X", "Y", "Z"].map((axis, index) => {
        const expected = row.expected?.[index];
        const actual = row.actual?.[index];
        const status = expected == null ? (actual == null ? "pending" : "observed")
          : actual == null || row.passed == null ? "pending"
            : Number.isFinite(row.tolerance) ? (Math.abs(actual - expected) <= row.tolerance ? "passed" : "failed")
              : base.status;
        return { ...base, title: `${title} ${axis}`, expected, actual, status };
      });
    });
  });
  const boundSpecifications = new Set(rows.map(row => row.basis?.id ?? row.name));
  for (const spec of Object.values(task.plan.sharedSpecifications ?? {})) {
    if (boundSpecifications.has(spec.id)) continue;
    rows.push({ title: spec.label, document: task.result?.filename || "模型成果",
      expected: spec.expected, tolerance: spec.tolerance, unit: modelUnits[spec.unit] || spec.unit,
      basis: spec, status: "pending", detail: "任务单尚未指定测量对象。" });
  }
  return rows;
}

function SolidWorksTaskAcceptance({ task }) {
  const rows = modelCheckRows(task);
  const labels = { ...statuses, observed: ["仅实测", "neutral"] };
  const counts = { passed: 0, failed: 0, pending: 0, observed: 0 };
  for (const row of rows) counts[row.status]++;
  const value = (reading, unit) => reading == null ? "—" : [taskValue(reading), unit].filter(Boolean).join(" ");
  return <div className="task-acceptance" aria-label="模型验收">
    {rows.length ? <>
      <div className="task-report-counts" aria-label="验收统计">{Object.entries(labels).map(([key, [label, tone]]) =>
        (key !== "observed" || counts[key] > 0) && <Badge key={key} tone={tone}>{label} {counts[key]}</Badge>)}</div>
      <div className="confirmation-scroll model-acceptance-table" tabIndex={0} role="region" aria-label="模型参数对比">
        <table>
          <thead><tr>{["成果", "参数", "预期", "实测", "容差", "判定", "依据"].map(text =>
            <th scope="col" key={text}>{text}</th>)}</tr></thead>
          <tbody>{rows.map((row, index) => {
            const [label, tone] = labels[row.status];
            return <tr key={index}>
              <td>{row.document}</td><th scope="row">{row.title}
                {(row.basis?.id || row.measure || row.dimension) && <small>
                  {[row.basis?.id, modelLabels[row.measure], row.dimension].filter(Boolean).join(" · ")}
                </small>}
              </th>
              <td>{value(row.expected, row.unit)}</td><td>{value(row.actual, row.unit)}</td>
              <td>{row.tolerance == null ? "—" : `±${value(row.tolerance, row.unit)}`}</td>
              <td><Badge tone={tone}>{label}</Badge></td>
              <td>{row.basis?.source || "—"}{(row.detail || row.note) && <small>{row.detail || row.note}</small>}</td>
            </tr>;
          })}</tbody>
        </table>
      </div>
    </> : <EmptyState icon="task" title="暂无逐项验收记录" description={task.error || undefined} />}
  </div>;
}

export default function TaskAcceptance({ task }) {
  if (task.kind === "solidworks" || task.kind === "solidworks_mcp") return <SolidWorksTaskAcceptance task={task} />;
  const rows = reportRows(task);
  const failed = validationFailed(task);
  const counts = { passed: 0, failed: 0, pending: 0 };
  for (const row of rows) counts[row.status]++;
  return <div className="task-acceptance" data-tutorial-target="acceptance-report">
    <CadDeliveryStatus task={task} />
    <ReviewAction task={task} rows={rows} />
    {task.plan.revisionCheck && <RevisionComparison check={task.plan.revisionCheck} result={task.result?.revisionComparison} />}
    <RequestTrace task={task} rows={rows} />
    {failed && <div className="task-review-error" role="status">
      <strong>验收阶段失败</strong>
      {task.error && <p>{task.error}</p>}
      {!task.result?.requirements?.length && <p>本次执行未保存逐项验收结果。</p>}
    </div>}
    {rows.length ? <>
      <div className="task-report-counts" aria-label="验收统计" data-tutorial-target="acceptance-counts">{Object.entries(statuses).map(([key, [label, tone]]) =>
        <Badge key={key} tone={tone}>{label} {counts[key]}</Badge>)}</div>
      <ul className="task-report-list" aria-label="验收项目">{rows.map((row, index) => {
        const [label, tone] = statuses[row.status];
        return <li key={index} className="task-report-item" data-tutorial-target="acceptance-item">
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
