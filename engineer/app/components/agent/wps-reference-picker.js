"use client";

import { useEffect, useState } from "react";

export default function WpsReferencePicker({ wpsTemplate, addReference, tasks, threadId, references, removeReference, disabled }) {
  const [templates, setTemplates] = useState([]);
  const [error, setError] = useState(false);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open && !wpsTemplate) return;
    const controller = new AbortController();
    fetch("/api/wps-library", { signal: controller.signal, cache: "no-store" })
      .then(async response => {
        if (!response.ok) throw new Error();
        const data = await response.json();
        setTemplates(data.templates);
        setError(false);
      }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [open, wpsTemplate]);
  const selected = references.find(ref => ["template", "ignore"].includes(ref.wpsRole));
  const current = selected ? (selected.wpsRole === "ignore" ? null : selected.wpsId) : wpsTemplate;
  const title = templates.find(item => item.id === current)?.title;
  const sources = references.filter(ref => ref.wpsRole === "task");
  const choices = tasks.filter(task => task.thread === threadId &&
    ["create", "modify", "solidworks", "solidworks_mcp", "wps"].includes(task.kind) &&
    ["completed", "failed"].includes(task.status) && !sources.some(ref => ref.wpsId === task.id));
  const base = references.find(ref => ref.wpsRole === "base");
  const drafts = tasks.filter(task => task.thread === threadId && task.kind === "wps" && task.status === "completed");
  function add(wpsRole, wpsId, label) {
    addReference({ kind: "document", wpsRole, wpsId, label });
  }
  return <details onToggle={event => setOpen(event.currentTarget.open)} style={{fontSize: 12, padding: "3px 8px"}}>
    <summary style={{cursor: "pointer"}}>WPS 文档引用{current ? " · " + (title || "已指定模板") : ""}</summary>
    <div style={{display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6}}>
      <select aria-label="本次 WPS 模板" disabled={disabled} style={{maxWidth: "100%"}}
        value={selected?.wpsId || ""} onChange={event => {
          if (selected) removeReference(selected);
          const id = event.target.value;
          if (id) add(id === "ignore" ? "ignore" : "template", id, event.target.selectedOptions[0].text);
        }}>
        <option value="">{wpsTemplate ? "沿用对话模板" : "按需求匹配模板"}</option>
        {wpsTemplate && <option value="ignore">本次忽略对话模板</option>}
        {templates.map(item => <option value={item.id} key={item.id}>模板 · {item.title} · {item.id.slice(0, 8)}</option>)}
      </select>
      {drafts.length > 0 && <select aria-label="修改底稿" style={{maxWidth: "100%"}} disabled={disabled}
        value={base?.wpsId || ""} onChange={event => {
          if (base) removeReference(base);
          if (event.target.value) add("base", event.target.value, event.target.selectedOptions[0].text);
        }}>
        <option value="">指定修改底稿</option>
        {drafts.map(task => <option key={task.id} value={task.id}>底稿 · {task.result?.filename || task.plan?.outputTitle} · {task.id.slice(0, 8)}</option>)}
      </select>}
      <select aria-label="引用工程任务" style={{maxWidth: "100%"}} disabled={disabled || !choices.length || sources.length >= 8}
        value="" onChange={event => add("task", event.target.value, event.target.selectedOptions[0].text)}>
        <option value="">{choices.length ? "引用任务或验收记录" : "暂无可引用任务"}</option>
        {choices.map(task => <option key={task.id} value={task.id}>
          {task.plan?.outputTitle || task.result?.filename || task.kind} · R{task.revision} · {task.id.slice(0, 8)}
        </option>)}
      </select>
      {error && <span role="alert">模板库读取失败，请重新展开重试</span>}
    </div>
  </details>;
}
