"use client";

import Badge from "./ui/badge";
import Button from "./ui/button";
import EmptyState from "./ui/empty-state";

const axes = ["X", "Y", "Z"];
const moments = ["Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz"];

function num(value, digits = 3) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toLocaleString("zh-CN", { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

function vector(values, digits = 3) {
  return Array.isArray(values) && values.length >= 3
    ? axes.map((axis, index) => `${axis} ${num(values[index], digits)}`).join("  ")
    : "—";
}

function Table({ caption, note, head, rows }) {
  if (!rows.length) return null;
  return <table className="sw-table">
    <caption>{caption}{note && <small>{note}</small>}</caption>
    <thead><tr>{head.map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>
      {row.map((cell, column) => column === 0
        ? <th scope="row" key={column}>{cell}</th>
        : <td key={column}>{cell}</td>)}
    </tr>)}</tbody>
  </table>;
}

function Properties({ title, rows, expanded = false }) {
  if (!rows.length) return null;
  return <details className="entity-properties" open={expanded}>
    <summary>{title}</summary>
    <dl>{rows.map(([label, value, note], index) => <div key={index}>
      <dt>{label}</dt><dd>{value}{note && <small>{note}</small>}</dd>
    </div>)}</dl>
  </details>;
}

function ModelProperties({ data }) {
  const { mass, bounding_box_mm: box, properties, dimensions } = data;
  const basic = mass ? [
    ["质量", num(mass.mass_kg, 6) + " kg"],
    ["体积", num(mass.volume_mm3) + " mm³"],
    ["表面积", num(mass.surface_area_mm2) + " mm²"],
    ["重心", vector(mass.center_of_mass_mm) + " mm", "模型坐标系"],
  ] : [];
  const inertia = moments.filter(key => typeof mass?.moments_kg_mm2?.[key] === "number")
    .map(key => [key, num(mass.moments_kg_mm2[key], 2) + " kg·mm²"]);
  const bounds = Array.isArray(box?.size) ? axes.map((axis, i) => [
    axis + " 方向", num(box.size[i]) + " mm", num(box.min?.[i]) + " 至 " + num(box.max?.[i]) + " mm",
  ]) : [];
  const custom = Object.entries(properties ?? {}).map(([name, entry]) =>
    [name, entry?.resolved || entry?.value || "—", entry?.resolved && entry.value !== entry.resolved && entry.value]);
  const sizes = (dimensions || []).map(row => {
    const value = typeof row.value_mm === "number" ? num(row.value_mm, 4) + " mm"
      : typeof row.value_deg === "number" ? num(row.value_deg, 4) + "°" : num(row.value, 4) + "（文档单位）";
    return [row.full_name || "—", value, [row.feature, row.read_only ? "只读" : "可编辑"].filter(Boolean).join(" · ")];
  });
  if (!(basic.length || bounds.length || custom.length || sizes.length)) {
    return <p className="sw-note">没有可读的参数，请检查零部件是否已还原。</p>;
  }
  return <>
    <Properties title="质量与重心" rows={basic} expanded />
    <Properties title="包围盒 · 模型坐标系" rows={bounds} expanded />
    <Properties title={"尺寸 · " + sizes.length} rows={sizes} expanded={!basic.length && !bounds.length} />
    <Properties title="自定义属性" rows={custom} expanded={!basic.length && !sizes.length} />
    <Properties title="惯性矩" rows={inertia} />
  </>;
}

function InterferenceTable({ interference }) {
  if (!interference) return null;
  const rows = (interference.interferences ?? []).map((item, index) => [
    `#${index + 1}`, (item.components ?? []).join(" ↔ ") || "—",
    item.component_count ?? (item.components ?? []).length, num(item.volume_mm3, 4),
  ]);
  return <section className="sw-check-result">
    <div className="sw-check-verdict">
      {interference.interference_found
        ? <Badge tone="danger">发现 {interference.interference_count} 处干涉</Badge>
        : <Badge tone="success">未发现干涉</Badge>}
      <span>{Array.isArray(interference.scope) ? `检查范围：${interference.scope.join("、")}` : "检查范围：整个装配体"}</span>
    </div>
    {rows.length > 0
      ? <Table caption="干涉明细" note="重叠体积按 SolidWorks 干涉检查计算" head={["序号", "零部件", "零件数", "重叠体积 mm³"]} rows={rows} />
      : <p className="sw-note">SolidWorks 干涉检查返回 0 处重叠，这是实测结果。</p>}
  </section>;
}


export default function SwParameterTable({ data, loading, error, onRetry, empty = "尚未读取参数。" }) {
  if (error) return <EmptyState icon="alert" title="读取失败" description={error}
    action={onRetry && <Button size="sm" icon="refresh" onClick={onRetry}>重试</Button>} />;
  if (loading) return <p className="sw-note" role="status"><span className="progress-spinner" aria-hidden="true" />正在读取质量、属性和尺寸…</p>;
  if (!data) return <p className="sw-note">{empty}</p>;
  return data.interference ? <InterferenceTable interference={data.interference} /> : <ModelProperties data={data} />;
}
