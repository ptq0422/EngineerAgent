"use client";
import { useEffect, useState, type FormEvent } from "react";
import { engineering } from "../engineering-client";
import EngineeringPanel from "../engineering-panel";
import ChatActivity, { fetchChatActivity } from "../chat-activity";
import OpenOutput from "../open-output";
import { conversationScope, conversationsKey } from "../local-workspace";

type Template = { id: string; title: string };
type Task = { id: string; windowsPath: string; containerPath: string; status: string; download?: string;
  engineeringTask?: { id: string }; verified?: boolean; savedPath?: string; saveError?: string; outputReceipt?: string; previewUrl?: string };

async function request(body?: FormData | Record<string, string>) {
  const response = await fetch("/api/wps-library", body instanceof FormData ? { method: "POST", body } :
    body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

export default function Page() {
  const [category, setCategory] = useState<"cad" | "wps">("cad");
  const [cadFiles, setCadFiles] = useState<string[]>([]);
  const [cadTemplate, setCadTemplate] = useState("");
  const [threadId, setThreadId] = useState("");
  const [threadTitle, setThreadTitle] = useState("");
  const [modelProfile, setModelProfile] = useState("");
  const [templates, setTemplates] = useState<Template[]>([]);
  const [generationAvailable, setGenerationAvailable] = useState(false);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState("");
  const [instruction, setInstruction] = useState("");
  const [task, setTask] = useState<Task | null>(null);
  const [activity, setActivity] = useState<{
    id: string; status: string; events: unknown[]; poll: boolean;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [scope, setScope] = useState<{ path?: string; id?: string; projectId?: string; projectName?: string; description?: string } | null>(null);
  useEffect(() => {
    try {
      const current = conversationScope(JSON.parse(localStorage.getItem(conversationsKey) ?? "null"));
      if (!current.thread) throw new Error("请先在工作台创建对话。");
      setThreadId(current.thread.id);
      setThreadTitle(current.thread.title || current.thread.name);
      setSelected(current.thread.wpsTemplate || "");
      setCadTemplate(current.thread.cadTemplate || "");
      setModelProfile(localStorage.getItem("engineering-chat:last-connection") || "agent");
      setScope({ ...current.binding, projectId: current.project?.binding?.id, projectName: current.project?.name,
        description: current.project?.description });
    } catch { setScope({}); }
    engineering("?kind=cad-templates").then(data => setCadFiles(data.files)).catch(e => setError(e.message));
    request().then(data => {
    setTemplates(data.templates);
    setGenerationAvailable(data.generationAvailable);
  }).catch(e => setError(e.message)); }, []);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  function bindTemplate(id: string, field: "cadTemplate" | "wpsTemplate" = "wpsTemplate") {
    const state = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
    if (!threadId || !state?.list?.some((item: { id: string }) => item.id === threadId)) throw new Error("原对话已删除，请返回工作台。");
    state.list = state.list.map((item: { id: string }) => item.id === threadId ? { ...item, [field]: id } : item);
    localStorage.setItem(conversationsKey, JSON.stringify(state));
    if (field === "cadTemplate") setCadTemplate(id);
    else setSelected(id);
  }
  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      const item = await request(data);
      setTemplates(list => [item, ...list]);
      bindTemplate(item.id);
      form.reset();
    });
  }
  return <>
    <header className="top"><a href="/">返回工作台</a><h1>模板库</h1><a href="/library">知识库</a><a href="/settings">⚙ 设置</a></header>
    <nav className="template-tabs" aria-label="模板分类">
      <button aria-pressed={category === "cad"} disabled={busy} onClick={() => setCategory("cad")}>▧ AutoCAD 图纸</button>
      <button aria-pressed={category === "wps"} disabled={busy} onClick={() => setCategory("wps")}>▤ WPS 文档</button>
    </nav>
    {category === "cad" ? <div className="simple-library"><section>
      <h2>AutoCAD 图纸模板</h2>
      <p>当前对话：{threadTitle || "请先打开一个对话"}。新建图纸时会在所选模板上绘制。</p>
      <form className="library-toolbar" onSubmit={event => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form); data.set("kind", "cad-templates");
        void run(async () => {
          const result = await engineering("", data);
          setCadFiles((await engineering("?kind=cad-templates")).files);
          if (threadId) bindTemplate(result.name, "cadTemplate");
          form.reset();
        });
      }}>
        <label>选择 DWG 或 DWT <input type="file" name="file" accept=".dwg,.dwt" required /></label>
        <button className="primary" disabled={busy}>↑ 上传模板</button>
      </form>
      <label>本对话模板 <select value={cadTemplate} disabled={!threadId || busy} onChange={event => {
        const name = event.target.value;
        void run(async () => bindTemplate(name, "cadTemplate"));
      }}>
        <option value="">AutoCAD 默认空白图纸</option>
        {cadTemplate && !cadFiles.includes(cadTemplate) && <option value={cadTemplate}>{cadTemplate}（原件缺失）</option>}
        {cadFiles.map(file => <option key={file} value={file}>{file}</option>)}
      </select></label>
      <ul className="library-files">{cadFiles.map(file => <li key={file}>
        <a href={"/api/engineering?" + new URLSearchParams({ kind: "cad-templates", name: file })}>▤ {file}</a>
      </li>)}</ul>
      {error && <p role="alert">{error}</p>}
    </section></div> : <div className="wps-library">
      <section className="template-catalog"><h2>本对话 WPS 模板</h2><p>当前对话：{threadTitle || "请先创建对话"}</p>
        <p>选择真实模板，填写任务要求，生成并校验文档。</p>
        <label>搜索模板<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="按模板名称搜索" /></label>
        <div className="template-grid" aria-label="模板列表">
          {templates.filter(item => item.id === selected).map(item =>
            <button type="button" className="template-card" aria-pressed={selected === item.id} key={item.id} disabled={busy}
              onClick={() => bindTemplate(item.id)}><span>DOCX</span><strong>{item.title}</strong><small>{selected === item.id ? "已选择" : "选择此模板 →"}</small></button>)}
        </div>
        {!templates.length && <p className="template-empty">还没有模板。上传常用 Word 文件，建立你的模板库。</p>}
        {templates.length > 0 && !templates.some(item => item.title.toLowerCase().includes(search.toLowerCase())) && <p role="status">没有匹配的模板，请调整搜索词。</p>}
        <h3>上传并替换本对话模板</h3><p>每个对话仅绑定一个模板，每次生成都会创建独立文档副本，可重复生成多份。</p>
        <form onSubmit={upload}>
          <label>模板名称<input name="title" maxLength={100} placeholder="留空使用文件名" /></label>
          <label>Word 模板<input type="file" name="file" accept=".docx" required /></label>
          <button disabled={busy || !threadId}>上传并绑定模板</button>
        </form>
      </section>
      <section><h2>编制设计文档</h2>
        {activity && <ChatActivity run={activity} model="规划文档" label="规划文档" setRun={setActivity} />}
        {scope?.path && <p className="workspace-output-path">保存到当前对话工作区 {scope.path}</p>}
        {scope?.projectName && <p>资料范围 · {scope.projectName}</p>}
        <form onSubmit={event => {
          event.preventDefault();
          setTask(null);
          void run(async () => {
            const id = crypto.randomUUID();
            let planned = false;
            if (generationAvailable) {
              await fetch("/api/chat", { cache: "no-store" });
              setActivity({ id, status: "running", events: [], poll: true });
            }
            try {
              setTask(await request({
                action: generationAvailable ? "generate" : "create", activityId: id,
                templateId: selected, instruction, modelProfile, threadId,
                ...(scope?.id && { workspaceId: scope.id }), ...(scope?.description && { projectDescription: scope.description }),
                ...(scope?.projectId && { projectId: scope.projectId }),
              }));
              planned = true;
            } finally {
              if (generationAvailable && !planned) {
                const events = await fetchChatActivity(id, AbortSignal.timeout(2000)).catch(() => undefined);
                setActivity(current => current?.id === id ? { ...current, status: "failed", events: events ?? current.events } : current);
              } else {
                setActivity(null);
              }
            }
          });
        }}>
          <label>已上传模板<select value={selected} onChange={e => bindTemplate(e.target.value)} required>
            <option value="">选择模板</option>{templates.filter(item => item.title.toLowerCase().includes(search.toLowerCase()) || item.id === selected).map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>
          <label>交给智能体的任务说明<textarea rows={4} maxLength={6000} value={instruction} required
            placeholder={generationAvailable ? "例如：编制本项目的机械设计说明，补齐设计依据、关键参数和验证方案" : undefined}
            onChange={e => setInstruction(e.target.value)} /></label>
          <button className="primary" disabled={busy || !scope || !selected || !threadId}>{generationAvailable ? "编制任务单" : "创建文档副本"}</button>
        </form>
        {task && <div className="wps-task">
          <strong>{task.status === "completed" ? "任务已完成" : task.engineeringTask ? "任务单已保存，请在下方确认执行" : "副本已就绪"}</strong>
          {task.verified && <p>WPS 工作流校验通过</p>}
          {task.previewUrl && <iframe className="word-preview" src={task.previewUrl} title="Word 成品预览" />}
          {task.verified && !task.previewUrl && <p role="status">预览暂不可用，可下载 Word 成品查看。</p>}
          {task.savedPath && <p>已保存到 <code>{task.savedPath}</code></p>}
          <OpenOutput receipt={task.outputReceipt} />
          {task.saveError && <p role="status">{task.saveError}</p>}
          <p>任务 ID <code>{task.id}</code></p>
          {task.engineeringTask ? null : task.download ? <a href={task.download}>下载 Word 成品</a> :
            <button disabled={busy} onClick={() => void run(async () =>
              setTask(await request({ action: "complete", taskId: task.id })))}>WPS 保存后，标记完成</button>}
        </div>}
      </section>
      {threadId && <section className="wps-engineering"><EngineeringPanel threadId={threadId} kind="wps" refreshKey={task?.id} /></section>}
      {error && <p role="alert">{error}</p>}
    </div>}
  </>;
}
