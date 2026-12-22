"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import EngineeringPanel from "../components/engineering-panel";
import ToolCallList, { fetchChatActivity } from "../components/tool-call-card";
import OpenOutput from "../lib/open-output";
import Badge from "../components/ui/badge";
import Button from "../components/ui/button";
import EmptyState from "../components/ui/empty-state";
import Icon from "../components/ui-icon";
import { openTaskReview } from "../components/task-timeline";
import type { TemplateThread } from "./page";

type Template = { id: string; title: string; size?: number };
type Task = { id: string; title?: string; windowsPath: string; status: string; download?: string;
  engineeringTask?: { id: string }; verified?: boolean; savedPath?: string; saveError?: string;
  outputReceipt?: string; previewUrl?: string };
type Library = { templates: Template[]; generationAvailable: boolean };

async function request(body?: FormData | Record<string, string>) {
  const response = await fetch("/api/wps-library", body instanceof FormData ? { method: "POST", body } :
    body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "WPS 模板操作失败。");
  return data;
}

export default function WpsTemplates({ thread, bind }: { thread: TemplateThread | null; bind: (id: string) => void }) {
  const [library, setLibrary] = useState<Library | null>(null);
  const [reload, setReload] = useState(0);
  const [query, setQuery] = useState("");
  const [instruction, setInstruction] = useState("");
  const [task, setTask] = useState<Task | null>(null);
  const [activity, setActivity] = useState<{ id: string; status: string; events: unknown[]; poll: boolean } | null>(null);
  const [busy, setBusy] = useState<"upload" | "generate" | "complete" | null>(null);
  const [loadError, setLoadError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const uploadForm = useRef<HTMLDetailsElement>(null);
  const taskSection = useRef<HTMLElement>(null);
  const selected = thread?.wpsTemplate || "";
  const bound = library?.templates.find(item => item.id === selected);
  const term = query.trim().toLocaleLowerCase();
  const templates = library?.templates.filter(item => item.title.toLocaleLowerCase().includes(term)) ?? [];

  useEffect(() => {
    let active = true;
    request().then(data => { if (active) setLibrary(data); })
      .catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [reload]);

  async function run(action: NonNullable<typeof busy>, operation: () => Promise<void>) {
    setBusy(action);
    setError("");
    setFeedback("");
    try { await operation(); }
    catch (error) { setError((error as Error).message); }
    finally { setBusy(null); }
  }

  function choose(item: Template) {
    setError("");
    setFeedback("");
    try {
      bind(item.id);
      setFeedback(`已为「${thread?.title}」绑定 ${item.title}`);
    } catch (error) { setError((error as Error).message); }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run("upload", async () => {
      const item: Template = await request(data);
      form.reset();
      setLibrary(previous => previous && { ...previous, templates: [item, ...previous.templates] });
      setQuery("");
      try { bind(item.id); }
      catch (error) { throw new Error(`「${item.title}」已上传到模板库。${(error as Error).message}`); }
      if (uploadForm.current) {
        uploadForm.current.open = false;
        uploadForm.current.querySelector("summary")?.focus();
      }
      setFeedback(`已为「${thread?.title}」绑定 ${item.title}`);
    });
  }

  function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!thread || !bound || !library || !instruction.trim()) return;
    void run("generate", async () => {
      const id = crypto.randomUUID();
      if (library.generationAvailable) {
        await fetch("/api/chat", { cache: "no-store" });
        setActivity({ id, status: "running", events: [], poll: true });
      }
      try {
        const result = await request({
          action: library.generationAvailable ? "generate" : "create", activityId: id,
          templateId: bound.id, instruction, modelProfile: thread.modelProfile, threadId: thread.id,
          ...(thread.binding?.id && { workspaceId: thread.binding.id }),
          ...(thread.projectBinding?.id && { projectId: thread.projectBinding.id }),
          ...(thread.projectDescription && { projectDescription: thread.projectDescription }),
        });
        setTask({ ...result, title: result.title || bound.title });
        setActivity(null);
      } catch (error) {
        if (library.generationAvailable) {
          const events = await fetchChatActivity(id, AbortSignal.timeout(2000)).catch(() => undefined);
          setActivity(current => current?.id === id ? { ...current, status: "failed", events: events ?? current.events } : current);
        }
        throw error;
      }
    });
  }

  return <section className="template-category" aria-label="WPS 文档模板">
    <div className="template-binding">
      <Icon name="file" />
      <div data-tutorial-target="wps-template-current"><span>本对话 WPS 模板</span><strong>{!thread ? "请先打开对话" : bound?.title || (selected ? "已绑定模板" : "尚未绑定")}</strong></div>
      {selected && library && !bound && <Badge tone="warning">模板缺失</Badge>}
    </div>
    <div className="template-catalog-layout">
      <section className="resource-surface">
        <div className="resource-section-head">
          <h2>文档模板</h2>
          <Button size="sm" icon="plus" disabled={!thread || !library || Boolean(busy)} onClick={() => {
            if (uploadForm.current) uploadForm.current.open = true;
            uploadForm.current?.querySelector("input")?.focus();
          }}>上传模板</Button>
        </div>
        <div className="template-search">
          <Icon name="search" />
          <input type="search" aria-label="搜索 WPS 模板" data-tutorial-target="template-search"
            placeholder="按模板名称搜索" value={query} onChange={event => setQuery(event.target.value)} />
          {library && <span>{templates.length} 个文件</span>}
        </div>
        {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
          onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
        {!library && !loadError && <p role="status" className="resource-muted">正在读取模板…</p>}
        <ul className="resource-file-list">{templates.map(item => <li key={item.id} className="template-wps-file" data-tutorial-target="template-option">
          <span className="resource-file-icon"><Icon name="file" /></span>
          <span className="resource-file-title"><strong>{item.title}</strong><small>DOCX{item.size != null ? ` · ${(item.size / 1024).toFixed(1)} KB` : ""}</small></span>
          {selected === item.id ? <Badge tone="brand">当前绑定</Badge> : <Button size="sm" data-tutorial-target="template-bind" aria-label={`绑定 ${item.title}`}
            disabled={!thread || Boolean(busy)} onClick={() => choose(item)}>绑定</Button>}
        </li>)}</ul>
        {library && !templates.length && <EmptyState icon="file" title={term ? "没有匹配的模板" : "还没有上传 WPS 模板"}
          action={term && <Button size="sm" onClick={() => setQuery("")}>清除筛选</Button>} />}
        {thread && <details ref={uploadForm} className="template-upload resource-disclosure">
          <summary>上传 DOCX 并{selected ? "替换绑定" : "绑定"}</summary>
          <form className="resource-form" onSubmit={upload}>
            <p className="resource-muted">上传后将{selected ? "替换" : "设置"}「{thread.title}」的模板绑定。</p>
            <label>模板名称 <input name="title" maxLength={100} placeholder="留空使用文件名" disabled={Boolean(busy)} /></label>
            <label>Word 模板 <input type="file" name="file" accept=".docx" required disabled={Boolean(busy)} /></label>
            <small>DOCX 最大 12 MB。</small>
            <Button type="submit" variant="primary" icon="plus" disabled={!library || Boolean(busy)}>
              {busy === "upload" ? "上传中…" : selected ? "上传并替换此对话模板" : "上传并绑定此对话"}
            </Button>
          </form>
        </details>}
      </section>
      <section className="resource-surface template-detail">
        <div className="resource-sticky-content">
          <div className="resource-section-head">
            <h2 data-tutorial-target="wps-create-heading">{library && !library.generationAvailable ? "创建文档副本" : "创建生成任务"}</h2>
          </div>
          {activity && <ToolCallList run={activity} model="规划文档" label="规划文档" setRun={setActivity} />}
          <dl className="resource-facts">
            <div><dt>使用模板</dt><dd>{bound?.title || "请先绑定模板"}</dd></div>
            {thread?.binding?.path && <div><dt>保存位置</dt><dd>{thread.binding.path}</dd></div>}
          </dl>
          <form className="resource-form" onSubmit={generate}>
            <label>任务说明<textarea rows={4} maxLength={6000} value={instruction} required data-tutorial-target="wps-instructions"
              disabled={!bound || Boolean(busy)} placeholder="例如，把标题改为设备验收记录，保留正文。"
              onChange={event => setInstruction(event.target.value)} /></label>
            {library && <p className="resource-muted">{library.generationAvailable
              ? "智能体会先拟定任务单，经确认后生成独立文档。"
              : "创建独立副本后，可在 WPS 中编辑并保存。"}</p>}
            <Button type="submit" variant="primary" icon="task" data-tutorial-target="wps-create"
              disabled={!bound || !thread || !instruction.trim() || Boolean(busy)}>
              {busy === "generate" ? "正在创建…" : library && !library.generationAvailable ? "创建文档副本" : "创建任务单"}
            </Button>
          </form>
          {task && <div className="template-wps-result">
            <strong role="status">{task.status === "completed" ? "任务已完成" : task.engineeringTask ? "任务单已保存" : "副本已就绪"}</strong>
            {task.title && <p className="resource-muted">使用模板 {task.title}</p>}
            {task.engineeringTask && thread && <Button size="sm" icon="task" data-tutorial-target="wps-review" onClick={() => {
              taskSection.current?.scrollIntoView({ block: "start" });
              openTaskReview(task.engineeringTask, thread.id);
            }}>核对任务单</Button>}
            {task.verified && <p>WPS 工作流校验通过</p>}
            {task.previewUrl && <iframe className="word-preview" src={task.previewUrl} title="Word 成品预览" data-tutorial-target="wps-preview" />}
            {task.verified && !task.previewUrl && <p>可下载 Word 成品查看。</p>}
            {task.savedPath && <p>已保存到 <code>{task.savedPath}</code></p>}
            <OpenOutput receipt={task.outputReceipt} />
            {task.saveError && <p role="status">{task.saveError}</p>}
            {task.download && <a href={task.download} data-tutorial-target="wps-download">下载 Word 成品</a>}
            {!task.engineeringTask && !task.download && <>
              <p>请在 WPS 中打开并保存 <code>{task.windowsPath}</code></p>
              <Button disabled={Boolean(busy)} data-tutorial-target="wps-complete" onClick={() => void run("complete", async () =>
                setTask(await request({ action: "complete", taskId: task.id })))}>WPS 保存后，标记完成</Button>
            </>}
          </div>}
        </div>
      </section>
    </div>
    {feedback && <p className="resource-feedback success" role="status">{feedback}</p>}
    {error && <p className="resource-feedback error" role="alert">{error}</p>}
    {thread && <section ref={taskSection} className="resource-surface wps-engineering">
      <EngineeringPanel threadId={thread.id} kind="wps" refreshKey={task?.id} />
    </section>}
  </section>;
}
