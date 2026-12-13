"use client";

import { useEffect } from "react";
import { statusLabels } from "./tool-call-card";

const kinds = { model: "模型", tool: "工具", mcp: "MCP", step: "阶段" };
const toolNames = {
  project_sources: "检索项目资料",
  read_template: "读取文档模板",
  connect: "连接 SolidWorks MCP",
  prepare: "准备任务文件",
  replace: "写入设计章节",
  apply: "修改图元",
  sketch: "绘制草图",
  extrude: "拉伸实体",
  save: "保存成果",
  validate: "校验成果",
  deliver: "发布成果",
  clarify_cad: "整理待确认事项",
  inspect_drawing: "检查来源图纸",
  create_drawing: "规划图纸生成",
  read_drawing_draft: "读取当前图纸草稿",
  patch_drawing_draft: "修订图纸草稿",
  modify_drawing: "规划图纸修改",
  revise_obround_slots: "规划圆头槽联动修改",
  revise_linked_holes: "规划孔位与剖视联动修改",
  search_standards: "查询工程规范",
  search_components: "搜索图块组件",
  save_drawing_unit: "保存默认图纸单位",
  acad_start: "连接 AutoCAD",
  drawing_new: "新建图纸",
  drawing_open: "打开图纸",
  drawing_save: "保存图纸",
  drawing_close: "关闭图纸",
  entity_find: "查找图元",
  entity_inspect: "读取图元属性",
  "wps_documents · open": "打开文档",
  "wps_documents · create": "新建文档",
  "wps_documents · save": "保存文档",
  "wps_documents · close": "关闭文档",
  "wps_documents · export_pdf": "导出 PDF 预览",
  "wps_writer_text · paragraphs": "读取文档正文",
  "wps_writer_text · insert": "写入文档标题",
  "wps_writer_tables · add": "写入核对表",
  "wps_writer_text · replace_matches": "替换文档文字",
};

export default function ChatActivity({ run, model, setRun, label }) {
  const id = run?.id;
  const running = run?.status === "running";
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
        // The chat request remains the source of truth for completion.
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 750);
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, running, run?.poll, setRun]);

  const events = run?.events || [];
  const actualModel = events.find(event => event.kind === "model")?.name;
  const active = events.findLast(event => event.kind !== "model" && event.status === "running");
  const revisions = events.filter(event => event.status === "rejected").length;
  const entries = [];
  for (const event of events) {
    const previous = entries.at(-1);
    if (event.status === "rejected" && previous?.status === "rejected" && previous.name === event.name && previous.detail === event.detail) {
      previous.count += 1;
    } else {
      entries.push({ ...event, count: 1 });
    }
  }
  return <details className="chat-activity">
    <summary>
      <span title={actualModel || model}>{label && actualModel ? `${label} · ${actualModel}` : actualModel || model}</span>
      {run && <small className={running ? "activity-running" : ""} aria-live="polite">
        {running && active ? toolNames[active.name] || active.name : statusLabels[run.status]}
      </small>}
      {revisions > 0 && <small>{revisions} 次草稿修订</small>}
    </summary>
    <section className="chat-activity-list" aria-label="本轮运行记录">
      {!events.length && <p>{running ? "正在连接，等待运行记录…" :
        run ? "本轮未收到工具记录。" : "发送消息后可查看本轮模型与工具调用。"}</p>}
      {entries.length > 0 && <ol>{entries.map(event => <li className={event.kind === "mcp" ? "activity-mcp" : undefined} key={event.id}>
        <small>{kinds[event.kind]}</small>
        <span title={event.name}>{toolNames[event.name] || event.name}</span>
        <small>{statusLabels[event.status]}{event.count > 1 ? ` · ${event.count} 次` : event.endedAt != null && ` · ${((event.endedAt - event.startedAt) / 1000).toFixed(1)} 秒`}</small>
        {event.detail && <p className="activity-detail">{event.detail}</p>}
      </li>)}</ol>}
    </section>
  </details>;
}

export async function fetchChatActivity(id, signal) {
  const response = await fetch(`/api/chat?activity=${encodeURIComponent(id)}`, { cache: "no-store", signal });
  if (response.ok) return (await response.json()).events;
}
