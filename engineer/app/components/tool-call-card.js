"use client";

import { useEffect, useState } from "react";
import Icon from "./ui-icon";

export const statusLabels = { rejected: "草稿待修订", running: "进行中", done: "已完成", failed: "失败", stopped: "已停止", skipped: "已跳过" };
const kindLabels = { model: "模型", tool: "工具", mcp: "MCP", step: "阶段" };

export const toolNames = {
  prepare_continuation: "核对续建所用的已保存模型",
  read_continuation_evidence: "读取建模记录和失败原因",
  load_continuation_tools: "读取 SolidWorks 续建工具目录",
  retry_continuation_model: "等待后重试模型",
  retry_model: "等待重试模型",
  clarify_cad: "整理待确认事项",
  inspect_drawing: "检查来源图纸",
  read_design_dwg: "只读核对设计图纸",
  create_wps_document: "规划 WPS 文档",
  create_document_report: "规划 Word 核对表",
  create_drawing: "规划图纸生成",
  search_online: "联网搜索",
  read_web_document: "读取网页正文",
  archive_web_document: "读取并保存网页正文",
  inspect_web_images: "识读联网来源图片",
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
  open_models: "批量打开 SolidWorks 模型",
  insert_components: "批量插入装配组件",
  _final_model_check: "测量最终模型",
  _open_checkpoint: "准备上一阶段模型副本",
  _verify_checkpoint: "重新打开并验证阶段成果",
  _verify_rebuild: "核对 SolidWorks 特征重建状态",
  _save_progress: "保存当前建模进度",
  _deliver_partial: "交付已保存的部分模型",
  _restore_progress: "从中途保存点恢复模型",
  _recover_connection: "连接中断后从保存点续跑",
  _resolve_face_point: "核对坐标指定的目标面",
  _verify_body_targets: "核对目标实体与保护范围",
  _verify_body_changes: "验收目标及非目标实体",
  _restore_saved_document: "按路径恢复已保存文档的焦点",
  _discard_unverified_model: "任务失败后清理工作副本",
  _repair_operation: "分析调用错误并修复参数",
  _verify_repair_geometry: "从保存点核对修复目标",
  submit_repair: "校验修复建议",
  _agent_repair_attempt: "诊断并修订失败节点",
  read_repair_context: "读取建模修复上下文",
  read_solidworks_logs: "读取 MCP 与 COM 日志",
  submit_node_repair: "整批校验节点修订",
  cannot_repair: "记录无法继续的原因",
  inspect_solidworks_stage: "检查上一阶段模型",
  inspect_solidworks_stages: "批量检查已保存模型",
  find_solidworks_tools: "核对 SolidWorks 工具参数",
  search_workspace_files: "检索工作区文件",
  inspect_workspace_images: "识读工作区图片",
  manage_workspace_files: "管理工作区文件",
  plan_solidworks_operations: "整理建模任务单",
  submit_solidworks_unit: "提交独立建模任务单",
  revise_solidworks_operations: "修订建模节点",
  list_features: "读取模型特征树",
  list_bodies: "读取逐实体包络",
  list_model_dimensions: "读取模型尺寸",
  reconnect: "重新连接 SolidWorks",
  repair_plane: "核对并修复草图基准面",
  save_file: "保存模型",
  deliver: "发布成果",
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
      <small title={event.detail} className={event.status === "running" ? "tool-call-running" : undefined}>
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

export function isPlanning(run) {
  return Boolean(run?.requirementsPreview || run?.planning);
}

export default function ToolCallList({ run, model, setRun, label, progress = false, children = null }) {
  const id = run?.id;
  const activityId = run?.activityId ?? id;
  const running = run?.status === "running";
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!running || !progress) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [id, running, progress]);
  useEffect(() => {
    if (!activityId || !running || !run.poll || !setRun) return;
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const events = await fetchChatActivity(activityId, controller.signal);
        if (events?.length && !controller.signal.aborted) {
          setRun(current => current?.id === id && (current.activityId ?? id) === activityId &&
            current.status === "running" && current.poll ? { ...current, events } : current);
        }
      } catch {
        // 聊天请求仍是完成状态的唯一来源。
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 750);
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, activityId, running, run?.poll, setRun]);

  const events = run?.events ?? [];
  const planning = isPlanning(run);
  if (!planning && run?.status === "done" && events.length === 0) return null;
  const actualModel = events.find(event => event.kind === "model")?.name;
  const active = events.findLast(event => event.kind !== "model" && event.status === "running");
  const modelRunning = events.some(event => event.kind === "model" && event.status === "running");
  const summary = running ? active?.name === "retry_model" ? active.detail
    : active ? toolLabel(active) : modelRunning ? "模型正在处理请求" : run?.phase || "等待下一步进度"
    : statusLabels[run?.status] || "";
  const elapsed = progress && run?.startedAt ? Math.max(0, Math.floor((now - run.startedAt) / 1000)) : null;
  const modelName = actualModel || model;
  const title = [planning ? "任务规划" : label, modelName].filter((value, index, all) => value && all.indexOf(value) === index).join(" · ");

  return <details className={progress ? "tool-calls tool-calls-progress" : "tool-calls"}
    data-state={run?.status} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      {running ? <span className="progress-spinner" aria-hidden="true" /> : <Icon name="history" />}
      <span className="tool-calls-title" title={title || summary} aria-live={running ? "polite" : undefined}>
        {running ? planning ? "正在思考" : summary : title || "运行记录"}
      </span>
      {!running && run && <small>{summary}</small>}
      {elapsed !== null ? <span className="tool-calls-count" aria-label="已用时间">{elapsed} 秒</span>
        : <span className="tool-calls-count">{events.length} 条</span>}
      <span className="tool-calls-chevron" aria-hidden="true"><Icon name="chevron" /></span>
      {running && progress && <span className="design-track indeterminate activity-progress" role="progressbar" aria-label={summary}>
        <span />
      </span>}
    </summary>
    {running && modelName && <p className="tool-call-model">{modelName}</p>}
    {run?.planning && <p className="tool-call-model">任务范围 · {run.planning}</p>}
    {running && planning && <p className="tool-call-model" role="status">{active ? summary : "正在生成任务单…"}</p>}
    {!events.length && !planning
      ? <p className="tool-calls-empty">{running ? summary + "，有新进度时会自动更新。" : "本轮未收到工具记录。"}</p>
      : <ul className="tool-call-list" aria-label="执行记录">{events.map(event => <ToolCallCard key={event.id} event={event} />)}</ul>}
    {children}
  </details>;
}
