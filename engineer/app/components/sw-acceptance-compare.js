"use client";

import Badge from "./ui/badge";

const verdicts = {
  pass: { label: "通过", tone: "success" },
  fail: { label: "不符", tone: "danger" },
  unreadable: { label: "未读到", tone: "warning" },
  unclear: { label: "无法判定", tone: "neutral" },
  unknown_component: { label: "零部件不存在", tone: "danger" },
};
const massLabels = { mass_kg: "质量", volume_mm3: "体积", surface_area_mm2: "表面积" };
const axes = { x: "X", y: "Y", z: "Z" };

function parameterLabel(parameter) {
  if (massLabels[parameter]) return massLabels[parameter];
  if (parameter.startsWith("center_of_mass_")) return `重心 ${axes[parameter.at(-1)] ?? ""}`;
  if (parameter.startsWith("bbox_")) return `包围盒 ${axes[parameter.at(-1)] ?? ""}`;
  if (parameter.startsWith("dim:")) return `尺寸 ${parameter.slice(4)}`;
  if (parameter.startsWith("prop:")) return `属性 ${parameter.slice(5)}`;
  return parameter;
}

function value(text, unit) {
  if (text == null || text === "") return "—";
  const number = typeof text === "number"
    ? text.toLocaleString("zh-CN", { maximumFractionDigits: 4 })
    : String(text);
  return unit ? `${number} ${unit}` : number;
}

// AI 整理的期望参数与 SolidWorks 实测参数逐行对照。
export default function SwAcceptanceCompare({ result }) {
  const { rows, counts, modelUsed, knowledge, model, inspectedComponents, componentCount, componentLimit, referenceDocuments } = result;
  return <section className="sw-compare" aria-label="参数验收对照">
    <div className="sw-compare-summary">
      <Badge tone="success">通过 {counts.pass}</Badge>
      <Badge tone="danger">不符 {counts.fail + counts.unknown_component}</Badge>
      <Badge tone="warning">未读到 {counts.unreadable}</Badge>
      {counts.unclear > 0 && <Badge tone="neutral">无法判定 {counts.unclear}</Badge>}
    </div>
    <p className="sw-note">
      {model} · 期望值由 {modelUsed} 整理，实测值由 SolidWorks COM 读取
      {componentCount > 0 && ` · 已读 ${inspectedComponents}/${componentCount} 个零部件`}
      {componentCount > componentLimit && `（上限 ${componentLimit}）`}
    </p>
    <p className="sw-note">
      {referenceDocuments?.length
        ? `已读引用正文：${referenceDocuments.join("、")}`
        : "未读到任何引用文件正文，期望值仅来自对话与知识库。"}
    </p>
    {knowledge?.length > 0 && <p className="sw-note">
      资料库依据：{knowledge.map(hit => [({ standards: "规范库", design: "设计知识库" })[hit.kind], hit.name, hit.section].filter(Boolean).join(" · ")).join("；")}
    </p>}
    {rows.length === 0
      ? <p className="sw-note">对话、引用和知识库中没有找到明确指定的参数，因此没有可对照的条目。请先在对话中说明目标参数。</p>
      : <div className="sw-tables"><table className="sw-table sw-compare-table">
        <caption>参数对照 <small>共 {rows.length} 项</small></caption>
        <thead><tr>
          <th scope="col">零部件</th><th scope="col">参数</th>
          <th scope="col">期望（AI 整理）</th><th scope="col">实测（SolidWorks）</th>
          <th scope="col">判定</th><th scope="col">依据</th>
        </tr></thead>
        <tbody>{rows.map((row, index) => {
          const verdict = verdicts[row.verdict] ?? verdicts.unclear;
          return <tr key={index}>
            <th scope="row">{row.component || "整个模型"}</th>
            <td>{parameterLabel(row.parameter)}</td>
            <td>{value(row.expected, row.unit)}
              {row.applied_tolerance != null && <small className="sw-tolerance">±{row.applied_tolerance.toLocaleString("zh-CN", { maximumFractionDigits: 4 })}</small>}
            </td>
            <td>{value(row.actual, row.actual_unit)}</td>
            <td><Badge tone={verdict.tone}>{verdict.label}</Badge></td>
            <td className="sw-source">{row.source || "—"}</td>
          </tr>;
        })}</tbody>
      </table></div>}
  </section>;
}
