"use client";

import Badge from "./ui/badge";
import EmptyState from "./ui/empty-state";

const labels = {
  entity_exists: "图元数量", text: "图纸文字", dimension: "尺寸标注",
  feature_geometry: "特征几何", layer_exists: "图层", view_exists: "视图",
  drawing_linetype: "图层线型", projection_alignment: "投影对齐",
  linear_dimension_relation: "尺寸测量点", feature_presence_relation: "必画图元",
  geometry_check: "几何检查", annotation_check: "标注检查", generated_geometry: "墙体与开口几何",
  line_endpoints: "直线端点", polyline_vertices: "多段线几何", dimension_witnesses: "线性尺寸测量点",
  section_check: "剖视检查", linework_check: "线条检查", hatch: "图案填充",
  centerline: "中心线", hidden_line: "隐藏线", deferred: "待检查项",
};
const fields = {
  count: "数量", minimum: "最少数量", layer: "图层", name: "名称", entity_type: "图元类型",
  content: "文字", value: "尺寸", diameter: "直径", tolerance: "容差", center: "圆心",
  length: "长度", width: "宽度", height: "高度", depth: "深度", thickness: "厚度",
  radius: "半径", quantity: "数量", spacing: "间距", target: "目标", view: "视图",
  length_mm: "长度（mm）", width_mm: "宽度（mm）", diameter_mm: "直径（mm）",
  anchors: "测量点", axis: "方向", unit: "单位", source: "来源",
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

function validationFailed(task) {
  if (task.status !== "failed") return false;
  const events = task.events ?? [];
  const start = events.findLastIndex(event => event.status === "queued");
  return events.slice(Math.max(start, 0)).some(event => event.status === "verifying");
}

function checkStatus(kind, result) {
  if (kind === "deferred" || kind === "projection_alignment" || typeof result?.passed !== "boolean") return "pending";
  return result.passed ? "passed" : "failed";
}

export function hasTaskAcceptance(task) {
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
      title: criterion?.source || rule.source || labels[deferredCheck] || labels[rule.kind] || rule.kind,
      subject: criterion || rule.source ? "" : [rule.view, rule.target || expected.name, rule.id].filter(Boolean).join(" · "),
      expected: criterion ? `${criterion.minimum ? "至少 " : ""}${criterion.expected}`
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

export default function TaskAcceptance({ task }) {
  const rows = reportRows(task);
  const failed = validationFailed(task);
  const counts = { passed: 0, failed: 0, pending: 0 };
  for (const row of rows) counts[row.status]++;
  return <div className="task-acceptance" data-tutorial-target="acceptance-report">
    {task.status === "completed" && task.result?.verified && <p role="status">
      {counts.failed ? `DWG 已保存并回读，${counts.failed} 项验收未通过。` : "DWG 已保存并回读。逐项验收见下方。"}
    </p>}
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
