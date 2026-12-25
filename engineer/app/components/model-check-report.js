"use client";

import { useState } from "react";
import Badge from "./ui/badge";

const capabilities = { part: "零件", assembly: "装配", motion: "运动", manual: "人工判断" };
const states = {
  passed: ["一致", "success"], failed: ["不一致", "danger"],
  missing: ["待确认", "warning"], unsupported: ["超出检查范围", "neutral"],
};

export function checkSummary(report) {
  if (!report) return null;
  if (report.status === "running") return "模型校核中";
  if (report.status === "stopped") return "校核已停止";
  if (report.status === "failed") return "校核未完成";
  return Object.entries(states).filter(([key]) => report.counts?.[key])
    .map(([key, [label]]) => label + " " + report.counts[key]).join(" · ") || "未提取到明确规格";
}

function reading({ actual, unit }) {
  if (actual == null) return "暂无读数";
  const values = Array.isArray(actual) ? actual : [actual];
  const text = values.map(n => typeof n === "number" ? Number(n.toPrecision(9)) : String(n)).join("、");
  return text + (unit === "count" ? " 个" : unit === "deg" ? "°" : unit ? " " + unit : "");
}

function Verdict({ state }) {
  const [label, tone] = states[state] ?? states.missing;
  return <Badge tone={tone}>{label}</Badge>;
}

export default function ModelCheckReport({ report }) {
  const [filter, setFilter] = useState("");
  const rows = report.rows ?? [];
  if (!rows.length) return <div className="model-check-report" role="status">
    <strong>{checkSummary(report)}</strong>
    <p>{report.detail || (report.status === "completed" ? "请在对话中指定目标参数或引用需求文件。" : "模型已交付，可直接预览或下载。")}</p>
  </div>;
  return <div className="model-check-report" aria-label="模型校核报告">
    <div className="task-report-counts" aria-label="按结论筛选">
      {Object.entries(states).map(([key, [label]]) => <button key={key} type="button"
        disabled={!report.counts[key]} aria-pressed={filter === key} onClick={() => setFilter(filter === key ? "" : key)}>
        {label} <b>{report.counts[key]}</b>
      </button>)}
    </div>
    {report.conditions?.length > 0 && <p>比较依据　{report.conditions.map(c => c.specification).join(" · ")}</p>}
    {Object.entries(capabilities).map(([key, title]) => {
      const group = rows.filter(r => r.capability === key && (!filter || filter === r.status));
      return group.length > 0 && <section key={key}>
        <h4>{title} <small>{group.length} 项</small></h4>
        {group.map(row => <details key={row.id}>
          <summary><strong>{[row.target, row.parameter].filter(Boolean).join(" · ")}</strong>
            <span>{row.specification}</span><Verdict state={row.status} /></summary>
          <div className="model-check-detail">
            {row.checks?.map((item, i) => <div key={i}>
              <span>{item.parameter}　{item.specification}</span>
              <span>实测 {reading(item)}</span><Verdict state={item.status} />
              <small>{[item.document, item.measurement, item.detail].filter(Boolean).join(" · ")}</small>
            </div>)}
            {row.detail && <p>{row.detail}</p>}
            {row.source && <small>来源　{row.source}</small>}
          </div>
        </details>)}
      </section>;
    })}
  </div>;
}
