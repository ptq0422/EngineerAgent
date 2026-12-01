"use client";

import { createContext, useContext, useEffect, useMemo, useState } from "react";
import { AssistantRuntimeProvider, ComposerPrimitive, MessagePrimitive, ThreadPrimitive,
  useAui, useAuiState, useLocalRuntime } from "@assistant-ui/react";
import dynamic from "next/dynamic";
import { hasSample, samples } from "./samples";
import ConnectionSettings from "./connection-settings";
import DwgPreview from "./dwg-preview";
import OpenOutput from "./open-output";
import { WorkspaceBrowser, LocalFileContent } from "./workspace-browser";
import { conversationScope, conversationsKey, readContext, workspaceEntries, workspaceRequest } from "./local-workspace";
import { ProjectSidebar, ScopeEditor } from "./project-sidebar";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });
const OpenPreview = createContext(null);
const selectionKey = "engineering-chat:last-connection";
const defaultThreads = { current: "initial", list: [{ id: "initial", name: "对话 1" }], projects: [] };

function Message() {
  const open = useContext(OpenPreview);
  const { role, metadata } = useAuiState(state => state.message);
  const { fileId, workspacePaths, cadId, cadVerification, sources, drawingUnit, savedPath, saveError,
    outputReceipt, savedOutputs, workspaceReferences } = metadata?.custom ?? {};
  return <MessagePrimitive.Root className={`message ${role}`}>
    <strong>{role === "user" ? "你" : "工程助手"}</strong>
    <div><MessagePrimitive.Parts /></div>
    {drawingUnit && <small>默认图纸单位：{{ mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" }[drawingUnit]}</small>}
    {sources?.length > 0 && <ul className="knowledge-sources" aria-label="规范来源">
      {sources.map(({ kind, name, section }) => <li key={`${kind}/${name}/${section}`}>
        <a href={`/api/engineering?${new URLSearchParams({ kind, name })}`}>{name} · {section}</a>
      </li>)}
    </ul>}
    {cadId && <a href={`/api/cad/${encodeURIComponent(cadId)}`} download>下载 DWG 图纸</a>}
    {cadId && <button type="button" onClick={() => open("cad", null, cadId)}>预览 DWG 图纸</button>}
    {savedPath && <p>已保存到 <code>{savedPath}</code></p>}
    <OpenOutput receipt={outputReceipt} />
    {saveError && <p role="status">{saveError}</p>}
    {savedOutputs?.map(output => <div key={output.name}>
      {output.savedPath && <p>已保存到 <code>{output.savedPath}</code></p>}
      <OpenOutput receipt={output.outputReceipt} />
      {output.saveError && <p role="status">{output.name} · {output.saveError}</p>}
    </div>)}
    {cadVerification && <p>CAD 工作流校验通过 · {cadVerification.unit} · {cadVerification.entities} 个新增实体
      {cadVerification.template && ` · 模板 ${cadVerification.template}`}</p>}
    {hasSample(fileId) && <button className="file-card" onClick={() => open(fileId)}>
      <span>{samples[fileId].kind}</span>{samples[fileId].title}<span aria-hidden="true">↗</span>
    </button>}
    {workspacePaths?.map(path => <button key={path} className="file-card" onClick={() => open(null, path)}>
      <span>工作区</span>{path.split("/").at(-1)}<span aria-hidden="true">↗</span>
    </button>)}
    {!!workspaceReferences?.length && <details className="workspace-references"><summary>本次使用的工作区资料</summary>
      {workspaceReferences.map(path => <button key={path} onClick={() => open(null, path)}>{path}</button>)}
    </details>}
  </MessagePrimitive.Root>;
}

function Chat({ selection, setSelection, settings, folderBusy, project, openSettings }) {
  const aui = useAui();
  const running = useAuiState(state => state.thread.isRunning);
  const prompts = Object.values(samples).map(sample => sample.prompt);
  return <ThreadPrimitive.Root className="chat">
    <div className="panel-header"><div><h2>对话</h2>{project && <p className="chat-project">{project.name}</p>}</div>
      <button disabled={running || folderBusy} onClick={openSettings}>对话设置</button></div>
    <ThreadPrimitive.Viewport className="messages">
      <ThreadPrimitive.Empty>
        <div className="welcome">
          <h3>你想查看哪项成果？</h3>
          <div className="suggestions">{prompts.map(prompt =>
            <button key={prompt} disabled={folderBusy} onClick={() => {
              aui.thread().append({ role: "user", content: [{ type: "text", text: prompt }] });
            }}>{prompt}</button>)}</div>
        </div>
      </ThreadPrimitive.Empty>
      <ThreadPrimitive.Messages components={{ UserMessage: Message, AssistantMessage: Message }} />
      {running && <p className="pending" role="status">正在等待回复…</p>}
    </ThreadPrimitive.Viewport>
    <ComposerPrimitive.Root className="composer">
      <ComposerPrimitive.Input aria-label="消息" disabled={folderBusy} placeholder="例如：打开 CAD 图纸" />
      <div className="composer-actions">
        <select aria-label="对话模型或智能体" value={selection} disabled={running}
          onChange={event => setSelection(event.target.value)}>
          <option value="demo">本地演示</option>
          {settings.defaultModel && <option value="model:default">{settings.defaultModel.name}（服务端默认）</option>}
          {settings.models.map(({ id, name, url }) =>
            <option key={id} value={`model:${id}`}>{name} · {new URL(url).host}</option>)}
          <option value="agent" disabled={!settings.agent.ready}>自建智能体{!settings.agent.ready && "（待配置）"}</option>
        </select>
        {running ? <ComposerPrimitive.Cancel className="primary">停止</ComposerPrimitive.Cancel> :
          <ComposerPrimitive.Send className="primary" disabled={folderBusy || undefined}>发送</ComposerPrimitive.Send>}
      </div>
    </ComposerPrimitive.Root>
  </ThreadPrimitive.Root>;
}

function threadHistory(id) {
  try {
    const value = JSON.parse(localStorage.getItem(`engineering-chat:thread:${id}`) ?? "[]");
    if (!Array.isArray(value)) return [];
    return value.map(message => ({ ...message, createdAt: new Date(message.createdAt) }));
  } catch { return []; }
}

function RememberHistory({ id, enabled, onTitle }) {
  const messages = useAuiState(state => state.thread.messages);
  const running = useAuiState(state => state.thread.isRunning);
  useEffect(() => {
    if (!enabled || running || !messages.length) return;
    try {
      const history = messages.slice(-100).map(({ id, role, content, metadata, createdAt }) =>
        ({ id, role, content: content.filter(part => part.type === "text"), metadata: { custom: metadata?.custom }, createdAt }));
      localStorage.setItem(`engineering-chat:thread:${id}`, JSON.stringify(history));
      const title = history.find(message => message.role === "user")?.content
        .map(part => part.text).join(" ").replace(/\s+/g, " ").trim().slice(0, 60);
      if (title) onTitle(id, title);
    } catch {}
  }, [id, enabled, running, messages, onTitle]);
  return null;
}

function Preview({ active, setActive, local, generatedCad, browserProps }) {
  const busy = useAuiState(state => state.thread.isRunning);
  const [cadFile, setCadFile] = useState(null);
  const [generated, setGenerated] = useState(null);
  const [previewError, setPreviewError] = useState("");
  useEffect(() => {
    if (!generatedCad) return;
    const controller = new AbortController();
    setGenerated(null);
    setPreviewError("");
    fetch(`/api/cad/${encodeURIComponent(generatedCad)}`, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error();
      return response.blob();
    }).then(blob => setGenerated(new File([blob], `图纸-${generatedCad}.dwg`)))
      .catch(() => { if (!controller.signal.aborted) setPreviewError("无法加载生成的图纸。"); });
    return () => controller.abort();
  }, [generatedCad]);
  const sample = samples[active];
  const asset = sample.filename && `/samples/${sample.filename}`;
  const cad = !local && active === "cad";
  return <section className="preview" aria-label="成果预览">
    <div className="panel-header">
      <h2>成果预览</h2>
      {!local && asset && <a href={asset} download>下载示例 ↓</a>}
    </div>
    <div className="preview-layout">
      <WorkspaceBrowser {...browserProps} busy={busy} />
      <div className="preview-document">
        <nav aria-label="示例文件">{Object.entries(samples).map(([id, entry]) =>
          <button key={id} aria-pressed={!local && id === active} onClick={() => setActive(id)}>{entry.kind}</button>)}</nav>
        <div className="asset-title">
          <h3 title={local?.path}>{local?.name ?? (cad ? (generatedCad ? generated?.name : cadFile?.name) : undefined) ?? sample.title}</h3>
          {local ? local.path !== local.name && <span title={local.path}>{local.path.slice(0, -(local.name.length + 1))}</span> :
            cad ? <label className="dwg-picker">选择 DWG 文件
              <input type="file" accept=".dwg" aria-label="选择 DWG 文件" onChange={event => {
                const file = event.currentTarget.files?.[0];
                if (file) { setActive("cad"); setCadFile(file); }
                event.currentTarget.value = "";
              }} />
            </label> : <span>{active === "solidworks" ? "示意模型 · 可旋转" : "PDF · 导出示例"}</span>}
        </div>
        <div className="viewer">
          {local ? <LocalFileContent key={local.path} entry={local} ModelPreview={ModelPreview} /> :
            cad ? (generatedCad && !generated ? <p role="status">{previewError || "正在加载生成的 DWG…"}</p> :
              <DwgPreview file={generatedCad ? generated : cadFile} />) : active === "solidworks" ? <ModelPreview url={asset} /> :
              <iframe key={asset} src={asset} title={sample.title} />}
        </div>
      </div>
    </div>
  </section>;
}

export default function Workspace({ initialSettings }) {
  const [settings, setSettings] = useState(initialSettings);
  const [selection, setSelection] = useState("demo");
  const [threads, setThreads] = useState(defaultThreads);
  const [restored, setRestored] = useState(false);
  const [editor, setEditor] = useState(null);
  const { project, binding } = conversationScope(threads);
  useEffect(() => {
    try {
      const last = localStorage.getItem(selectionKey);
      if (last === "agent" && initialSettings.agent.ready ||
          last === "model:default" && initialSettings.defaultModel ||
          initialSettings.models.some(({ id }) => last === `model:${id}`)) setSelection(last);
      const stored = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
      if (Array.isArray(stored?.list) && stored.list.some(thread => thread.id === stored.current)) {
        setThreads({ ...stored, projects: Array.isArray(stored.projects) ? stored.projects : [] });
      }
    } catch {}
    setRestored(true);
  }, [initialSettings]);

  function selectConnection(value) {
    setSelection(value);
    try { localStorage.setItem(selectionKey, value); } catch {}
  }

  useEffect(() => {
    if (restored) try { localStorage.setItem(conversationsKey, JSON.stringify(threads)); } catch {}
  }, [threads, restored]);

  return <>
    <header className="top">
      <div className="mark" aria-hidden="true">▤</div><h1>工程成果工作台</h1>
      <a href="/library">工程资料库</a><a href="/templates">WPS 模板库</a>
      <ConnectionSettings settings={settings} onSaved={(next, savedMode, reset, profileId) => {
        setSettings(next);
        const target = savedMode === "model" ? `model:${profileId}` : "agent";
        if (!reset) selectConnection(target);
        else if (selection === target && (savedMode === "model" || !next.agent.ready)) selectConnection("demo");
      }} />
    </header>
    <Conversation key={`${threads.current}:${binding?.id ?? ""}:${restored}`} threadId={threads.current} state={threads}
      project={project} binding={binding} edit={setEditor}
      changeBinding={value => setThreads(previous => ({ ...previous, list: previous.list.map(item =>
        item.id === previous.current ? { ...item, binding: value } : item) }))}
      restored={restored} selection={selection} setSelection={selectConnection} settings={settings}
      onTitle={(id, title) => setThreads(previous => {
        if (previous.list.find(thread => thread.id === id)?.title) return previous;
        return { ...previous, list: previous.list.map(thread => thread.id === id ? { ...thread, title } : thread) };
      })}
      switchThread={id => setThreads(previous => ({ ...previous, current: id }))}
      newThread={projectId => {
        const id = crypto.randomUUID();
        setThreads(previous => ({ ...previous, current: id,
          list: [...previous.list, { id, name: `对话 ${previous.list.length + 1}`, projectId }] }));
      }} remove={item => {
        if (!window.confirm(`删除本地对话「${item.title || item.name}」？`)) return;
        localStorage.removeItem(`engineering-chat:thread:${item.id}`);
        const replacement = { id: crypto.randomUUID(), name: "新对话" };
        setThreads(previous => {
          const list = previous.list.filter(thread => thread.id !== item.id);
          return { ...previous, list: list.length ? list : [replacement],
            current: previous.current === item.id ? (list[0]?.id ?? replacement.id) : previous.current };
        });
      }} />
    {editor && <ScopeEditor editor={editor} projects={threads.projects} close={() => setEditor(null)} save={item => {
      if (editor.project) {
        const first = { id: crypto.randomUUID(), name: "新对话", projectId: item.id };
        setThreads(previous => editor.project.id
          ? { ...previous, projects: previous.projects.map(value => value.id === item.id ? item : value) }
          : { ...previous, projects: [...previous.projects, item], current: first.id, list: [...previous.list, first] });
      } else setThreads(previous => ({ ...previous, list: previous.list.map(value => value.id === item.id ? item : value) }));
      setEditor(null);
    }} />}
  </>;
}

function Conversation({ threadId, restored, selection, state, switchThread, newThread, remove, edit, onTitle,
  project, binding, changeBinding, ...chatProps }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const [active, setActive] = useState("cad");
  const [generatedCad, setGeneratedCad] = useState(null);
  const [local, setLocal] = useState(null);
  const [folder, setFolder] = useState(null);
  const [defaultFolder, setDefaultFolder] = useState(null);
  const [files, setFiles] = useState([]);
  const [picked, setPicked] = useState([]);
  const [limited, setLimited] = useState(false);
  const [folderBusy, setFolderBusy] = useState(true);
  const [note, setNote] = useState("");

  useEffect(() => {
    if (!restored) return;
    let current = true;
    workspaceRequest(undefined, binding?.id).then(result => {
      if (current) {
        setFolder(result.outputFolder ?? null);
        setDefaultFolder(result.defaultOutputFolder ?? null);
        setFiles(workspaceEntries(result, binding?.id));
        setLimited(result.limited);
        setNote(result.error ?? "");
      }
    }).catch(error => { if (current) setNote(error.message); })
      .finally(() => { if (current) setFolderBusy(false); });
    return () => { current = false; };
  }, [restored, binding?.id]);

  async function loadFolder(action) {
    setFolderBusy(true);
    setNote("");
    try {
      if (action === "choose") {
        const selected = await workspaceRequest("choose-workspace", binding?.id);
        if (selected.binding) changeBinding(selected.binding);
        return;
      }
      if (action === "reset") {
        if (currentThread.binding) { changeBinding(undefined); return; }
        await workspaceRequest("output-folder");
      }
      const result = await workspaceRequest(undefined, binding?.id);
      const nextFiles = workspaceEntries(result, binding?.id);
      setFolder(result.outputFolder ?? null);
      setDefaultFolder(result.defaultOutputFolder ?? null);
      setFiles(nextFiles);
      setLimited(result.limited);
      setNote(result.error ?? "");
      if ((result.outputFolder ?? null) !== folder) {
        setPicked([]);
        setLocal(null);
      } else {
        setPicked(paths => paths.filter(path => nextFiles.some(file => file.path === path)));
        setLocal(entry => nextFiles.find(file => file.path === entry?.path) ?? null);
      }
    } catch (error) {
      setNote(error.message);
    } finally { setFolderBusy(false); }
  }

  const adapter = useMemo(() => ({
    async run({ messages, abortSignal }) {
      try {
        const [mode, profileId] = selection.split(":");
        let context = [];
        if (mode !== "demo" && folder && picked.length) {
          try { context = await readContext(files.filter(file => picked.includes(file.path))); }
          catch (error) {
            const text = error.name === "Error" ? error.message : "无法读取所选文件，请刷新工作区列表。";
            return { content: [{ type: "text", text }] };
          }
        }
        const response = await fetch("/api/chat", {
          method: "POST", headers: { "Content-Type": "application/json" }, signal: abortSignal,
          body: JSON.stringify({ mode, profileId, messages: messages.map(message => ({
            role: message.role,
            content: message.content.filter(part => part.type === "text").map(part => part.text).join("\n"),
          })), ...(folder && { workspace: { enabled: true, files: context } }),
          workspaceId: binding?.id, projectDescription: project?.description }),
        });
        const data = await response.json();
        if (response.ok && data.cadId) {
          setActive("cad");
          setLocal(null);
          setGeneratedCad(data.cadId);
        }
        const text = response.ok ? data.text : data.error;
        if (response.ok && folder && data.savedPath) {
          await loadFolder();
        }
        return { content: [{ type: "text", text }],
          metadata: { custom: { fileId: response.ok ? data.fileId ?? null : null,
            cadId: response.ok ? data.cadId : undefined,
            cadVerification: response.ok ? data.cadVerification : undefined,
            savedPath: response.ok ? data.savedPath : undefined, saveError: response.ok ? data.saveError : undefined,
            outputReceipt: response.ok ? data.outputReceipt : undefined,
            workspaceReferences: response.ok ? data.workspaceReferences : undefined,
            sources: response.ok ? data.sources : undefined, drawingUnit: response.ok ? data.drawingUnit : undefined } } };
      } catch {
        if (abortSignal.aborted) return { content: [] };
        return { content: [{ type: "text", text: "请求失败，请检查本地服务后再试。" }] };
      }
    },
  }), [selection, folder, picked, files, binding?.id, project?.description]);
  const runtime = useLocalRuntime(adapter, { initialMessages: history });

  function openPreview(sample, localPath, drawingId = null) {
    if (sample) {
      setActive(sample);
      setLocal(null);
      setGeneratedCad(drawingId);
      return;
    }
    const entry = files.find(file => file.path === localPath);
    if (entry) setLocal(entry);
    else setNote("当前工作区找不到该文件。请选择原工作区，再刷新文件列表。");
  }

  return <AssistantRuntimeProvider runtime={runtime}>
    <OpenPreview.Provider value={openPreview}>
      <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
      <main>
        <ProjectSidebar {...{ state, switchThread, newThread, edit, remove, restored }} />
        <Chat {...chatProps} selection={selection}
          folderBusy={folderBusy} project={project}
          openSettings={() => edit({ thread: currentThread })} />
        <Preview active={active} setActive={openPreview} local={local} generatedCad={generatedCad} browserProps={{
          folder, defaultFolder, files, limited, picked, setPicked, note, folderBusy, open: setLocal,
          resetLabel: currentThread.binding ? "清除对话目录" : !binding && folder ? "使用默认目录" : undefined,
          choose: () => loadFolder("choose"), reset: () => loadFolder("reset"), refresh: () => loadFolder(),
        }} />
      </main>
    </OpenPreview.Provider>
  </AssistantRuntimeProvider>;
}
