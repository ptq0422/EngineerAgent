"use client";
import { useEffect, useState, type FormEvent } from "react";
import OpenOutput from "../open-output";
import { conversationScope, conversationsKey } from "../local-workspace";

type Template = { id: string; title: string };
type Task = { id: string; windowsPath: string; containerPath: string; status: string; download?: string;
  verified?: boolean; savedPath?: string; saveError?: string; outputReceipt?: string; previewUrl?: string };

async function request(body?: FormData | Record<string, string>) {
  const response = await fetch("/api/wps-library", body instanceof FormData ? { method: "POST", body } :
    body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

export default function Page() {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [generationAvailable, setGenerationAvailable] = useState(false);
  const [selected, setSelected] = useState("");
  const [instruction, setInstruction] = useState("");
  const [task, setTask] = useState<Task | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [scope, setScope] = useState<{ path?: string; id?: string; description?: string } | null>(null);
  useEffect(() => {
    try {
      const current = conversationScope(JSON.parse(localStorage.getItem(conversationsKey) ?? "null"));
      setScope({ ...current.binding, description: current.project?.description });
    } catch { setScope({}); }
    request().then(data => {
    setTemplates(data.templates);
    setGenerationAvailable(data.generationAvailable);
  }).catch(e => setError(e.message)); }, []);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      const item = await request(data);
      setTemplates(list => [item, ...list]);
      setSelected(item.id);
      form.reset();
    });
  }
  return <>
    <header className="top"><a href="/">返回工作台</a><h1>WPS 模板库</h1><a href="/library">工程资料库</a></header>
    <div className="wps-library">
      <section><h2>上传 Word 模板</h2>
        <form onSubmit={upload}>
          <label>模板名称<input name="title" maxLength={100} placeholder="留空使用文件名" /></label>
          <label>Word 模板<input type="file" name="file" accept=".docx" required /></label>
          <button disabled={busy}>上传模板</button>
        </form>
      </section>
      <section><h2>创建生成任务</h2>
        {scope?.path && <p className="workspace-output-path">保存到当前对话工作区 {scope.path}</p>}
        <form onSubmit={event => {
          event.preventDefault();
          setTask(null);
          void run(async () => setTask(await request({
            action: generationAvailable ? "generate" : "create", templateId: selected, instruction,
            ...(scope?.id && { workspaceId: scope.id }), ...(scope?.description && { projectDescription: scope.description }),
          })));
        }}>
          <label>已上传模板<select value={selected} onChange={e => setSelected(e.target.value)} required>
            <option value="">选择模板</option>{templates.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>
          <label>交给智能体的任务说明<textarea rows={4} maxLength={6000} value={instruction} required
            placeholder={generationAvailable ? "例如：把模板标题改成设备验收记录，正文保留" : undefined}
            onChange={e => setInstruction(e.target.value)} /></label>
          <button className="primary" disabled={busy || !scope}>{generationAvailable ? "生成 Word 文档" : "创建文档副本"}</button>
        </form>
        {task && <div className="wps-task">
          <strong>{task.status === "completed" ? "任务已完成" : "副本已就绪"}</strong>
          {task.verified && <p>WPS 工作流校验通过</p>}
          {task.previewUrl && <iframe className="word-preview" src={task.previewUrl} title="Word 成品预览" />}
          {task.verified && !task.previewUrl && <p role="status">预览暂不可用，可下载 Word 成品查看。</p>}
          {task.savedPath && <p>已保存到 <code>{task.savedPath}</code></p>}
          <OpenOutput receipt={task.outputReceipt} />
          {task.saveError && <p role="status">{task.saveError}</p>}
          <p>任务 ID <code>{task.id}</code></p>
          <p>传给 WPS MCP 的 Windows 路径 <code>{task.windowsPath}</code></p>
          <p>Docker 容器路径 <code>{task.containerPath}</code></p>
          {task.download ? <a href={task.download}>下载 Word 成品</a> :
            <button disabled={busy} onClick={() => void run(async () =>
              setTask(await request({ action: "complete", taskId: task.id })))}>WPS 保存后，标记完成</button>}
        </div>}
      </section>
      {error && <p role="alert">{error}</p>}
    </div>
  </>;
}
