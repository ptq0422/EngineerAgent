// Export a self-contained report without embedding user-supplied markup or scripts.
const escape = text => String(text ?? "—").replace(/[&<>"']/g, ch =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);

const fmt = value => Array.isArray(value) ? value.map(fmt).join(" / ") :
  typeof value === "number" ? String(+value.toFixed(6)) : value ?? "—";

const status = state => ({ passed: "通过", failed: "未通过", missing: "待复核", criteria: "验收条件" })[state] ?? "待复核";

function table(headers, rows) {
  const line = (row, tag) => "<tr>" + row.map(value => "<" + tag + ">" + escape(fmt(value)) + "</" + tag + ">").join("") + "</tr>";
  return "<table><thead>" + line(headers, "th") + "</thead><tbody>" + rows.map(row => line(row, "td")).join("") + "</tbody></table>";
}

export function motionReport(task, studies) {
  const parts = [`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>SolidWorks 运动验收报告</title>
<style>body{margin:3% auto;max-width:1100px;padding:16px;color:#183440;font:14px/1.6 system-ui,sans-serif}
h1,h2{line-height:1.3}h2{border-top:2px solid #168688;padding-top:16px;margin-top:32px}
p,td{overflow-wrap:anywhere}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{border:1px solid #dbe4ea;text-align:left;padding:6px}th{background:#eef5f7}
tr{break-inside:avoid}small{color:#456477}@media print{body{font-size:10px}}</style>
<body><small>SolidWorks · 机构运动验收</small><h1>${escape(task.plan.outputTitle)}</h1>
<p>任务 ${escape(task.id)} · 长度 mm · 角度 °</p>
<p>检查范围为原生装配求解后的离散姿态。相邻采样点之间未做连续碰撞判定。本报告不包含载荷、应力或动力学结论。</p>`];
  for (const run of studies) {
    parts.push(`<h2>${escape(run.name)} · ${status(run.status)}</h2>
<p>驱动件 ${escape(run.driver)} · 固定参考 ${escape(run.reference)} · ${escape(run.axis)} 轴 · ${escape(run.start)} ～ ${escape(run.end)} ${escape(run.unit)} · 到位 ${run.frames.filter(f => f.reached).length} / ${run.total} · 已采样 ${run.frames.length}</p>
<p>最近表面距离取 ${escape(run.clearancePair?.join(" 与 "))}。传动项记录从动件转角或相对位移。</p>
<p>总装 SHA-256 · ${escape(run.snapshot)}</p>`);
    if (run.error || run.detail) parts.push("<p>" + escape(run.error || run.detail) + "</p>");
    parts.push(table(["姿态", "目标", "实测", "到位", "限位配合读数", "外包 X / Y / Z", "最近距离", "干涉数", "随动读数"],
      run.frames.map(f => [f.index, f.target, f.actual, f.reached ? "是" : "否", f.drive?.limit?.value, f.box?.size,
        f.clearance?.distance_mm, f.interferences, f.transmission ? fmt(f.transmission.actual) + " " + f.transmission.unit : null])));
    if (run.mates?.length) parts.push("<h3>原生配合</h3>", table(["名称", "配合类型", "组件", "下限", "上限", "抑制"],
      run.mates.map(m => [m.name, m.type || m.error, m.components, m.minimum, m.maximum,
        m.suppressed == null ? null : m.suppressed ? "是" : "否"])));
    if (run.instances?.length) parts.push("<h3>组件版本</h3>", table(["实例", "配置", "SHA-256"],
      run.instances.map(i => [i.name, i.configuration, run.geometry?.[i.part]?.snapshot])));
  }
  parts.push("<h2>参数判定与取证依据</h2>", table(["编号", "要求", "规格", "实测", "判定", "取证或待复核原因"],
    task.result.requirementAcceptance.map(row => [row.id, row.parameter, row.specification,
      fmt(row.actual) + " " + (row.unit || ""), status(row.status), row.detail || row.measurement])),
    "</body></html>");
  return parts.join("\n");
}
