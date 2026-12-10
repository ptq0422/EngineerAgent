"use client";

import { useEffect, useState } from "react";
import Icon from "./ui-icon";

export const statusLabels = { running: "进行中", done: "已完成", rejected: "草稿待修订", failed: "失败", stopped: "已停止" };
const kindLabels = { model: "模型", tool: "工具", mcp: "MCP" };

export const toolNames = {
  clarify_cad: "整理待确认事项",
  inspect_drawing: "检查来源图纸",
  read_design_dwg: "只读核对设计图纸",
  create_wps_document: "规划 WPS 文档",
  create_document_report: "规划 Word 核对表",
  create_drawing: "规划图纸生成",
  modify_drawing: "规划图纸修改",
  search_standards: "查询工程规范",
  search_components: "搜索图块组件",
  save_drawing_unit: "保存默认图纸单位",
  acad_start: "连接 AutoCAD",
  drawing_new: "新建图纸",
  drawing_open: "打开图纸",
  drawing_save: "保存图纸",
  open_output: "在桌面软件中打开成果",
  open_model: "打开 SolidWorks 模型",
  drawing_close: "关闭图纸",
  entity_find: "查找图元",
  entity_inspect: "读取图元属性",
  "wps_documents · open": "打开文档",
  "wps_documents · create": "新建 Word 文档",
  "wps_writer_text · insert": "写入文档正文",
  "wps_writer_text · format": "设置文档格式",
  "wps_documents · save": "保存文档",
  "wps_documents · close": "关闭文档",
  "wps_documents · export_pdf": "导出 PDF 预览",
  "wps_writer_text · paragraphs": "读取文档正文",
  "wps_writer_text · replace_matches": "替换文档文字",
};

const kindIcons = { model: "spark", tool: "task", mcp: "block" };

export function toolLabel(event) {
  return toolNames[event?.name] || event?.name || "调用";
}

// 单条工具/模型调用。耗时只在有结束时间时显示，避免把进行中的调用写成 0 秒。
export function ToolCallCard({ event }) {
  const duration = event.endedAt != null && event.startedAt != null
    ? ((event.endedAt - event.startedAt) / 1000).toFixed(1) : null;
  return <li className={`tool-call tool-call--${event.status}`}>
    <span className="tool-call-icon" aria-hidden="true"><Icon name={kindIcons[event.kind] || "task"} /></span>
    <span className="tool-call-name" title={event.name}>{toolLabel(event)}</span>
    <span className="tool-call-meta">
      <small>{kindLabels[event.kind] || event.kind}</small>
      <small className={event.status === "running" ? "tool-call-running" : undefined}>
        {event.status === "running" && <span className="progress-spinner" aria-hidden="true" />}
        {statusLabels[event.status] || event.status}
        {duration && ` · ${duration}s`}
      </small>
    </span>
    {event.detail && <p className="activity-detail">{event.detail}</p>}
  </li>;
}

export async function fetchChatActivity(id, signal) {
  const response = await fetch(`/api/chat?activity=${encodeURIComponent(id)}`, { cache: "no-store", signal });
  if (response.ok) return (await response.json()).events;
}

// 一轮运行的工具调用记录。运行中自动展开并轮询，结束后收起为一行摘要。
export default function ToolCallList({ run, model, setRun, label }) {
  const id = run?.id;
  const running = run?.status === "running";
  const [open, setOpen] = useState(false);

  useEffect(() => { if (running) setOpen(true); }, [running]);
  useEffect(() => {
    if (!id || !running || !run.poll) return;
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const events = await fetchChatActivity(id, controller.signal);
        if (events?.length && !controller.signal.aborted) {
          setRun(current => current?.id === id && current.status === "running" ? { ...current, events } : current);
        }
      } catch {
        // 聊天请求仍是完成状态的唯一来源。
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 750);
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, running, run?.poll, setRun]);

  const events = run?.events ?? [];
  if (run?.status === "done" && events.length === 0) return null;
  const actualModel = events.find(event => event.kind === "model")?.name;
  const active = events.findLast(event => event.kind !== "model" && event.status === "running");
  const summary = running && active ? toolLabel(active) : statusLabels[run?.status] || "";

  return <details className="tool-calls" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <Icon name="task" />
      <span className="tool-calls-title" title={actualModel || model}>
        {label && actualModel ? `${label} · ${actualModel}` : actualModel || model || "运行记录"}
      </span>
      {run && <small className={running ? "activity-running" : ""} aria-live="polite">{summary}</small>}
      <span className="tool-calls-count">{events.length}</span>
    </summary>
    {!events.length
      ? <p className="tool-calls-empty">{running ? "正在连接，等待运行记录…" : run ? "本轮未收到工具记录。" : "发送消息后可查看本轮模型与工具调用。"}</p>
      : <ol className="tool-call-list">{events.map(event => <ToolCallCard key={event.id} event={event} />)}</ol>}
  </details>;
}
