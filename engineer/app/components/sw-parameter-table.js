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

function MassTable({ mass }) {
  if (!mass) return null;
  const rows = [
    ["质量", num(mass.mass_kg, 6), "kg"],
    ["体积", num(mass.volume_mm3), "mm³"],
    ["表面积", num(mass.surface_area_mm2), "mm²"],
    ["重心", vector(mass.center_of_mass_mm), "mm"],
  ];
  for (const key of moments) {
    const value = mass.moments_kg_mm2?.[key];
    if (typeof value === "number") rows.push([`惯性矩 ${key}`, num(value, 2), "kg·mm²"]);
  }
  return <Table caption="质量与重心" note="重心为模型坐标系" head={["项目", "数值", "单位"]} rows={rows} />;
}

function BoxTable({ box }) {
  if (!box || !Array.isArray(box.size)) return null;
  return <Table caption="包围盒" note="模型坐标系，mm"
    head={["方向", "最小", "最大", "尺寸"]}
    rows={axes.map((axis, index) => [axis, num(box.min?.[index]), num(box.max?.[index]), num(box.size[index])])} />;
}

function PropertyTable({ properties }) {
  const entries = Object.entries(properties ?? {});
  if (!entries.length) return null;
  return <Table caption="自定义属性" note="文件级" head={["属性名", "值", "计算值"]}
    rows={entries.map(([name, entry]) => [name, entry?.value || "—", entry?.resolved || "—"])} />;
}

function DimensionTable({ dimensions }) {
  if (!dimensions?.length) return null;
  return <Table caption="尺寸" note={`共 ${dimensions.length} 项`}
    head={["尺寸名", "所属特征", "数值", "单位", "只读"]}
    rows={dimensions.map(row => {
      const [value, unit] = typeof row.value_mm === "number" ? [row.value_mm, "mm"]
        : typeof row.value_deg === "number" ? [row.value_deg, "°"]
          : [row.value, "文档单位"];
      return [row.full_name || "—", row.feature || "—", num(value, 4), unit, row.read_only ? "是" : "否"];
    })} />;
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

// 验收读取结果：后端返回哪几段就渲染哪几段，全部用表格呈现。
export default function SwParameterTable({ data, loading, error, onRetry, empty = "尚未读取参数。" }) {
  if (error) return <EmptyState icon="alert" title="读取失败" description={error}
    action={onRetry && <Button size="sm" icon="refresh" onClick={onRetry}>重试</Button>} />;
  if (loading) return <p className="sw-note" role="status"><span className="progress-spinner" aria-hidden="true" />正在通过 SolidWorks COM 读取…</p>;
  if (!data) return <p className="sw-note">{empty}</p>;
  const sections = [
    <InterferenceTable key="interference" interference={data.interference} />,
    <MassTable key="mass" mass={data.mass} />,
    <BoxTable key="box" box={data.bounding_box_mm} />,
    <PropertyTable key="properties" properties={data.properties} />,
    <DimensionTable key="dimensions" dimensions={data.dimensions} />,
  ].filter(Boolean);
  if (!sections.length) return <p className="sw-note">该零部件没有可读的参数，可能已被压缩或轻化。请先在 SolidWorks 中还原。</p>;
  return <div className="sw-tables">{sections}</div>;
}